"""Acquire a project workspace checkout alongside the template."""
# Copyright (c) 2026

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import unicodedata

from project import (
    HOME_NAME, MANIFEST_FILE, approved_file, approved_manifest, deployment_home, github_repo, parse_manifest, run_git,
    require_dedicated_install_parent, validate_checkout, validate_workspace,
)


ORIGIN_REFS = "refs/remotes/origin/"


def without_git_suffix(value):
    value = value.rstrip("/")
    return value[:-4] if value.lower().endswith(".git") else value


def github_clone_url(value):
    github_repo(value)
    if "://" in value or value.startswith("git@"):
        return value
    return f"https://github.com/{without_git_suffix(value)}.git"


def github_repository_name(value):
    if value.count("/") != 1 or ":" in value:
        raise ValueError("Enter the repository as GitHub owner/repo.")
    github_repo(value)
    return without_git_suffix(value)


def destination_for(parent, remote):
    github_repo(remote)
    destination = parent / without_git_suffix(remote).rsplit("/", 1)[1]
    if destination.name.casefold() == HOME_NAME or destination.exists() or destination.is_symlink():
        raise ValueError(f"Workspace destination {destination} is taken. Select the existing checkout or choose another repository.")
    require_dedicated_install_parent(deployment_home(destination, external=True))
    return destination


def destination_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def download_destination(parent, value, excluded):
    path = Path(value).expanduser()
    path = Path(os.path.abspath(parent / path))
    if path.parent.resolve() != parent:
        raise ValueError(f"Choose a workspace checkout directly under {parent}.")
    destination = parent / path.name
    if destination_key(destination.name) in excluded:
        raise ValueError(f"Choose a different destination from {destination}.")
    if destination.is_symlink() or destination.exists() and not destination.is_dir():
        raise ValueError(f"Workspace destination {destination} is taken.")
    return destination


def destination_state(destination, url):
    if not destination.exists():
        return "missing"
    if not any(destination.iterdir()):
        return "empty"
    try:
        validate_checkout(destination, url)
    except ValueError as error:
        raise ValueError(f"Workspace destination {destination} is occupied by a different checkout or files.") from error
    return "checkout"


def choose_download_destination(parent, url, ask, excluded):
    # Reserve exclusions by name before inspecting any candidate or its Git
    # metadata. This also covers case-insensitive filesystems.
    exclusions = {destination_key(Path(path).name) for path in excluded}
    exclusions.add(destination_key(HOME_NAME))
    basename = without_git_suffix(url).rsplit("/", 1)[1]

    def available(value):
        destination = download_destination(parent, value, exclusions)
        return destination, destination_state(destination, url)

    default = parent / basename
    try:
        available(default)
    except ValueError:
        number = 2
        while True:
            suggestion = parent / f"{basename}-{number}"
            if (destination_key(suggestion.name) not in exclusions and not suggestion.is_symlink()
                    and not suggestion.exists()):
                default = suggestion
                break
            number += 1
    return ask("Workspace checkout destination", default, available) if ask else available(default)


def fast_forwardable(checkout, local, remote):
    return run_git(checkout, "merge-base", "--is-ancestor", local, remote).returncode == 0


