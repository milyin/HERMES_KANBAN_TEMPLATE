"""Acquire a project workspace checkout alongside the template."""
# Copyright (c) 2026

import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit

from project import (
    HOME_NAME, WORKSPACE_NAME, deployment_home, github_repo, run_git, require_dedicated_install_parent,
    validate_git_workspace,
)


ORIGIN_REFS = "refs/remotes/origin/"
TEMPLATE_NAME = ".hermes-kanban-workflow"
WORKPROMPTS_NAME = ".hermes-kanban-project-workflow"
DEPLOYMENT_NAMES = frozenset((HOME_NAME, TEMPLATE_NAME, WORKPROMPTS_NAME))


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


def workspace_destination(parent):
    parent = Path(parent).resolve(strict=True)
    require_dedicated_install_parent(parent / HOME_NAME)
    destination = parent / WORKSPACE_NAME
    if destination.is_symlink() or destination.exists() and not destination.is_dir():
        raise ValueError(f"The workspace destination {destination} is occupied.")
    deployment_home(destination, external=True)
    return destination


def destination_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def workprompts_destination(workspace, template, value):
    parent = workspace.parent
    path = Path(os.path.abspath(parent / Path(value).expanduser()))
    if path.parent.resolve() != parent:
        raise ValueError(f"Choose a project workflow prompts checkout directly under {parent}.")
    path = parent / path.name
    reserved = {destination_key(workspace.name), HOME_NAME, TEMPLATE_NAME}
    if template.parent == parent:
        reserved.add(destination_key(template.name))
    if (destination_key(path.name) in reserved or path.is_relative_to(template) or template.is_relative_to(path)):
        raise ValueError("Choose a project workflow prompts checkout alongside the project workspace and template.")
    if path.is_symlink() or path.exists() and not path.is_dir():
        raise ValueError(f"The project workflow prompts path {path} is occupied.")
    if path.is_dir() and any(path.iterdir()):
        validate_git_workspace(path)
        common = git_common_directory(path)
        for checkout in (workspace, template):
            checkout_common = git_common_directory(checkout)
            if checkout_common is not None and common is not None and checkout_common.samefile(common):
                raise ValueError(f"Project workflow prompts must use a separate Git repository from {checkout}.")
    return path


def git_common_directory(path):
    result = run_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return None if result.returncode else Path(result.stdout.rstrip("\n"))


def verify_independent_workspace(path):
    own = run_git(path, "rev-parse", "--absolute-git-dir")
    shared = git_common_directory(path)
    if own.returncode or shared is None or Path(own.stdout.rstrip("\n")).resolve() != shared.resolve():
        raise ValueError(f"The workspace destination {path} must be an independent Git checkout.")


def workprompts_request(value, *, github_shorthand=False):
    value = os.fspath(value)
    if value.startswith("file://"):
        url = urlsplit(value)
        if url.netloc not in ("", "localhost") or not url.path.startswith("/") or url.query or url.fragment:
            raise ValueError("Use a file:///absolute/path URL for a local project workflow repository.")
        return Path(unquote(url.path))
    if "://" in value or value.startswith("git@"):
        return github_clone_url(value)
    path = Path(value).expanduser()
    if value.startswith(("./", "../")):
        return path.absolute()
    if (github_shorthand and not path.exists() and value.count("/") == 1
            and not value.startswith(("/", "~/"))):
        try:
            return github_clone_url(value)
        except ValueError:
            pass
    return path


def workprompts_source(destination, source):
    if not isinstance(source, Path):
        return source
    source = source.expanduser().resolve()
    if source == destination:
        return None
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError("Choose a local project workflow source separate from the installed prompts checkout.")
    if not source.is_dir():
        raise ValueError(f"The local project workflow source is unavailable: {source}")
    bare = run_git(source, "rev-parse", "--is-bare-repository")
    if bare.returncode or bare.stdout.strip() != "true":
        validate_git_workspace(source)
    return source.as_uri()


