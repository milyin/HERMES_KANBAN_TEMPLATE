"""Publish launcher-verified candidates and Architect reports from the host."""
# Copyright (c) 2026

from base64 import b64decode, b64encode
from dataclasses import dataclass, field, replace
import hashlib
from pathlib import Path
import re
from typing import Optional
from urllib.parse import quote, urlencode

from codex_session import WorkflowError
import github_app
from project import github_repo, relative_path


PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pull/([1-9][0-9]*)/?")
CARD_ID = re.compile(r"t_[0-9a-f]+")
REPORT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.md")


@dataclass(frozen=True)
class Predecessor:
    number: str
    branch: str
    sha: str
    merge_sha: str = ""


@dataclass(frozen=True)
class Candidate:
    name: str
    repository: str
    checkout: Path
    sha: str
    base_sha: str
    base: str
    branch: str
    number: str
    title: str
    permissions: tuple
    predecessor: Optional[Predecessor]


@dataclass(frozen=True)
class Publication:
    candidate: Candidate
    token: str = field(repr=False)
    bot: str


def clean_checkout(candidate):
    checkout = candidate.checkout
    if not checkout.is_absolute() or checkout.resolve() != checkout or not checkout.is_dir():
        raise WorkflowError("The verified component checkout is unavailable")
    if Path(github_app.git_read(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout:
        raise WorkflowError("The verified component checkout must be a Git root")
    if github_repo(github_app.git_read(checkout, "config", "--local", "--get", "remote.origin.url")) != candidate.repository:
        raise WorkflowError("The component checkout no longer matches its publication repository")
    if (github_app.git_read(checkout, "rev-parse", "--verify", "HEAD^{commit}") != candidate.sha
            or github_app.host_git_status(checkout)):
        raise WorkflowError("The component must remain clean at the launcher-verified commit")
    require_ancestor(checkout, candidate.base_sha, candidate.sha, "The tested head does not include the verified base")


def require_ancestor(checkout, before, after, message):
    try:
        github_app.git_read(checkout, "merge-base", "--is-ancestor", before, after)
    except ValueError as error:
        raise WorkflowError(message) from error


def parse_candidate(policy, component, card_id, title, *, stack_verifier=None):
    if not CARD_ID.fullmatch(card_id) or component.get("mode") != "pr":
        raise WorkflowError("Publication requires a PR component and a valid Kanban card")
    github_app.host_only()
    repository = github_repo(component["repository"])
    if github_repo(component["target"]) != repository:
        raise WorkflowError("The verified component has a different publication target")
    entry = next((repo for repo in [policy["workspace"], *policy.get("repositories", [])]
                  if github_repo(repo["url"]) == repository), None)
    if entry is None:
        raise WorkflowError("The component repository is outside the approved project")
    base = component["base_branch"]
    sha, base_sha = component["head_sha"], component["base_sha"]
    if not github_app.COMMIT.fullmatch(sha) or not github_app.COMMIT.fullmatch(base_sha) or sha == base_sha:
        raise WorkflowError("Provide the complete, distinct launcher-verified head and base commits")
    branch = f"kanban/{card_id}"
    if component["push_branch"] != branch or base == branch:
        raise WorkflowError("Publication must use the card's stable Kanban branch")
    url = component.get("pr_url")
    number = ""
    if url:
        match = PR_URL.fullmatch(url)
        if not match or match[1].casefold() != repository:
            raise WorkflowError("The saved pull request belongs to a different repository")
        number = match[2]

    parent = component.get("stack_parent")
    stack = component.get("stack_base")
    retargeted = component.get("stack_retargeted", False)
    predecessor = None
    if parent is not None or stack is not None or retargeted:
        if (not callable(stack_verifier) or not isinstance(parent, str) or not CARD_ID.fullmatch(parent)
                or parent == card_id or not isinstance(stack, dict) or type(retargeted) is not bool):
            raise WorkflowError("A stacked candidate requires current authorization from its predecessor card")
        match = PR_URL.fullmatch(stack.get("pr_url") or "")
        predecessor_branch = f"kanban/{parent}"
        predecessor_sha = stack.get("head_sha") or ""
        if (not match or match[1].casefold() != repository or stack.get("card") != parent
                or stack.get("branch") != predecessor_branch or not github_app.COMMIT.fullmatch(predecessor_sha)):
            raise WorkflowError("The stacked candidate does not match the authorized predecessor PR and commit")
        merge_sha = stack.get("merge_sha") or ""
        if retargeted:
            final = entry.get("final_branch") or entry.get("base_branch")
            if not number or not final or base != final or not github_app.COMMIT.fullmatch(merge_sha):
                raise WorkflowError("Retargeting requires the same draft, approved final branch and verified predecessor merge")
        elif base != predecessor_branch or base_sha != predecessor_sha or merge_sha:
            raise WorkflowError("The stacked candidate does not include the exact verified predecessor head")
        predecessor = Predecessor(match[2], predecessor_branch, predecessor_sha, merge_sha)
    elif not base or base != entry.get("base_branch"):
        raise WorkflowError("The verified component does not target its approved base branch")

    title = component.get("title") if title is None else title
    if (not isinstance(title, str) or not title.strip() or len(title) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in title)):
        raise WorkflowError("Supply the validated card title as a single line of up to 256 characters")
    checkout = Path(component["checkout"])
    candidate = Candidate(component["name"], repository, checkout, sha, base_sha, base, branch, number,
                          title.strip(), ("contents", "pull_requests"), predecessor)
    clean_checkout(candidate)
    if predecessor:
        stack_verifier(component)
        if predecessor.merge_sha:
            require_ancestor(checkout, predecessor.merge_sha, base_sha,
                             "The verified final base does not contain the predecessor merge commit")
    workflow_changes = github_app.git_read(checkout, "diff", "--no-ext-diff", "--no-textconv",
                                           "--name-only", base_sha, sha, "--", ".github/workflows/")
    if workflow_changes:
        return replace(candidate, permissions=(*candidate.permissions, "workflows"))
    return candidate


def branch_sha(repository, branch, token, *, missing=False):
    path = f"/repos/{repository}/git/ref/heads/{quote(branch, safe='/')}"
    try:
        data = github_app.api(path, token)
    except github_app.GitHubError as error:
        if missing and error.status == 404:
            return None
        raise
    obj = data.get("object") or {}
    sha = obj.get("sha", "")
    if data.get("ref") != f"refs/heads/{branch}" or obj.get("type") != "commit" or not github_app.COMMIT.fullmatch(sha):
        raise WorkflowError("GitHub did not return the exact requested branch")
    return sha


def pull_request(publication):
    candidate = publication.candidate
    path = f"/repos/{candidate.repository}/pulls"
    owner = candidate.repository.split("/", 1)[0]
    query = urlencode({"state": "all", "head": f"{owner}:{candidate.branch}", "per_page": 100})
    matches = github_app.api(f"{path}?{query}", publication.token)
    if not isinstance(matches, list) or len(matches) > 1:
        raise WorkflowError("The card branch does not identify a unique GitHub pull request")
    if not matches:
        if candidate.number:
            raise WorkflowError("The saved pull request no longer uses the card branch")
        return None
    number = str(matches[0].get("number"))
    if not re.fullmatch(r"[1-9][0-9]*", number) or candidate.number and candidate.number != number:
        raise WorkflowError("GitHub returned a different pull request from the saved handoff")
    pr = github_app.api(f"{path}/{number}", publication.token)
    if not isinstance(pr, dict) or str(pr.get("number")) != number:
        raise WorkflowError("GitHub returned an unexpected pull request")
    base, head, author = (pr.get(key) or {} for key in ("base", "head", "user"))
    for ref, branch in ((base, candidate.base), (head, candidate.branch)):
        repo = ref.get("repo") or {}
        if str(repo.get("full_name") or "").casefold() != candidate.repository or ref.get("ref") != branch:
            raise WorkflowError("The pull request head repository or base branch conflicts with the handoff")
    if pr.get("state") != "open" or pr.get("draft") is not True:
        raise WorkflowError("The card branch already has a closed or ready pull request")
    if (str(author.get("login") or "").casefold() != publication.bot
            or str(author.get("type") or "").casefold() != "bot"):
        raise WorkflowError("The existing draft was not authored by the configured GitHub App")
    url = PR_URL.fullmatch(pr.get("html_url") or "")
    if not url or url[1].casefold() != candidate.repository or url[2] != number:
        raise WorkflowError("GitHub did not return the expected pull request URL")
    return pr


def verify_predecessor(publication):
    candidate = publication.candidate
    predecessor = candidate.predecessor
    if not predecessor:
        return
    number = predecessor.number
    path = f"/repos/{candidate.repository}/pulls/{number}"
    pr = github_app.api(path, publication.token)
    source, target = (pr.get(key) or {} for key in ("head", "base"))
    if (str(pr.get("number")) != number
            or source.get("sha") != predecessor.sha or source.get("ref") != predecessor.branch
            or (pr.get("html_url") or "").casefold().rstrip("/") != f"https://github.com/{candidate.repository}/pull/{number}"
            or any(str((ref.get("repo") or {}).get("full_name") or "").casefold() != candidate.repository
                   for ref in (source, target))):
        raise WorkflowError("The predecessor PR no longer matches its reviewed repository, branch and commit")
    if predecessor.merge_sha:
        if pr.get("state") != "closed" or pr.get("merged") is not True or pr.get("merge_commit_sha") != predecessor.merge_sha:
            raise WorkflowError("GitHub did not confirm the reviewed predecessor merge")
    elif pr.get("state") != "open":
        raise WorkflowError("The predecessor PR no longer remains open at the verified commit")


def remote_state(publication):
    candidate, token = publication.candidate, publication.token
    target_base = branch_sha(candidate.repository, candidate.base, token)
    if target_base != candidate.base_sha:
        raise WorkflowError(f"The approved base moved in {candidate.repository}; verify the component against the new base")
    verify_predecessor(publication)
    remote = branch_sha(candidate.repository, candidate.branch, token, missing=True)
    pr = pull_request(publication)
    if pr:
        if pr["base"].get("sha") != target_base or pr["head"].get("sha") != remote or not remote:
            raise WorkflowError("GitHub branch and pull request commits disagree with the handoff")
        if remote != candidate.sha and not candidate.number:
            raise WorkflowError("The card branch already has a draft at a different commit")
    elif remote and remote != candidate.sha:
        raise WorkflowError("The card branch already exists at a different commit")
    if remote and remote != candidate.sha:
        require_ancestor(candidate.checkout, remote, candidate.sha, "The draft would require a non-fast-forward push")
    return remote, pr


def publish_prepared(publication, component, stack_verifier):
    candidate, token = publication.candidate, publication.token
    clean_checkout(candidate)
    if candidate.predecessor:
        stack_verifier(component)
    remote, pr = remote_state(publication)
    if remote != candidate.sha:
        # The explicit SHA refspec leaves the checkout branch and its tracking refs alone.
        github_app.push_candidate(candidate.checkout, candidate.repository, candidate.sha, candidate.branch, token)
        if branch_sha(candidate.repository, candidate.branch, token) != candidate.sha:
            raise WorkflowError("GitHub did not confirm the pushed commit on the card branch")
    if not pr:
        if branch_sha(candidate.repository, candidate.base, token) != candidate.base_sha:
            raise WorkflowError("The approved base moved before draft creation")
        verify_predecessor(publication)
        pr = pull_request(publication)
        if not pr:
            path = f"/repos/{candidate.repository}/pulls"
            try:
                github_app.api(path, token, {
                    "title": candidate.title, "head": candidate.branch, "base": candidate.base, "draft": True,
                    "body": (f"Candidate for Hermes Kanban card `{candidate.branch.split('/')[-1]}`.\n\n"
                             f"Verified commit: `{candidate.sha}`."),
                })
            except github_app.GitHubError as error:
                if error.status not in {None, 409, 422}:
                    raise
                if not pull_request(publication):
                    raise

    remote, pr = remote_state(publication)
    if not pr or remote != candidate.sha:
        raise WorkflowError("GitHub did not confirm the draft at the exact launcher-verified commit")
    return {
        "name": candidate.name, "repository": candidate.repository, "pr_url": pr["html_url"],
        "head_sha": candidate.sha, "published_head_sha": remote, "base_branch": candidate.base,
        "base_sha": candidate.base_sha, "push_branch": candidate.branch,
    }


def publish_candidates(policy, components, card_id, title=None, *, stack_verifier=None):
    components = tuple(components)
    candidates = [parse_candidate(policy, component, card_id, title, stack_verifier=stack_verifier)
                  for component in components]
    if len(candidates) != len({candidate.repository for candidate in candidates}):
        raise WorkflowError("Publish at most one candidate per repository for each card")
    config = github_app.load_config()
    publications = []
    for candidate in candidates:
        token = github_app.installation_token(config, candidate.repository, required_permissions=candidate.permissions)
        publication = Publication(candidate, token, f"{config['slug']}[bot]")
        remote_state(publication)
        publications.append(publication)
    return [publish_prepared(publication, component, stack_verifier)
            for publication, component in zip(publications, components)]


def publish_candidate(policy, component, card_id, title=None, *, stack_verifier=None):
    return publish_candidates(policy, [component], card_id, title, stack_verifier=stack_verifier)[0]


def report_blob(repository, commit, path, token):
    data = github_app.api(f"/repos/{repository}/git/commits/{commit}", token)
    tree = (data.get("tree") or {}).get("sha", "")
    if data.get("sha") != commit or not github_app.COMMIT.fullmatch(tree):
        raise WorkflowError("GitHub did not return the exact report commit tree")
    for index, part in enumerate(path.parts):
        data = github_app.api(f"/repos/{repository}/git/trees/{tree}", token)
        if data.get("truncated"):
            raise WorkflowError("GitHub did not return the complete report directory")
        entry = next((item for item in data["tree"] if item.get("path") == part), None)
        if not entry:
            return None
        tree = entry.get("sha", "")
        if not github_app.COMMIT.fullmatch(tree) or entry["type"] not in {"tree", "blob"}:
            raise WorkflowError("The approved report path is not a regular Git file")
        if entry["type"] == "blob" and index != len(path.parts) - 1:
            raise WorkflowError("The approved report directory is occupied by a Git file")
        if entry["type"] == "blob":
            if entry.get("mode") not in {"100644", "100755"}:
                raise WorkflowError("The remote report is not a regular Git file")
            return tree
    raise WorkflowError("The approved report path is a Git directory")


def verified_report(repository, commit, path, token, content):
    remote = report_blob(repository, commit, path, token)
    if not remote:
        return None
    data = github_app.api(f"/repos/{repository}/git/blobs/{remote}", token)
    blob = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
    if data.get("encoding") != "base64" or data.get("sha") != remote or remote != blob:
        raise WorkflowError("A different report already exists at the approved path")
    try:
        actual = b64decode("".join(data["content"].split()), validate=True)
    except (ValueError, KeyError) as error:
        raise WorkflowError("GitHub could not verify the remote report bytes") from error
    if actual != content:
        raise WorkflowError("A different report already exists at the approved path")
    return f"https://github.com/{repository}/blob/{commit}/{quote(path.as_posix(), safe='/')}"


def publish_report(policy, revision, report_name, content):
    github_app.host_only()
    if not github_app.COMMIT.fullmatch(revision) or not REPORT_NAME.fullmatch(report_name):
        raise WorkflowError("Provide an approved Git revision and a Markdown report filename")
    workspace = policy["workspace"]
    base, directory = workspace.get("base_branch"), policy.get("report_path")
    if not base or not directory:
        raise WorkflowError("Configure the workspace base branch and report path before publishing")
    repository = github_repo(workspace["url"])
    path = relative_path(directory) / report_name
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not isinstance(content, bytes) or not content or len(content) > 1024 * 1024:
        raise WorkflowError("Publish a non-empty report of at most 1 MiB")
    token = github_app.installation_token(github_app.load_config(), repository, required_permissions=("contents",))
    live = branch_sha(repository, base, token)
    existing = verified_report(repository, live, path, token, content)
    if existing:
        return existing
    endpoint = f"/repos/{repository}/contents/{quote(path.as_posix(), safe='/')}"
    try:
        result = github_app.api(endpoint, token, {
            "message": f"Publish Architect report {report_name}\n\nApproved project revision: {revision}",
            "branch": base, "content": b64encode(content).decode("ascii"),
        }, method="PUT")
    except github_app.GitHubError as error:
        if error.status not in {None, 409, 422}:
            raise
        latest = branch_sha(repository, base, token)
        verified = verified_report(repository, latest, path, token, content)
        if verified:
            return verified
        raise
    commit = (result.get("commit") or {}).get("sha", "")
    if not github_app.COMMIT.fullmatch(commit):
        raise WorkflowError("GitHub did not identify the report commit")
    latest = branch_sha(repository, base, token)
    verified = verified_report(repository, latest, path, token, content)
    immutable = verified if latest == commit else verified_report(repository, commit, path, token, content)
    if not verified or not immutable:
        raise WorkflowError("GitHub did not confirm the report bytes on the approved branch")
    return immutable
