"""Merge published template changes and local runtime edits before refreshing Hermes."""
# Copyright (c) 2026

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from project import deployment_home, github_repo, workspace_from_home
from template_guard import protect, protect_if_deployed, tracked_paths


SOURCE_REF = "refs/hermes/runtime-source"
PENDING_REF = "refs/hermes/runtime-update-pending"
UPSTREAM_KEY = "hermes.templateUpstream"
UPDATE_ENV = "HERMES_TEMPLATE_UPDATE_COMMIT"


def git(template, *args, check=True, data=None):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(template), *args],
        text=True, capture_output=True, check=check, input=data,
    )


def revision(template, ref="HEAD"):
    return git(template, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).stdout.strip()


def ancestor(template, older, newer):
    return git(template, "merge-base", "--is-ancestor", older, newer, check=False).returncode == 0


def git_path(template, filename):
    return template / git(template, "rev-parse", "--git-path", filename).stdout.strip()


def conflict_instructions(template):
    return (f"A template merge is unresolved at {template}. Resolve the conflicts, stage the files, and commit "
            "the merge, or run git merge --abort there. Then rerun the update.")


def require_clean(template):
    if git_path(template, "MERGE_HEAD").exists():
        raise ValueError(conflict_instructions(template))
    if any(git_path(template, filename).exists() for filename in ("rebase-apply", "rebase-merge", "CHERRY_PICK_HEAD", "REVERT_HEAD")):
        raise ValueError("Finish the Git operation in the template checkout before updating.")
    if git(template, "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "--untracked-files=all",
           "--ignore-submodules=none").stdout:
        raise ValueError(f"The template checkout has local changes. Keep them before updating: {template}")


def upstream_settings(template, current_branch, installation_name):
    saved = git(template, "config", "--local", "--get", UPSTREAM_KEY, check=False)
    if saved.returncode == 0:
        settings = json.loads(saved.stdout)
    else:
        remote = git(template, "config", "--get", f"branch.{current_branch}.remote", check=False).stdout.strip()
        source = git(template, "config", "--get", f"branch.{current_branch}.merge", check=False).stdout.strip()
        tracking = git(template, "for-each-ref", "--format=%(upstream)", f"refs/heads/{current_branch}").stdout.strip()
        slug = re.sub(r"[^a-z0-9]+", "-", installation_name.lower()).strip("-") or "installation"
        branch = f"hermes-local/{slug[:64].rstrip('-')}"
        settings = {"remote": remote, "source": source, "tracking": tracking, "branch": branch}
    if not isinstance(settings, dict) or set(settings) != {"remote", "source", "tracking", "branch"} or not all(
            isinstance(value, str) and value for value in settings.values()):
        raise ValueError("The template repository has invalid saved upstream settings.")
    remote, source, tracking, branch = (settings[key] for key in ("remote", "source", "tracking", "branch"))
    if (remote.startswith("-") or not source.startswith("refs/heads/")
            or not tracking.startswith(f"refs/remotes/{remote}/") or not branch.startswith("hermes-local/")
            or any(git(template, "check-ref-format", ref, check=False).returncode
                   for ref in (source, tracking, f"refs/heads/{branch}"))
            or git(template, "config", "--get", f"remote.{remote}.url", check=False).returncode):
        raise ValueError("The template branch must track a branch on a configured Git remote.")
    if current_branch != branch and revision(template, f"refs/heads/{branch}"):
        raise ValueError(f"Switch the template checkout to {branch} before updating.")
    if saved.returncode != 0:
        git(template, "config", "--local", UPSTREAM_KEY, json.dumps(settings))
    return settings


def initial_baseline(template, head, legacy_entry):
    if legacy_entry:
        previous = revision(template, "ORIG_HEAD")
        reflog = git(template, "reflog", "-1", "--format=%gs").stdout.strip()
        if (previous and previous != head and reflog.endswith(": Fast-forward") and reflog.startswith("merge ")
                and ancestor(template, previous, head)
                and git(template, "cat-file", "-e", f"{previous}:scripts/template_update.py", check=False).returncode):
            return previous
    return head