def align_existing_checkout(checkout, ref, revision):
    branch = ref.removeprefix(ORIGIN_REFS)
    head = run_git(checkout, "symbolic-ref", "--quiet", "HEAD")
    current = head.stdout.strip().removeprefix("refs/heads/") if head.returncode == 0 else None
    status = run_git(checkout, "-c", "core.fsmonitor=false", "status", "--porcelain=v1",
                     "--untracked-files=all", "--ignore-submodules=none")
    if status.returncode:
        raise ValueError(f"Could not inspect local Git changes in {checkout}: {status.stderr.strip()}")
    if status.stdout:
        return "the checkout has local changes"
    if not current:
        return "the checkout has a detached HEAD"
    if not fast_forwardable(checkout, "HEAD", ORIGIN_REFS + current):
        return f"local branch {current} has commits outside its fetched origin branch"

    local = f"refs/heads/{branch}"
    exists = run_git(checkout, "show-ref", "--verify", "--quiet", local).returncode == 0
    if exists and not fast_forwardable(checkout, local, revision):
        return f"local branch {branch} has commits outside {ref}"
    switch = ("switch", "--no-overwrite-ignore", "--no-recurse-submodules")
    if current != branch:
        arguments = ("--", branch) if exists else ("-c", branch, "--track", ref)
        switched = run_git(checkout, "-c", "core.hooksPath=/dev/null", *switch, *arguments)
        if switched.returncode and not exists:
            # A single-branch fetch configuration may exclude the chosen ref
            # from tracking even though it has been fetched explicitly.
            switched = run_git(checkout, "-c", "core.hooksPath=/dev/null",
                               *switch, "-c", branch, "--no-track", revision)
        if switched.returncode:
            return switched.stderr.strip() or f"Git could not switch safely to {branch}"
    if exists and run_git(checkout, "rev-parse", "HEAD").stdout.strip() != revision:
        merged = run_git(checkout, "-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false",
                         "merge", "--ff-only", "--no-overwrite-ignore", revision)
        if merged.returncode:
            return merged.stderr.strip() or f"Git could not fast-forward {branch}"
    return None


def verify_download(checkout, destination, select_ref, home, *, fresh):
    ref = select_ref(checkout, destination)
    manifest, revision = approved_manifest(checkout, ref=ref)
    for doc in manifest.get("authoritative_docs", []):
        approved_file(checkout, revision, doc)
    preserved = None
    if fresh:
        branch = ref.removeprefix(ORIGIN_REFS)
        subprocess.run(["git", "-C", str(checkout), "switch", "-C", branch, "--track", ref], check=True)
    else:
        policy_repo = manifest["workspace"]
        validate_checkout(checkout, policy_repo.get("source_url", policy_repo["url"]))
        preserved = align_existing_checkout(checkout, ref, revision)
        if preserved:
            print(f"Keeping the local work in {checkout} because {preserved}. "
                  f"Hermes will use {ref} as the trusted workspace branch.")
    try:
        validate_workspace(checkout, manifest, home=home)
    except ValueError as error:
        if preserved:
            raise ValueError(f"{error} Choose a new or empty destination to check out {ref} separately.") from error
        raise
    return ref


def publish_download(checkout, destination, empty):
    # A fresh destination is reserved with mkdir before the final rename.
    # An existing empty destination must still be the same directory.
    reserved = empty is None
    if reserved:
        try:
            destination.mkdir()
        except FileExistsError as error:
            raise ValueError(f"Workspace destination {destination} appeared during download.") from error
        empty = destination.lstat()
    try:
        before = destination.lstat()
        if (not stat.S_ISDIR(before.st_mode) or (before.st_dev, before.st_ino) != (empty.st_dev, empty.st_ino)
                or any(destination.iterdir())):
            raise ValueError(f"Workspace destination {destination} changed during download.")
        checkout.chmod(stat.S_IMODE(empty.st_mode))
        checkout.rename(destination)
    finally:
        if reserved and checkout.exists():
            try:
                before = destination.lstat()
                if (before.st_dev, before.st_ino) == (empty.st_dev, empty.st_ino):
                    destination.rmdir()
            except OSError:
                pass


