"""Acquire a project workspace checkout alongside the template."""
# Copyright (c) 2026

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from project import (
    HOME_NAME, MANIFEST_FILE, approved_file, approved_manifest, deployment_home, github_repo, parse_manifest, run_git,
    require_dedicated_install_parent, validate_workspace,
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


def clone_workspace(parent, url, select_ref):
    repo = github_repo(url)
    destination = destination_for(parent, url)
    print(f"Cloning {repo} into {destination}")
    with tempfile.TemporaryDirectory(dir=parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"
        subprocess.run(["git", "clone", "--no-checkout", "--", url, str(checkout)], check=True)
        ref = select_ref(checkout, destination)
        manifest, revision = approved_manifest(checkout, ref=ref)
        for doc in manifest.get("authoritative_docs", []):
            approved_file(checkout, revision, doc)
        branch = ref.removeprefix(ORIGIN_REFS)
        subprocess.run(["git", "-C", str(checkout), "switch", "-C", branch, "--track", ref], check=True)
        validate_workspace(checkout, manifest, home=deployment_home(destination, external=True))
        destination_for(parent, url)
        checkout.rename(destination)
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
