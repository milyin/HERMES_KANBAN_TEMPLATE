"""Publish an exact local Architect report to an opted-in GitHub Wiki."""
# Copyright (c) 2026

import base64
from datetime import datetime
import os
import re
import subprocess
import tempfile

import github_app


REPORT_NAME = re.compile(r"Architect-([0-9]{8}T[0-9]{6}Z)\.md")
INDEX_NAME = "Architect-Reports.md"
INDEX_INTRO = b"# Architect reports\n\nProject status, technical decisions, and the next work planned by Architect.\n"


def _git(directory, operation, *args, data=None, env=None, config=()):
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "-c", "core.hooksPath=/dev/null", *config, operation, *args],
            env=github_app.git_env() if env is None else env, capture_output=True, timeout=180, **stdin,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"Could not run Git {operation} for Architect Wiki publication") from None
    if result.returncode:
        raise ValueError(f"Git {operation} failed for Architect Wiki publication (status {result.returncode})")
    return result.stdout


def _network_git(directory, token, operation, *args):
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return _git(
        directory, operation, *args,
        env={**github_app.git_env(), "GIT_ALLOW_PROTOCOL": "https",
             "HERMES_WIKI_GIT_HEADER": f"Authorization: Basic {basic}"},
        config=("-c", "credential.helper=", "-c", "http.followRedirects=false", "-c", "http.extraHeader=",
                "--config-env=http.extraHeader=HERMES_WIKI_GIT_HEADER"),
    )


def _remote_tip(directory, url, token):
    listing = _network_git(directory, token, "ls-remote", "--symref", "--", url, "HEAD")
    for line in listing.splitlines():
        reference, _, name = line.partition(b"\t")
        if name == b"HEAD" and reference.startswith(b"ref: refs/heads/"):
            branch = os.fsdecode(reference.removeprefix(b"ref: "))
            _git(directory, "check-ref-format", branch)
            break
    else:
        raise ValueError("The GitHub Wiki has no default branch. Create its first page before publishing reports.")
    _network_git(directory, token, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "--",
                 url, branch)
    revision = _git(directory, "rev-parse", "--verify", "FETCH_HEAD^{commit}").decode("ascii").strip()
    return branch, revision


def _file(directory, revision, name):
    entry = _git(directory, "ls-tree", "-z", revision, "--", name)
    if not entry:
        return None
    metadata, _, path = entry.partition(b"\t")
    mode, kind, oid = metadata.split()
    if not (path == name.encode() + b"\0" and mode in (b"100644", b"100755") and kind == b"blob"):
        raise ValueError(f"The GitHub Wiki path {name} must be a regular file")
    return mode.decode("ascii"), _git(directory, "cat-file", "blob", oid.decode("ascii"))


def _listed(index, page_url):
    # Compare canonical Markdown link targets independently of their visible labels.
    prefix, _, page = page_url.rpartition("/")
    pattern = rb"\]\(\s*<?(?i:" + re.escape(prefix.encode()) + rb")/" + re.escape(page.encode()) + rb">?\s*\)"
    return re.search(pattern, index) is not None


def _append_index(index, page_url, report_time):
    if _listed(index, page_url):
        return index
    separator = b""
    if index and not index.endswith(b"\n\n"):
        separator = b"\n" if index.endswith(b"\n") else b"\n\n"
    label = report_time.strftime("%Y-%m-%d %H:%M:%S UTC")
    return index + separator + f"- [{label}]({page_url})\n".encode()


def _commit(directory, parent, files, bot, report_name):
    # Build the commit from binary blobs. A Wiki's .gitattributes and Markdown
    # files cannot trigger filters or normalize report and index byte content.
    _git(directory, "read-tree", parent)
    for name, mode, content in files:
        oid = _git(directory, "hash-object", "-w", "--stdin", data=content).decode("ascii").strip()
        _git(directory, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{name}")
    tree = _git(directory, "write-tree").decode("ascii").strip()
    email = f"{bot}@users.noreply.github.com"
    identity = {**github_app.git_env(), "GIT_AUTHOR_NAME": bot, "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": bot, "GIT_COMMITTER_EMAIL": email}
    return _git(directory, "commit-tree", tree, "-p", parent, "-m", f"Publish {report_name}",
                env=identity).decode("ascii").strip()


def publish_report(repository, name, content, *, config_path=None):
    """Publish and verify a local report and its index link on the Wiki's live default branch."""
    github_app.host_only()
    match = REPORT_NAME.fullmatch(name) if isinstance(name, str) else None
    if not github_app.valid_repo(repository) or match is None:
        raise ValueError("Provide a GitHub owner/repo and a timestamped Architect Markdown report filename")
    try:
        report_time = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
    except ValueError:
        raise ValueError("The Architect report filename contains an invalid UTC timestamp") from None
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not isinstance(content, bytes) or not content:
        raise ValueError("Publish a non-empty Architect report")

    config = github_app.load_config(config_path, wiki_repository=repository)
    token = github_app.installation_token(config, repository, required_permissions=("contents",))
    url = f"https://github.com/{repository}.wiki.git"
    page_url = f"https://github.com/{repository}/wiki/{name.removesuffix('.md')}"
    with tempfile.TemporaryDirectory(prefix="hermes-wiki-") as directory:
        _git(directory, "init", "--quiet", "--bare", "--template=")
        branch, base = _remote_tip(directory, url, token)
        report = _file(directory, base, name)
        if report is not None and report[1] != content:
            raise ValueError(f"A different Architect report already exists on the GitHub Wiki at {name}")
        index = _file(directory, base, INDEX_NAME)
        mode, previous = index if index is not None else ("100644", INDEX_INTRO)
        updated = _append_index(previous, page_url, report_time)
        files = []
        if report is None:
            files.append((name, "100644", content))
        if index is None or updated != previous:
            files.append((INDEX_NAME, mode, updated))
        if not files:
            return page_url
        commit = _commit(directory, base, files, config["slug"] + "[bot]", name.removesuffix(".md"))
        try:
            _network_git(directory, token, "push", "--quiet", "--no-verify", "--", url, f"{commit}:{branch}")
        except ValueError as error:
            push_error = error
        else:
            push_error = None

        # A failed or interrupted push can already have landed. Read back the live
        # default branch before reporting failure or letting the caller retry.
        try:
            _, published = _remote_tip(directory, url, token)
            actual_report = _file(directory, published, name)
            actual_index = _file(directory, published, INDEX_NAME)
        except ValueError:
            if push_error is not None:
                raise push_error from None
            raise
        if actual_report is not None and actual_report[1] == content and actual_index is not None:
            if _listed(actual_index[1], page_url):
                return page_url
        if push_error is not None:
            raise push_error
        raise ValueError("GitHub did not verify both the exact Architect Wiki page and its index link")