def clone_workspace(parent, url, select_ref, *, ask=None, excluded=()):
    repo = github_repo(url)
    parent = Path(parent).resolve(strict=True)
    require_dedicated_install_parent(parent / HOME_NAME)
    destination, state = choose_download_destination(parent, url, ask, excluded)
    home = deployment_home(destination, external=True)
    if state == "checkout":
        print(f"Fetching origin branches in the existing checkout at {destination}. Local work is preserved.")
        validate_checkout(destination, url)
        subprocess.run(
            ["git", "-C", str(destination), "fetch", "--prune", "--no-prune-tags", "--no-tags",
             "--no-recurse-submodules", "origin",
             "+refs/heads/*:refs/remotes/origin/*"],
            check=True,
        )
        # A single-branch checkout can lack origin/HEAD. Refresh the symbolic
        # default where the remote declares one, without changing the local HEAD.
        run_git(destination, "remote", "set-head", "origin", "--auto")
        return destination, verify_download(destination, destination, select_ref, home, fresh=False)

    empty = destination.lstat() if state == "empty" else None
    print(f"Cloning {repo} into {destination}")
    with tempfile.TemporaryDirectory(dir=parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"
        subprocess.run(["git", "clone", "--no-checkout", "--", url, str(checkout)], check=True)
        ref = verify_download(checkout, destination, select_ref, home, fresh=True)
        deployment_home(destination, external=True)
        publish_download(checkout, destination, empty)
    return destination, ref


def seed_workspace(checkout, repo, name):
    slug = re.sub(r"[^a-z0-9_-]+", "-", github_repo(repo).split("/", 1)[1]).strip("-_")[:64] or "workspace"
    manifest = {
        "version": 1,
        "slug": slug,
        "name": name,
        "board": "default",
        "workspace": {"url": repo, "base_branch": "main"},
        "authoritative_docs": ["HERMES.md", "AGENTS.md"],
    }
    contents = json.dumps(manifest, indent=2) + "\n"
    parse_manifest(contents)
    subprocess.run(["git", "init", "--template=", "--initial-branch=main", str(checkout)], check=True)
    files = {
        MANIFEST_FILE: contents,
        ".gitignore": "/.hermes-local/\n/.worktrees/\n",
        "README.md": f"# {name}\n\nThis repository holds the Hermes project manifest and workspace guidance.\n",
        "HERMES.md": (
            f"# {name} project guidance\n\n"
            "Record the project's goals, component responsibilities, and verification commands here.\n"
            "Use the project board to track planned work and record decisions alongside the relevant cards.\n"
        ),
        "AGENTS.md": (
            "# Workspace guidance\n\n"
            "Read HERMES.md for project guidance and hermes-project.json for the configured repositories.\n"
            "Follow the instructions in each component repository when working there.\n"
        ),
    }
    for path, content in files.items():
        (checkout / path).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(checkout), "add", "--force", "--", *files], check=True)
    subprocess.run(
        ["git", "-C", str(checkout), "-c", "core.hooksPath=/dev/null", "commit", "-m", "Initialize Hermes project workspace"],
        check=True,
    )


def create_workspace(parent, repo, name, visibility):
    if visibility not in ("private", "public"):
        raise ValueError("Enter private or public.")
    destination = destination_for(parent, repo)
    if not shutil.which("gh"):
        raise ValueError("Install and sign in to the GitHub CLI (gh) before creating a workspace repository.")
    with tempfile.TemporaryDirectory(dir=parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"
        seed_workspace(checkout, repo, name)
        destination_for(parent, repo)
        checkout.rename(destination)

    env = dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    result = subprocess.run(
        ["gh", "repo", "create", repo, f"--{visibility}", "--source", str(destination), "--remote", "origin", "--push"],
        cwd=destination, env=env,
    )
    if result.returncode:
        push = shlex.join(["git", "-C", str(destination), "push", "-u", "origin", "main"])
        raise RuntimeError(
            f"GitHub repository creation or initial push failed. The initial commit is at {destination}. "
            f"Check whether {repo} was created, set its origin if needed, and run {push} before retrying setup."
        )
    ref = ORIGIN_REFS + "main"
    if run_git(destination, "show-ref", "--verify", "--quiet", ref).returncode:
        subprocess.run(["git", "-C", str(destination), "fetch", "origin", "main"], check=True)
    approved_manifest(destination, ref=ref)
    return destination, ref