def merge(template, target):
    if ancestor(template, target, "HEAD"):
        return
    result = git(template, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-c",
                 "user.name=Hermes template update", "-c", "user.email=hermes@localhost", "merge",
                 "--no-edit", "--no-overwrite-ignore", "--", target, check=False)
    if result.stdout:
        print(result.stdout, end="")
    if result.returncode:
        if git_path(template, "MERGE_HEAD").exists():
            raise ValueError(conflict_instructions(template))
        detail = result.stderr.strip()
        raise ValueError(f"Git could not merge the template while preserving local files. {detail}")


def verify_runtime_capture(template, home):
    # The installer may be running under an updater from before package capture.
    baseline = revision(template, SOURCE_REF)
    pending = revision(template, PENDING_REF)
    if baseline and pending:
        from runtime_sources import capture_runtime

        if capture_runtime(template, home, baseline, also_installed=pending) != baseline:
            raise ValueError("Managed runtime files still have uncaptured changes. Rerun ./update.sh with the "
                             "updated template before refreshing Hermes.")


def publish_pull_request(template, upstream, installed, remote, source, branch):
    diff = git(template, "diff", "--quiet", "--no-ext-diff", "--no-textconv", upstream, installed, "--", check=False)
    if diff.returncode == 0:
        print("No local workflow changes to publish.")
        return
    if diff.returncode != 1:
        diff.check_returncode()

    fetch_url = git(template, "remote", "get-url", remote).stdout.strip()
    push_urls = git(template, "remote", "get-url", "--push", "--all", remote).stdout.splitlines()
    urls = (fetch_url, *push_urls)
    if not push_urls or any(not url.lower().startswith(("https://github.com/", "ssh://git@github.com/", "git@github.com:"))
                            for url in urls):
        raise ValueError("--create-pr requires a GitHub template remote.")
    repository = github_repo(fetch_url)
    if any(github_repo(url) != repository for url in push_urls):
        raise ValueError("--create-pr requires matching GitHub fetch and push repositories.")
    if not shutil.which("gh"):
        raise ValueError("Install and sign in to the GitHub CLI (gh) to use --create-pr.")

    base = source.removeprefix("refs/heads/")
    if base == branch:
        raise ValueError("--create-pr requires a different upstream and installation branch.")
    options = ["--repo", f"github.com/{repository}", "--head", branch, "--base", base]
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}

    def gh(*args, body=None):
        return subprocess.run(
            ["gh", "pr", *args, *options], cwd=template, env=env, text=True,
            capture_output=True, check=True, input=body,
        ).stdout.strip()

    def find_open_pr():
        pull_requests = json.loads(gh("list", "--state", "open", "--json",
                                     "url,baseRefName,headRefName,isCrossRepository"))
        return next((pr["url"] for pr in pull_requests
                     if pr["headRefName"] == branch and pr["baseRefName"] == base and not pr["isCrossRepository"]), None)

    url = find_open_pr()
    git(template, "push", "--no-follow-tags", "--", remote, f"{installed}:refs/heads/{branch}")
    if url is None:
        try:
            url = gh("create", "--title", "Backport local Hermes Kanban workflow changes", "--body-file", "-",
                     body="Bring the local managed workflow changes captured by ./update.sh into the shared template.")
        except subprocess.CalledProcessError:
            # GitHub may have created the PR before the CLI reported an error.
            url = find_open_pr()
            if url is None:
                raise
    print(f"Workflow pull request: {url}")


