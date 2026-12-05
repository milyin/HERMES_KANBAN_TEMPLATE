"""Git workspace preparation and verification for the Kanban launcher."""

import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from codex_session import WorkflowError


GITHUB_REPO = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
PR_PATTERN = re.compile(rf"https://github\.com/({GITHUB_REPO})/pull/([1-9][0-9]*)/?", re.IGNORECASE)
PR_FIELDS = ("url,state,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,"
             "mergeable,mergeCommit,isDraft,statusCheckRollup")


def command(args, *, cwd=None, env=None, timeout=90):
    try:
        result = subprocess.run(args, cwd=cwd, env=env, text=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except FileNotFoundError as exc:
        raise WorkflowError(f"Install {args[0]} on the Hermes host") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(f"{args[0]} did not respond within {timeout} seconds") from exc
    if result.returncode:
        diagnostic = result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        raise WorkflowError(f"{args[0]}: {diagnostic[-1600:]}")
    return result.stdout.strip()


def git(workspace, *args, timeout=90):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
    return command(["git", "-c", "core.fsmonitor=false", "-C", str(workspace), *args], env=env, timeout=timeout)


def remote_url(value):
    if re.fullmatch(GITHUB_REPO, value):
        return f"https://github.com/{value}"
    parsed = urlsplit(value)
    permitted_user = parsed.username in (None, "git") if parsed.scheme == "ssh" else parsed.username is None
    if (parsed.scheme in ("https", "ssh") and parsed.hostname and permitted_user and not parsed.password
            and parsed.path.strip("/") and not parsed.query and not parsed.fragment
            and not any(char.isspace() for char in value)):
        return value
    if re.fullmatch(r"git@[A-Za-z0-9.-]+:[A-Za-z0-9_./-]+", value):
        return value
    raise WorkflowError("Provide a repository as owner/repo, an HTTPS Git URL, or a Git SSH URL")


def remote_identity(value):
    url = urlsplit(remote_url(value))
    if not url.hostname:
        url = urlsplit("ssh://" + value.replace(":", "/", 1))
    path = url.path.strip("/").removesuffix(".git")
    if url.hostname == "github.com":
        path = path.lower()
    return url.hostname.lower(), path


def github_repo(repository):
    host, name = remote_identity(repository)
    if host != "github.com" or not re.fullmatch(GITHUB_REPO, name):
        raise WorkflowError("PR verification requires a GitHub repository")
    return name


def read_pr(url, repository):
    target = PR_PATTERN.fullmatch(url)
    if not target or target[1].lower() != repository.lower():
        raise WorkflowError(f"Provide a GitHub PR URL for {repository}")
    return json.loads(command(["gh", "pr", "view", url, "--repo", repository, "--json", PR_FIELDS]))


def head_repository(pr):
    repo = pr.get("headRepository") or {}
    owner = (pr.get("headRepositoryOwner") or {}).get("login")
    name = repo.get("nameWithOwner") or (f"{owner}/{repo['name']}" if owner and repo.get("name") else None)
    if not name or not re.fullmatch(GITHUB_REPO, name):
        raise WorkflowError("The PR head repository is unavailable")
    return name


def git_evidence(workspace):
    head = git(workspace, "rev-parse", "HEAD")
    remotes = git(workspace, "for-each-ref", "--format=%(refname)", "refs/remotes")
    unpublished = git(workspace, "rev-list", "--count", "HEAD", "--not", "--remotes") if remotes else None
    if os.environ.get("HERMES_KANBAN_TASK"):
        changes = git(workspace, "status", "--porcelain=v1", "--untracked-files=all").splitlines()
    else:
        from github_app import host_git_status

        changes = host_git_status(workspace)
    return {
        "head_sha": head,
        "local_changes": changes,
        "unpushed_commits": int(unpublished) if unpublished is not None else None,
    }


def git_root(workspace):
    try:
        return Path(git(workspace, "rev-parse", "--show-toplevel")).resolve()
    except WorkflowError:
        return None


def verify_native_worktree(workspace, source, branch):
    source = Path(source).resolve()
    if workspace == source or git_root(workspace) != workspace or git_root(source) != source:
        raise WorkflowError("Use the Hermes-created card worktree from this board's source checkout")
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    workspace_common = Path(git(workspace, *common)).resolve()
    workspace_git = Path(git(workspace, "rev-parse", "--absolute-git-dir")).resolve()
    if workspace_git == workspace_common or workspace_common != Path(git(source, *common)).resolve():
        raise WorkflowError("The card worktree does not belong to this board's source checkout")
    actual = git(workspace, "branch", "--show-current")
    if not branch or actual != branch:
        raise WorkflowError(f"The card worktree is on {actual or 'a detached HEAD'}. Expected the Hermes branch {branch}.")


def native_origin(workspace):
    if "origin" in git(workspace, "remote").splitlines():
        return git(workspace, "config", "--local", "--get", "remote.origin.url")
    return None


def native_pr_base(workspace, repository):
    try:
        tracking = git(workspace, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    except WorkflowError:
        tracking = None
    if tracking and tracking.startswith("refs/remotes/origin/"):
        return tracking.removeprefix("refs/remotes/origin/")
    info = json.loads(command(["gh", "repo", "view", repository, "--json", "defaultBranchRef"]))
    branch = (info.get("defaultBranchRef") or {}).get("name")
    if not branch:
        raise WorkflowError("Specify the PR base branch in the card intake")
    return branch


def prepare_native_workspace(workspace, source, branch, intake, previous):
    verify_native_worktree(workspace, source, branch)
    if "components" in intake:
        raise WorkflowError("Use one native card worktree for this single-repository board")
    requested_repo, requested_branch, url = (intake.get(key) for key in ("repository", "branch", "pr"))
    origin = native_origin(workspace)
    if requested_repo and (not origin or remote_identity(requested_repo) != remote_identity(origin)):
        raise WorkflowError("Use the board worktree's origin for a single-repository card")
    publication = intake["deliverable"] == "pr"
    if url and not publication:
        raise WorkflowError("Select a PR deliverable to update an existing pull request")
    if publication and not origin:
        raise WorkflowError("Configure a GitHub origin on the source checkout or use a local-only deliverable")
    target = github_repo(origin) if publication else None
    if previous:
        if (previous.get("workspace_mode") != "single-repository" or previous["cwd"] != str(workspace)
                or previous["source_workspace"] != str(source) or previous["push_branch"] != branch
                or previous["target"] != target):
            raise WorkflowError("The saved session uses a different worktree, branch or deliverable")
        known = previous.get("verified_pr") or previous["initial_pr"]
        if url and (not known or url.rstrip("/").lower() != known.rstrip("/").lower()):
            raise WorkflowError("The saved worktree is associated with a different pull request")
        if publication and requested_branch and requested_branch not in {branch, previous["base_branch"]}:
            raise WorkflowError("The saved pull request targets a different base branch")
        return previous

    base = None
    if url:
        pr = read_pr(url, target)
        if (pr["state"] != "OPEN" or pr["headRefName"] != branch or head_repository(pr).lower() != target):
            raise WorkflowError(f"Use an open pull request from this repository's Hermes branch {branch}")
        if requested_branch and requested_branch not in {branch, pr["baseRefName"]}:
            raise WorkflowError("The existing PR targets a different base branch")
        base = pr["baseRefName"]
        url = pr["url"]
    elif publication:
        base = requested_branch or native_pr_base(workspace, target)
    if base:
        if base == branch or base.startswith("-"):
            raise WorkflowError("Choose a PR base different from the Hermes card branch")
        git(workspace, "check-ref-format", f"refs/heads/{base}")
    return {"workspace_mode": "single-repository", "source_workspace": str(source), "cwd": str(workspace),
            "repository": origin, "branch": base, "target": target, "initial_pr": url,
            "base_branch": base, "push_branch": branch, "push_repository": None,
            "starting_head_sha": git(workspace, "rev-parse", "HEAD")}


def prepare_workspace(card_workspace, kind, card_id, intake, previous_work):
    repository, branch, pr_url = (intake.get(key) for key in ("repository", "branch", "pr"))
    if intake["deliverable"] == "pr" and not repository:
        raise WorkflowError("Which GitHub repository should receive the PR?")
    if pr_url and intake["deliverable"] != "pr":
        raise WorkflowError("Select a PR deliverable when updating an existing PR")
    if not repository:
        if branch or kind == "worktree" or git_root(card_workspace) == card_workspace:
            raise WorkflowError("Identify the repository and branch for this Git workspace")
        if previous_work and previous_work["repository"]:
            raise WorkflowError("The saved session belongs to a repository. Restore its repository and branch on the card")
        return {"cwd": str(card_workspace), "repository": None, "branch": None, "initial_pr": None,
                "push_branch": None, "push_repository": None, "target": None}

    repository = remote_url(repository)
    target = github_repo(repository) if intake["deliverable"] == "pr" else None
    head = read_pr(pr_url, target) if pr_url else None
    if head:
        if head["state"] != "OPEN":
            raise WorkflowError("The existing PR must be open")
        if branch and head["headRefName"] != branch:
            raise WorkflowError(f"The PR head is {head['headRefName']}; clarify the requested branch")
        branch = head["headRefName"]
    if not branch or branch.startswith("-"):
        raise WorkflowError("Specify the starting Git branch")
    git(card_workspace, "check-ref-format", f"refs/heads/{branch}")
    if previous_work:
        if not previous_work["repository"] or remote_identity(previous_work["repository"]) != remote_identity(repository):
            raise WorkflowError("The saved session belongs to a different repository")
        prior_pr = previous_work.get("verified_pr") or previous_work["initial_pr"]
        if pr_url and (not prior_pr or pr_url.rstrip("/") != prior_pr.rstrip("/")):
            raise WorkflowError("The saved session belongs to different repository work or a different PR")
        expected_branches = {previous_work["branch"], previous_work["push_branch"]}
        if branch not in expected_branches or target != previous_work["target"]:
            raise WorkflowError("The saved session belongs to a different branch or deliverable type")
        cwd = Path(previous_work["cwd"])
        if not cwd.is_relative_to(card_workspace) or git_root(cwd) != cwd:
            raise WorkflowError("The saved Git checkout is unavailable in the card workspace")
        return previous_work

    head_url = remote_url(head_repository(head)) if head else repository
    if kind == "worktree":
        cwd = card_workspace
        if git_root(cwd) != cwd:
            raise WorkflowError("The native Hermes worktree is unavailable")
        remotes = git(cwd, "remote").splitlines()
        identities = set()
        for name in remotes:
            try:
                identities.add(remote_identity(git(cwd, "config", "--get", f"remote.{name}.url")))
            except (ValueError, WorkflowError):
                continue
        if not identities.intersection({remote_identity(repository), remote_identity(head_url)}):
            raise WorkflowError("The native worktree is attached to a different repository")
        evidence = git_evidence(cwd)
        if evidence["local_changes"] or evidence["unpushed_commits"] != 0:
            raise WorkflowError("The native worktree already contains local work; resolve it before starting")
        git(cwd, "fetch", "--no-tags", "--", head_url, f"refs/heads/{branch}")
        fetched = git(cwd, "rev-parse", "FETCH_HEAD")
        if head and fetched != head["headRefOid"]:
            raise WorkflowError("The PR head changed during setup; unblock the card to check the new revision")
        git(cwd, "reset", "--keep", fetched)
    else:
        cwd = card_workspace / "repository"
        if cwd.exists() and git_root(cwd) != cwd:
            raise WorkflowError("The card's repository directory already exists and is not a Git checkout")
        if not cwd.exists():
            git(card_workspace, "clone", "--branch", branch, "--single-branch", "--", head_url, str(cwd), timeout=300)
        if remote_identity(git(cwd, "config", "--get", "remote.origin.url")) != remote_identity(head_url):
            raise WorkflowError("The existing scratch checkout belongs to a different repository")
        if head and git(cwd, "rev-parse", "HEAD") != head["headRefOid"]:
            raise WorkflowError("The scratch checkout differs from the current PR head")
        if not head:
            card_branch = f"kanban/{card_id}"
            if git(cwd, "branch", "--show-current") != card_branch:
                git(cwd, "switch", "--create", card_branch)

    local_branch = git(cwd, "branch", "--show-current")
    if not local_branch:
        raise WorkflowError("The card workspace needs a named Git branch")
    return {
        "cwd": str(cwd), "repository": repository, "branch": branch,
        "initial_pr": head["url"] if head else None, "target": target,
        "push_branch": head["headRefName"] if head else local_branch,
        "push_repository": head_url if head else None,
        "base_branch": head["baseRefName"] if head else branch,
    }


def find_pr(work, head_sha, proposed_url=None, *, merged=False):
    url = work.get("verified_pr") or work["initial_pr"] or proposed_url
    expected_repo = github_repo(work["push_repository"] or work["repository"])
    if url:
        pr = read_pr(url, work["target"])
    else:
        prs = json.loads(command([
            "gh", "pr", "list", "--repo", work["target"], "--head", work["push_branch"],
            "--state", "open", "--json", PR_FIELDS,
        ]))
        matching = [pr for pr in prs if pr["baseRefName"] == work["base_branch"]
                    and pr["headRefName"] == work["push_branch"]
                    and head_repository(pr).lower() == expected_repo]
        exact = [pr for pr in matching if pr["headRefOid"] == head_sha]
        matching = exact or matching
        if len(matching) != 1:
            raise WorkflowError(f"No unique open PR found for {expected_repo}:{work['push_branch']} "
                                f"into {work['base_branch']}; provide the published PR URL")
        pr, = matching
    target = PR_PATTERN.fullmatch(pr["url"])
    if not target or target[1].lower() != work["target"].lower():
        raise WorkflowError("The PR belongs to a different target repository")
    if pr["state"] != ("MERGED" if merged else "OPEN"):
        raise WorkflowError("The PR is not merged" if merged else "The PR is not open")
    if pr["baseRefName"] != work["base_branch"] or pr["headRefName"] != work["push_branch"]:
        raise WorkflowError("The PR targets a different base or head branch")
    head_repo = head_repository(pr)
    if head_repo.lower() != expected_repo:
        raise WorkflowError(f"The PR head belongs to a different repository: {head_repo}; expected {expected_repo}")
    return pr_evidence(pr)


def pr_evidence(pr):
    checks = [{"name": check.get("name") or check.get("context"),
               "state": check.get("conclusion") or check.get("status") or check.get("state"),
               "url": check.get("detailsUrl") or check.get("targetUrl")}
              for check in (pr.get("statusCheckRollup") or [])]
    return {"pr_url": pr["url"], "head_sha": pr["headRefOid"], "mergeable": pr["mergeable"],
            "head_repository": head_repository(pr), "base_branch": pr["baseRefName"], "checks": checks}


def verify_pr_checkout(work, evidence, proposed_url=None, declared_checkout=None, *, merged=False):
    primary = Path(work["cwd"]).resolve()
    primary_head = evidence["head_sha"]
    pr = find_pr(work, primary_head, proposed_url, merged=merged)
    published = pr["head_sha"]
    # Keep the GitHub identity for recovery without certifying the checkout's HEAD.
    evidence.update(pr_url=pr["pr_url"], published_head_sha=published)
    checkout = primary
    local = evidence
    if work.get("workspace_mode") == "single-repository" and declared_checkout not in (None, "."):
        raise WorkflowError("Verify the PR in the native Hermes card worktree")
    if declared_checkout is not None:
        relative = Path(declared_checkout)
        checkout = (primary / relative).resolve()
        if relative.is_absolute() or not checkout.is_relative_to(primary) or not checkout.is_dir():
            raise WorkflowError("The verification checkout must be a relative Git checkout inside the card workspace")
        if git_root(checkout) != checkout:
            raise WorkflowError(f"The verification path is not a Git checkout root: {checkout}")
        if checkout != primary:
            origin = git(checkout, "config", "--get", "remote.origin.url")
            if remote_identity(origin) != ("github.com", pr["head_repository"].lower()):
                raise WorkflowError(f"The verification checkout at {checkout} belongs to a different repository")
            local = git_evidence(checkout)
    if evidence["local_changes"]:
        raise WorkflowError(f"Uncommitted files remain in the primary checkout {primary}: "
                            + ", ".join(evidence["local_changes"][:12]))
    if local["local_changes"]:
        raise WorkflowError(f"Uncommitted files remain in the verification checkout {checkout}: "
                            + ", ".join(local["local_changes"][:12]))
    if local["head_sha"] != published:
        raise WorkflowError(f"Published PR head {published} differs from {checkout} at {local['head_sha']} "
                            f"(primary checkout {primary} at {primary_head}). Use the clean checkout at the "
                            "published commit or publish the newer local work")
    if checkout != primary and primary_head != published:
        try:
            git(checkout, "merge-base", "--is-ancestor", primary_head, published)
        except WorkflowError as exc:
            raise WorkflowError(f"Cannot verify that primary checkout {primary} at {primary_head} is an "
                                f"ancestor of published head {published} in {checkout}; reconcile without "
                                "discarding local work") from exc
    evidence.update(pr, verification_checkout=str(checkout), unpushed_commits=0)