def validate_workprompts_checkout(checkout, source):
    if not source.startswith("file://"):
        validate_download_checkout(checkout, source)
        return
    validate_git_workspace(checkout)
    origin = run_git(checkout, "config", "--local", "--get", "remote.origin.url")
    if origin.returncode or origin.stdout.rstrip("\n") != source:
        raise ValueError(f"{checkout} must have origin {source}")


def validate_download_checkout(checkout, url):
    validate_git_workspace(checkout)
    origin = run_git(checkout, "config", "--local", "--get", "remote.origin.url")
    if origin.returncode or github_repo(origin.stdout.rstrip("\n")) != github_repo(url):
        raise ValueError(f"{checkout} must have origin {github_repo(url)}")


def destination_state(destination, url):
    if not destination.exists():
        return "missing"
    if not any(destination.iterdir()):
        return "empty"
    try:
        validate_download_checkout(destination, url)
    except ValueError as error:
        raise ValueError(f"The destination {destination} is occupied by a different checkout or files.") from error
    return "checkout"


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


def checkout_download_branch(checkout, destination, select_ref, *, fresh):
    ref = select_ref(checkout, destination)
    if ref is None:
        return
    result = run_git(checkout, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if result.returncode:
        raise ValueError(f"Could not resolve fetched branch {ref}")
    if fresh:
        branch = ref.removeprefix(ORIGIN_REFS)
        subprocess.run(["git", "-C", str(checkout), "switch", "-C", branch, "--track", ref], check=True)
    else:
        preserved = align_existing_checkout(checkout, ref, result.stdout.strip())
        if preserved:
            print(f"Keeping the current checkout at {checkout} because {preserved}.")


def publish_download(checkout, destination, empty):
    # A fresh destination is reserved with mkdir before the final rename.
    # An existing empty destination must still be the same directory.
    reserved = empty is None
    if reserved:
        try:
            destination.mkdir()
        except FileExistsError as error:
            raise ValueError(f"The destination {destination} appeared during download.") from error
        empty = destination.lstat()
    try:
        before = destination.lstat()
        if (not stat.S_ISDIR(before.st_mode) or (before.st_dev, before.st_ino) != (empty.st_dev, empty.st_ino)
                or any(destination.iterdir())):
            raise ValueError(f"The destination {destination} changed during download.")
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


def clone_workspace(parent, url, select_ref):
    repo = github_repo(url)
    destination = workspace_destination(parent)
    state = destination_state(destination, url)
    parent = destination.parent
    if state == "checkout":
        verify_independent_workspace(destination)
        print(f"Fetching origin branches in the existing checkout at {destination}. Local work is preserved.")
        validate_download_checkout(destination, url)
        subprocess.run(
            ["git", "-C", str(destination), "fetch", "--prune", "--no-prune-tags", "--no-tags",
             "--no-recurse-submodules", "origin",
             "+refs/heads/*:refs/remotes/origin/*"],
            check=True,
        )
        # A single-branch checkout can lack origin/HEAD. Refresh the symbolic
        # default where the remote declares one, without changing the local HEAD.
        run_git(destination, "remote", "set-head", "origin", "--auto")
        checkout_download_branch(destination, destination, select_ref, fresh=False)
        return destination

    empty = destination.lstat() if state == "empty" else None
    print(f"Cloning {repo} into {destination}")
    with tempfile.TemporaryDirectory(dir=parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"
        subprocess.run(["git", "clone", "--no-checkout", "--", url, str(checkout)], check=True)
        checkout_download_branch(checkout, destination, select_ref, fresh=True)
        deployment_home(destination, external=True)
        publish_download(checkout, destination, empty)
    return destination


def import_workspace(parent, source):
    destination = workspace_destination(parent)
    source = Path(source).resolve(strict=True)
    validate_git_workspace(source)
    if source == destination:
        verify_independent_workspace(destination)
        return destination
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError("Choose a local Git workspace separate from the installation checkout.")
    uri = source.as_uri()
    if destination.exists() and any(destination.iterdir()):
        validate_git_workspace(destination)
        verify_independent_workspace(destination)
        recorded = run_git(destination, "config", "--local", "--get", "hermes.workspaceSource")
        if recorded.returncode or recorded.stdout.rstrip("\n") != uri:
            raise ValueError(f"The workspace destination {destination} already contains a different checkout.")
        return destination
    empty = destination.lstat() if destination.exists() else None
    print(f"Importing committed work into {destination}. Uncommitted changes stay at {source}.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"

        def git(directory, *args):
            subprocess.run(["git", "-C", str(directory), *map(str, args)], check=True)

        git(destination.parent, "-c", "core.hooksPath=/dev/null", "clone", "--no-local",
            "--origin", "workspace-source", "--", uri, checkout)
        git(checkout, "remote", "remove", "workspace-source")
        origin = run_git(source, "config", "--local", "--get", "remote.origin.url")
        if origin.returncode == 0:
            url = origin.stdout.rstrip("\n")
            local_origin = source / url
            if ":" not in url and local_origin.is_dir():
                url = str(local_origin.resolve())
            git(checkout, "remote", "add", "--", "origin", url)
            git(checkout, "fetch", "--no-tags", "--no-recurse-submodules", "--", uri,
                "+refs/remotes/origin/*:refs/remotes/origin/*")
            default = run_git(source, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
            if default.returncode == 0:
                git(checkout, "symbolic-ref", "refs/remotes/origin/HEAD", default.stdout.strip())
            branch = run_git(source, "symbolic-ref", "--quiet", "--short", "HEAD")
            upstream = run_git(source, "rev-parse", "--symbolic-full-name", "@{upstream}")
            if branch.returncode == 0 and upstream.returncode == 0 and upstream.stdout.startswith(ORIGIN_REFS):
                git(checkout, "branch", "--set-upstream-to", upstream.stdout.strip(), branch.stdout.strip())
        git(checkout, "config", "--local", "hermes.workspaceSource", uri)
        git(checkout, "config", "--local", "hermes.workspaceSourceName", source.name)
        deployment_home(destination, external=True)
        publish_download(checkout, destination, empty)
    return destination


def clone_workprompts(destination, source, select_ref):
    if destination.exists() and any(destination.iterdir()):
        validate_workprompts_checkout(destination, source)
        return destination
    empty = destination.lstat() if destination.exists() else None
    print(f"Cloning project workflow prompts into {destination}.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".workprompts-") as temporary:
        checkout = Path(temporary) / "repository"
        subprocess.run(["git", "clone", "--no-local", "--no-checkout", "--", source, str(checkout)], check=True)
        validate_workprompts_checkout(checkout, source)
        checkout_download_branch(checkout, destination, select_ref, fresh=True)
        publish_download(checkout, destination, empty)
    return destination


def seed_workspace(checkout):
    subprocess.run(["git", "init", "--template=", "--initial-branch=main", str(checkout)], check=True)
    subprocess.run(
        ["git", "-C", str(checkout), "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty",
         "-m", "Initialize repository"],
        check=True,
    )


def create_workspace(parent, repo, visibility):
    if visibility not in ("private", "public"):
        raise ValueError("Enter private or public.")
    github_repo(repo)
    destination = workspace_destination(parent)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"The workspace destination {destination} is occupied.")
    empty = destination.lstat() if destination.exists() else None
    if not shutil.which("gh"):
        raise ValueError("Install and sign in to the GitHub CLI (gh) before creating a workspace repository.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".workspace-") as temporary:
        checkout = Path(temporary) / "repository"
        seed_workspace(checkout)
        deployment_home(destination, external=True)
        publish_download(checkout, destination, empty)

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
    validate_download_checkout(destination, repo)
    return destination