def run_update(template, workspace, home, *, legacy_entry, create_pr=False):
    from runtime_sources import capture_runtime

    require_clean(template)
    head = revision(template)
    current_branch = git(template, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).stdout.strip()
    if not head or not current_branch:
        raise ValueError("The template has a detached HEAD. Switch to its tracking branch before updating.")
    settings = upstream_settings(template, current_branch, home.parent.name)
    remote, source, tracking, branch = (settings[key] for key in ("remote", "source", "tracking", "branch"))
    print(f"Fetching the template from {remote}/{source.removeprefix('refs/heads/')}.", flush=True)
    subprocess.run(["git", "--no-replace-objects", "-C", str(template), "fetch", "--no-tags", "--no-recurse-submodules",
                    "--", remote, f"+{source}:{tracking}"], check=True)
    upstream = revision(template, tracking)
    if (revision(template) != head
            or git(template, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).stdout.strip() != current_branch):
        raise ValueError("The template changed during the fetch.")
    require_clean(template)

    saved = revision(template, SOURCE_REF)
    pending = revision(template, PENDING_REF)
    if pending and not saved:
        raise ValueError("The unfinished update is missing its runtime source checkpoint.")
    baseline = saved or initial_baseline(template, head, legacy_entry)
    captured = capture_runtime(template, home, baseline, also_installed=pending or None)
    if revision(template, captured) != captured:
        raise ValueError("Could not verify the captured runtime source commit.")
    git(template, "update-ref", SOURCE_REF, captured)

    guarded = not template.stat().st_mode & 0o222
    try:
        if guarded:
            directories, files = tracked_paths(template)
            for path in [*directories, *files]:
                path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)
        if current_branch != branch:
            start = baseline if not saved else head
            git(template, "-c", "core.hooksPath=/dev/null", "switch", "--no-track", "-c", branch, start)
        merge(template, captured)
        merge(template, upstream)
        require_clean(template)
    finally:
        if guarded and not git_path(template, "MERGE_HEAD").exists():
            protect(template)
    protect_if_deployed(template, workspace, home)

    if deployment_home(workspace) != home or workspace_from_home(home) != workspace:
        raise ValueError("The deployment binding changed during the update.")
    installer = template / "install.sh"
    if installer.is_symlink() or not installer.is_file():
        raise ValueError("The updated template has no regular install.sh file.")
    installed = revision(template)
    git(template, "update-ref", PENDING_REF, installed)
    result = subprocess.run(["bash", str(installer), "update", str(workspace)],
                            env={**os.environ, UPDATE_ENV: installed})
    if result.returncode:
        return result.returncode
    if revision(template) != installed:
        raise ValueError("The template changed while the installed Hermes workflow was refreshing.")
    git(template, "update-ref", "--stdin", data=f"update {SOURCE_REF} {installed}\ndelete {PENDING_REF} {installed}\n")
    print(f"Installed template revision {installed[:12]} on {branch}.", flush=True)
    if create_pr:
        try:
            publish_pull_request(template, upstream, installed, remote, source, branch)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            detail = error.stderr.strip() if isinstance(error, subprocess.CalledProcessError) and error.stderr else str(error)
            print(f"Pull request creation failed after refreshing Hermes. {detail}", file=sys.stderr)
            return 1
    return 0


def update(template, workspace, *, legacy_entry=False, create_pr=False):
    template, workspace = Path(template).resolve(), Path(workspace).resolve()
    try:
        if Path(git(template, "rev-parse", "--show-toplevel").stdout.strip()).resolve() != template:
            raise ValueError(f"The template directory must be a Git checkout root: {template}")
        home = deployment_home(workspace)
        if not home.is_dir() or home.is_symlink() or workspace_from_home(home) != workspace:
            raise ValueError(f"There is no Hermes deployment bound to {workspace}.")
        lock = git_path(template, "hermes-template-update.lock")
        with lock.open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            return run_update(template, workspace, home, legacy_entry=legacy_entry, create_pr=create_pr)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            detail = error.stderr.strip()
        else:
            detail = str(error)
        print(f"Update failed: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--create-pr", action="store_true")
    args = parser.parse_args()
    raise SystemExit(update(args.template, args.workspace, create_pr=args.create_pr))
