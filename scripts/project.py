"""Portable project manifests and deployment-local Hermes project registration."""
# Copyright (c) 2026

from contextlib import ExitStack, closing, contextmanager
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import sys
import tempfile

from profile_names import installed_profile_names, profile_directory


MANIFEST_FILE = "hermes-project.json"
HOME_NAME = ".hermes-local"
WORKSPACE_NAME = ".hermes-kanban-project-workspace"
PROJECT_REF_FILE = Path("kanban-workflow/project-ref")
PROJECT_SOURCE_FILE = Path("kanban-workflow/project-source")
PROJECT_ADOPTION_FILE = Path("kanban-workflow/project-adoption.json")
WORKSPACE_ROOT_FILE = Path("kanban-workflow/workspace-root")
PLAIN_REPOSITORY_FILE = Path("kanban-workflow/plain-repository.json")
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
GITHUB_REPO = re.compile(
    r"(?:(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:))?"
    r"([a-z0-9][a-z0-9-]*/[a-z0-9_.-]+)(?:\.git)?/?", re.IGNORECASE | re.ASCII,
)
GITHUB_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
KANBAN_PINS = (
    "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID",
    "HERMES_KANBAN_WORKSPACES_ROOT", "HERMES_KANBAN_ATTACHMENTS_ROOT",
)


def github_repo(remote):
    match = GITHUB_REPO.fullmatch(remote)
    if not match:
        raise ValueError("Expected a GitHub owner/repo or a credential-free GitHub clone URL")
    key = match[1].lower().removesuffix(".git")
    if key.rsplit("/", 1)[-1] in {"", ".", ".."}:
        raise ValueError(f"Invalid GitHub repository: {remote!r}")
    return key


def string(data, key):
    value = data.get(key)
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(f"{key} must be a non-empty string without control characters")
    return value


def relative_path(value):
    path = PurePosixPath(value)
    if (str(path) != value or not path.parts or path.is_absolute() or "\\" in value
            or ".." in path.parts or {".git", HOME_NAME, ".worktrees"}.intersection(part.casefold() for part in path.parts)):
        raise ValueError(f"Expected a portable workspace-relative path: {value!r}")
    return path


def validate_repository(repo):
    if not isinstance(repo, dict):
        raise ValueError("Repository entries must be objects")
    github_repo(string(repo, "url"))
    if "source_url" in repo:
        github_repo(string(repo, "source_url"))
    for key in ("base_branch", "final_branch"):
        if key in repo:
            branch = string(repo, key)
            if branch.startswith("-") or subprocess.run(
                ["git", "check-ref-format", f"refs/heads/{branch}"], capture_output=True,
            ).returncode:
                raise ValueError(f"Invalid {key}: {branch!r}")
    if "approvers" in repo and (
        not isinstance(repo["approvers"], list)
        or any(not isinstance(login, str) or not GITHUB_LOGIN.fullmatch(login) for login in repo["approvers"])
    ):
        raise ValueError("approvers must be an array of GitHub logins")
    if "required_checks" in repo:
        checks = repo["required_checks"]
        if not isinstance(checks, list):
            raise ValueError("required_checks must be an array of check names")
        checked = [string({"check": name}, "check") for name in checks]
        if len(checked) != len(set(checked)):
            raise ValueError("required_checks must contain distinct check names")


def load_manifest(workspace):
    return approved_manifest(workspace)[0]


def approved_ref(workspace, requested=None):
    workspace = Path(workspace).resolve()
    pin = deployment_home(workspace) / PROJECT_REF_FILE
    if pin.is_symlink():
        raise ValueError(f"Trusted project ref must be a regular file: {pin}")
    if pin.is_file():
        ref = pin.read_text(encoding="utf-8").strip()
        if requested is not None and ref != requested:
            raise ValueError(f"This deployment already uses {ref} as its trusted project ref")
    elif requested is not None:
        ref = requested
    else:
        origin_head = run_git(workspace, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
        ref = origin_head.stdout.strip() if origin_head.returncode == 0 else "refs/remotes/origin/main"
    if (not ref.startswith("refs/remotes/origin/") or ref == "refs/remotes/origin/HEAD"
            or run_git(workspace, "check-ref-format", ref).returncode):
        raise ValueError("Use a trusted project ref of the form refs/remotes/origin/<branch>")
    return ref


def approved_file(workspace, revision, relative):
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision):
        raise ValueError("Use the full approved Git commit ID to read project files")
    relative_path(relative)
    tree = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(workspace), "--literal-pathspecs",
         "ls-tree", "-z", revision, "--", relative],
        capture_output=True,
    )
    if tree.returncode or not tree.stdout.startswith((b"100644 blob ", b"100755 blob ")):
        raise ValueError(f"{relative} must be a regular file tracked at {revision}")
    result = run_git(workspace, "show", f"{revision}:{relative}")
    if result.returncode:
        raise ValueError(f"Could not read {relative} at {revision}")
    return result.stdout


def approved_manifest(workspace, *, ref=None):
    ref = approved_ref(workspace, ref)
    commit = run_git(workspace, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if commit.returncode:
        raise ValueError(f"Fetch the workspace origin to make {ref} available")
    revision = commit.stdout.strip()
    try:
        manifest = parse_manifest(approved_file(workspace, revision, MANIFEST_FILE))
    except ValueError as error:
        raise ValueError(f"{MANIFEST_FILE} at {ref}: {error}") from error
    home = deployment_home(workspace)
    source = home / PROJECT_SOURCE_FILE
    if source.is_symlink():
        raise ValueError(f"Trusted project source must be a regular file: {source}")
    expected_source = None
    if source.is_file():
        expected_source = source.read_text(encoding="utf-8").strip()
        repo = manifest["workspace"]
        origin = run_git(workspace, "config", "--local", "--get", "remote.origin.url")
        if (origin.returncode or github_repo(origin.stdout.rstrip("\n")) != expected_source
                or github_repo(repo.get("source_url", repo["url"])) != expected_source):
            raise ValueError(f"Trusted project origin must remain {expected_source}")
    if (home / PROJECT_REF_FILE).is_file() and (adoption := project_adoption(home)) is not None:
        settings = adoption["previous_settings"]
        registered, _ = registry(workspace, settings["slug"], project_id=adoption["project_id"])
        if (expected_source != adoption["source"] or ref != adoption["ref"]
                or manifest["slug"] != adoption["manifest_slug"] or manifest["board"] != settings["board"]
                or not registered or registered["id"] != adoption["project_id"] or registered["archived"]
                or registered["primary_path"] != str(workspace) or registered["board_slug"] != settings["board"]):
            raise ValueError("Trusted project settings no longer match the adopted Hermes registration")
        manifest = {**manifest, "slug": settings["slug"]}
    return manifest, revision


def parse_manifest(contents):
    manifest = json.loads(contents)
    if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest["version"] != 1:
        raise ValueError("Expected project manifest version 1")
    for key in ("slug", "board"):
        if not SLUG.fullmatch(string(manifest, key)):
            raise ValueError(f"Invalid {key}. Use up to 64 lowercase letters, digits, hyphens or underscores")
    if string(manifest, "name").startswith("-"):
        raise ValueError("name must not start with a hyphen")
    for key in ("description", "quota_limit_id"):
        if key in manifest:
            string(manifest, key)
    if manifest.get("quota_policy", "exhaustion") not in ("exhaustion", "paced"):
        raise ValueError("quota_policy must be exhaustion or paced")
    if "operator" in manifest and not GITHUB_LOGIN.fullmatch(string(manifest, "operator")):
        raise ValueError("operator must be a GitHub login")
    validate_repository(manifest.get("workspace"))
    if "path" in manifest["workspace"]:
        raise ValueError("The primary workspace is always the workspace repository root")
    repos = manifest.get("repositories", [])
    if not isinstance(repos, list):
        raise ValueError("repositories must be an array")
    paths = []
    remotes = {github_repo(manifest["workspace"]["url"])}
    for repo in repos:
        validate_repository(repo)
        relative = relative_path(string(repo, "path"))
        remote = github_repo(repo["url"])
        if any(relative == previous or relative in previous.parents or previous in relative.parents for previous in paths):
            raise ValueError(f"Component repositories must be separate checkouts: {relative}")
        if remote in remotes:
            raise ValueError(f"Duplicate project repository: {remote}")
        paths.append(relative)
        remotes.add(remote)
    docs = manifest.get("authoritative_docs", [])
    if not isinstance(docs, list):
        raise ValueError("authoritative_docs must be an array of workspace paths")
    for doc in docs:
        relative = relative_path(string({"doc": doc}, "doc"))
        if any(relative == repo or repo in relative.parents for repo in paths):
            raise ValueError(f"Authoritative documents must be in the workspace repository: {doc}")
    return manifest


def require_dedicated_install_parent(home):
    parent = Path(home).parent
    if parent.samefile(Path.home()):
        raise ValueError(f"Setup cannot initialize {home} directly in your home directory. "
                         "Choose a dedicated deployment directory, such as ~/hermes-projects.")


def check_home_directory(home):
    if home.is_symlink() or home.exists() and not home.is_dir():
        raise ValueError(f"{home} must be a regular Hermes runtime directory")


def bound_workspace(home):
    marker = home / WORKSPACE_ROOT_FILE
    if marker.is_symlink() or marker.parent.resolve() != marker.parent:
        raise ValueError(f"The workspace binding must be a regular file inside {home}")
    try:
        value = marker.read_text(encoding="utf-8").removesuffix("\n")
    except FileNotFoundError:
        return None
    workspace = Path(value)
    if (not workspace.is_absolute() or "\n" in value or workspace.resolve() != workspace
            or workspace.parent != home.parent or workspace == home):
        raise ValueError(f"Invalid workspace binding in {marker}")
    return workspace


def deployment_home(workspace, *, external=False):
    workspace = Path(workspace).resolve()
    local = workspace / HOME_NAME
    shared = workspace.parent / HOME_NAME
    if shared == workspace:
        raise ValueError("The runtime directory cannot also be the workspace checkout")
    if shared.is_dir() and not shared.is_symlink():
        binding = bound_workspace(shared)
        if binding == workspace:
            return shared
    else:
        binding = None
    check_home_directory(local)
    if local.is_dir():
        return local
    if not external:
        return local
    check_home_directory(shared)
    if binding:
        raise ValueError(f"Hermes runtime {shared} is already bound to {binding}")
    if shared.is_dir() and any(entry.name != "deployment.lock" for entry in shared.iterdir()):
        raise ValueError(f"Hermes runtime {shared} already contains an unbound deployment")
    return shared


def bind_workspace(workspace, home):
    """Claim an external runtime while the caller holds its deployment lock."""
    workspace, home = Path(workspace).resolve(), Path(home)
    if home == workspace / HOME_NAME:
        return
    if home != workspace.parent / HOME_NAME or deployment_home(workspace, external=True) != home:
        raise ValueError(f"Hermes runtime {home} is unavailable for {workspace}")
    if bound_workspace(home) == workspace:
        return
    value = str(workspace)
    if "\n" in value:
        raise ValueError("The workspace path cannot contain a newline")
    marker = home / WORKSPACE_ROOT_FILE
    marker.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=marker.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(value + "\n")
            output.close()
            staged.replace(marker)
        finally:
            staged.unlink(missing_ok=True)


def workspace_from_home(home):
    home = Path(home).resolve()
    workspace = bound_workspace(home)
    if workspace is None:
        return home.parent
    if not workspace.is_dir():
        raise ValueError(f"The workspace bound to {home} is missing: {workspace}")
    return workspace


def default_workspace(template):
    template = Path(template).resolve()
    if (template / HOME_NAME).exists() or (template / HOME_NAME).is_symlink():
        return template
    home = template.parent / HOME_NAME
    if home.is_dir() and not home.is_symlink() and bound_workspace(home) is not None:
        return workspace_from_home(home)
    return template


def environment(workspace, *, home=None):
    workspace = Path(workspace).resolve()
    home = deployment_home(workspace) if home is None else Path(home)
    env = os.environ.copy()
    for key in KANBAN_PINS:
        env.pop(key, None)
    if os.environ.get("HERMES_KANBAN_HOME"):
        previous_bin = Path(os.environ["HERMES_KANBAN_HOME"]) / "bin"
        path = [entry for entry in env.get("PATH", os.defpath).split(os.pathsep) if Path(entry) != previous_bin]
    else:
        path = env.get("PATH", os.defpath).split(os.pathsep)
    if (home / "bin").is_dir():
        path.insert(0, str(home / "bin"))
    env.update(HERMES_HOME=str(home), HERMES_KANBAN_HOME=str(home), CODEX_HOME=str(home / "codex"),
               HERMES_KANBAN_WORKSPACE=str(workspace), HERMES_DASHBOARD_AUTOSTART="0", PATH=os.pathsep.join(path))
    return env


def run_git(directory, *args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(directory), *args], capture_output=True, text=True,
    )


def validate_git_workspace(workspace):
    workspace = Path(workspace).resolve()
    root = run_git(workspace, "rev-parse", "--show-toplevel")
    if root.returncode or Path(root.stdout.rstrip("\n")).resolve() != workspace:
        raise ValueError(f"{workspace} must be a Git checkout root")


def validate_checkout(path, url):
    validate_git_workspace(path)
    origin = run_git(path, "config", "--local", "--get", "remote.origin.url")
    if origin.returncode or github_repo(origin.stdout.rstrip("\n")) != github_repo(url):
        raise ValueError(f"{path} must have origin {github_repo(url)}")
    if run_git(path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").returncode:
        raise ValueError(f"{path} needs at least one commit")


def require_ignored(workspace, path):
    tracked = run_git(workspace, "--literal-pathspecs", "ls-files", "--", f"{path}/")
    if tracked.returncode or tracked.stdout:
        raise ValueError(f"{path} contains tracked paths in the workspace repository")
    if run_git(workspace, "check-ignore", "--quiet", "--", f"{path}/").returncode:
        raise ValueError(f"Add /{path}/ to {workspace / '.gitignore'} before deploying")


def validate_workspace(workspace, manifest, *, home=None):
    repo = manifest["workspace"]
    validate_checkout(workspace, repo.get("source_url", repo["url"]))
    if (home if home is not None else deployment_home(workspace)).parent == workspace:
        require_ignored(workspace, HOME_NAME)
    require_ignored(workspace, ".worktrees")
    for repo in manifest.get("repositories", []):
        path = workspace / repo["path"]
        if path.resolve() != path:
            raise ValueError(f"Component checkout must not traverse symlinks: {path}")
        require_ignored(workspace, repo["path"])


def prepare_repositories(workspace, manifest, *, clone=False):
    for repo in manifest.get("repositories", []):
        path = workspace / repo["path"]
        if clone and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            url = repo.get("source_url", repo["url"])
            if "://" not in url and not url.startswith("git@"):
                url = f"https://github.com/{url}"
            with tempfile.TemporaryDirectory(prefix=".hermes-clone-", dir=path.parent) as temp:
                staged = Path(temp) / "repository"
                subprocess.run(["git", "clone", "--", url, str(staged)], check=True)
                validate_checkout(staged, url)
                if path.exists() or path.is_symlink():
                    raise ValueError(f"Checkout appeared while cloning: {path}")
                staged.rename(path)
        validate_checkout(path, repo.get("source_url", repo["url"]))


@contextmanager
def installation_lock(workspace, *, external=False):
    home = deployment_home(workspace, external=external)
    home.mkdir(mode=0o700, exist_ok=True)
    with (home / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield home


def hermes(workspace, *args, profile="default", capture=False):
    result = subprocess.run(
        ["hermes", "-p", profile, *map(str, args)], cwd=workspace, env=environment(workspace),
        stdin=subprocess.DEVNULL, capture_output=capture, text=True,
    )
    if result.returncode:
        detail = f"\n{result.stderr.strip()}" if capture and result.stderr.strip() else ""
        raise RuntimeError(f"Hermes {args[0]} {args[1]} exited with status {result.returncode}{detail}")
    return result.stdout


def registry(workspace, slug=None, *, project_id=None):
    if slug is None and project_id is None:
        raise ValueError("Provide a Hermes project slug or ID")
    home = deployment_home(workspace)
    matches = []
    for profile in dict.fromkeys(("default", *installed_profile_names(home))):
        path = profile_directory(home, profile) / "projects.db"
        if not path.is_file():
            continue
        if path.is_symlink():
            raise ValueError(f"Project registry must be a regular file inside {home}: {path}")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            project = db.execute(
                "SELECT id, board_slug, primary_path, archived FROM projects "
                "WHERE (? IS NULL OR slug = ?) AND (? IS NULL OR id = ?) "
                "AND (? IS NOT NULL OR primary_path = ?)",
                (slug, slug, project_id, project_id, project_id, str(workspace)),
            ).fetchone()
            if project is not None:
                folders = db.execute("SELECT path FROM project_folders WHERE project_id = ?", (project["id"],))
                matches.append(({**project, "profile": profile}, {row["path"] for row in folders}))
    if len(matches) > 1:
        raise ValueError(f"Hermes project {project_id or slug!r} matches more than one profile registry")
    return matches[0] if matches else (None, set())


def project_profile(workspace, board):
    info = read_board(workspace, board)
    if info and (identity := info.get("project_id")):
        project, _ = registry(workspace, project_id=identity)
        if project is not None and not project["archived"] and project["board_slug"] == board:
            return project["profile"]
        raise ValueError(f"Could not find active Hermes project {identity} bound to board {board!r}")
    return "default"


def read_board(workspace, board):
    boards = json.loads(hermes(workspace, "kanban", "boards", "list", "--all", "--json", capture=True))
    return next((entry for entry in boards if entry["slug"] == board), None)


def bind_board_metadata(workspace, board, project_id):
    # The Hermes project CLI currently sets the project→board link and the workdir,
    # but leaves the board→project link absent. Merge the remaining field atomically.
    path = deployment_home(workspace) / "kanban" / "boards" / board / "board.json"
    if path.resolve() != path:
        raise ValueError(f"Board metadata must be inside the deployment: {path}")
    metadata = json.loads(path.read_text(encoding="utf-8-sig"))
    if metadata.get("project_id") == project_id:
        return
    if metadata.get("project_id"):
        raise ValueError(f"Board {board!r} belongs to another Hermes project")
    metadata["project_id"] = project_id
    write_runtime_json(path, metadata)


def write_runtime_text(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(value)
            output.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def write_runtime_json(path, value):
    write_runtime_text(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def register_folders(workspace, manifest, folders, *, profile):
    paths = [workspace, *(workspace / repo["path"] for repo in manifest.get("repositories", []))]
    for path in paths:
        if str(path) not in folders:
            hermes(workspace, "project", "add-folder", manifest["slug"], path, profile=profile)


def register(workspace, manifest):
    slug, board = manifest["slug"], manifest["board"]
    info = read_board(workspace, board)
    project, folders = registry(workspace, slug, project_id=info.get("project_id") if info else None)
    if project and (project["archived"] or project["board_slug"] not in (None, board)):
        raise ValueError(f"Hermes project {slug!r} is archived or linked to a different board")
    if info and (info["archived"] or info.get("project_id") not in (None, project and project["id"])):
        raise ValueError(f"Board {board!r} is archived or belongs to another project")

    profile = project["profile"] if project else "default"

    def project_command(*args):
        return hermes(workspace, "project", *args, profile=profile)

    if project is None:
        description = [f"--description={manifest['description']}"] if "description" in manifest else []
        project_command("create", manifest["name"], workspace, "--slug", slug, *description)
        project, folders = registry(workspace, slug)
        if project is None:
            raise RuntimeError(f"Hermes did not register the expected project {slug!r}")
    register_folders(workspace, manifest, folders, profile=profile)
    if project["primary_path"] != str(workspace):
        project_command("set-primary", slug, workspace)
    if info is None:
        hermes(workspace, "kanban", "boards", "create", board, f"--name={manifest['name']}")
    if project["board_slug"] != board:
        project_command("bind-board", slug, board)
    if not info or info.get("default_workdir") != str(workspace):
        hermes(workspace, "kanban", "boards", "set-default-workdir", board, workspace)
    bind_board_metadata(workspace, board, project["id"])
    return verify_registration(workspace, manifest)


def verify_registration(workspace, manifest):
    slug, board = manifest["slug"], manifest["board"]
    info = read_board(workspace, board)
    project, folders = registry(workspace, slug, project_id=info.get("project_id") if info else None)
    expected = {str(workspace), *(str(workspace / repo["path"]) for repo in manifest.get("repositories", []))}
    if not project or project["archived"] or project["board_slug"] != board or project["primary_path"] != str(workspace):
        raise ValueError(f"Hermes project {slug!r} must be active with primary root {workspace} and board {board!r}")
    if not expected.issubset(folders):
        raise ValueError(f"Hermes project {slug!r} is missing folders: {', '.join(sorted(expected - folders))}")
    if not info or info["archived"] or info.get("project_id") != project["id"] or info.get("default_workdir") != str(workspace):
        raise ValueError(f"Board {board!r} must be bound to Hermes project {project['id']} at {workspace}")
    return project["id"]


def project_adoption(home):
    path = home / PROJECT_ADOPTION_FILE
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError(f"Project adoption must be stored inside {home}")
    if not path.exists():
        return None
    adoption = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(adoption, dict) or not isinstance(settings := adoption.get("previous_settings"), dict):
        raise ValueError(f"Invalid project adoption settings in {path}")
    for key in ("manifest_slug", "ref", "source", "project_id"):
        string(adoption, key)
    if settings.get("board") != "default" or not SLUG.fullmatch(string(settings, "slug")):
        raise ValueError(f"Invalid previous project registration in {path}")
    return adoption


def plain_workspace(workspace, *, home=None):
    home = deployment_home(workspace) if home is None else Path(home)
    path = home / PLAIN_REPOSITORY_FILE
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file() or path.parent.resolve() != path.parent:
        raise ValueError(f"Plain repository settings must be a regular file inside {home}")
    settings = json.loads(path.read_text(encoding="utf-8"))
    if (home / PROJECT_REF_FILE).exists() or (home / PROJECT_REF_FILE).is_symlink():
        adoption = project_adoption(home)
        if adoption is None or settings != adoption["previous_settings"]:
            raise ValueError(f"Hermes runtime {home} has both plain repository and project-ref settings")
    if not isinstance(settings, dict) or settings.get("board") != "default":
        raise ValueError(f"Invalid plain repository settings in {path}")
    if not SLUG.fullmatch(string(settings, "slug")) or string(settings, "name").startswith("-"):
        raise ValueError(f"Invalid project name or slug in {path}")
    return settings


def register_workspace(workspace):
    workspace = Path(workspace).resolve()
    validate_git_workspace(workspace)
    home = deployment_home(workspace)
    settings = plain_workspace(workspace)
    if settings is None:
        pin = home / PROJECT_REF_FILE
        if pin.exists() or pin.is_symlink():
            raise ValueError(f"Hermes runtime {home} already uses a trusted project manifest")
        project_name = workspace.name
        if project_name == WORKSPACE_NAME:
            origin = run_git(workspace, "config", "--local", "--get", "remote.origin.url")
            github = GITHUB_REPO.fullmatch(origin.stdout.strip())
            if github:
                project_name = github[1].split("/")[-1].removesuffix(".git")
            else:
                source = run_git(workspace, "config", "--local", "--get", "hermes.workspaceSourceName")
                project_name = source.stdout.strip() or workspace.parent.name
        name = " ".join(project_name.split()) or "Repository"
        if name.startswith("-"):
            name = f"Repository {name}"
        slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:64] or "repository"
        settings = {"slug": slug, "name": name, "board": "default"}
        marker = home / PLAIN_REPOSITORY_FILE
        if marker.parent.resolve() != marker.parent:
            raise ValueError(f"Plain repository settings must be stored inside {home}")
        write_runtime_json(marker, settings)
    return register(workspace, settings)


def verify_workspace_registration(workspace):
    workspace = Path(workspace).resolve()
    validate_git_workspace(workspace)
    settings = plain_workspace(workspace)
    if settings is None:
        raise ValueError(f"No installed plain repository settings for {workspace}. Run ./install.sh init.")
    return verify_registration(workspace, settings)


@contextmanager
def quiescent_project(workspace, board):
    home = deployment_home(workspace)
    root = home / "kanban-workflow"
    schedule_locks = root / "schedule-locks"
    schedule_locks.mkdir(mode=0o700, exist_ok=True)
    paths = [root / f"{name}.lock" for name in ("proxy-cron", "dispatch", "release")]
    paths.extend(schedule_locks / f"{profile}.lock" for profile in installed_profile_names(home))
    with ExitStack() as stack:
        for path in paths:
            lease = stack.enter_context(path.open("a"))
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError(f"Wait for the {path.stem} operation to finish before migration") from error
        setting = hermes(workspace, "config", "get", "kanban.dispatch_in_gateway", "--json", capture=True)
        if setting.strip() != "false":
            raise ValueError("Disable gateway Kanban dispatch and restart any running gateway before migration")
        # The native task listing can recompute lanes. Check the same board database read-only.
        path = home / "kanban.db" if board == "default" else home / "kanban" / "boards" / board / "kanban.db"
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                running = db.execute("SELECT 1 FROM tasks WHERE status = 'running' OR claim_lock IS NOT NULL LIMIT 1")
                if running.fetchone():
                    raise ValueError("Wait for Running cards and work claims to settle before migration")
        yield


def migrate_workspace(workspace, requested_ref, *, clone=False):
    """Adopt a fetched trusted policy inside an existing deployment lock."""
    workspace = Path(workspace).resolve()
    home = deployment_home(workspace)
    settings = plain_workspace(workspace)
    adoption = project_adoption(home)
    if settings is None and adoption is None:
        raise ValueError("Migration requires an existing plain repository registration")
    ref = approved_ref(workspace, requested_ref)
    manifest, revision = approved_manifest(workspace, ref=ref)
    for doc in manifest.get("authoritative_docs", []):
        approved_file(workspace, revision, doc)
    validate_workspace(workspace, manifest, home=home)
    source_pin = home / PROJECT_SOURCE_FILE
    ref_pin = home / PROJECT_REF_FILE
    if settings is None:
        if not ref_pin.is_file():
            raise ValueError("The adopted registration is missing its trusted project ref")
        prepare_repositories(workspace, manifest)
        return verify_registration(workspace, manifest)
    if manifest["board"] != settings["board"]:
        raise ValueError(f"The trusted manifest must use the existing board {settings['board']!r}")
    with quiescent_project(workspace, settings["board"]):
        project_id = verify_registration(workspace, settings)
        repo = manifest["workspace"]
        source = github_repo(repo.get("source_url", repo["url"]))
        manifest_slug = adoption["manifest_slug"] if ref_pin.is_file() and adoption else manifest["slug"]
        expected = {"ref": ref, "source": source, "project_id": project_id,
                    "manifest_slug": manifest_slug, "previous_settings": settings}
        if adoption is not None and adoption != expected:
            raise ValueError("An interrupted migration uses a different trusted policy or Hermes registration")
        prepare_repositories(workspace, manifest, clone=clone)
        effective = {**manifest, "slug": settings["slug"]}
        registered, folders = registry(workspace, settings["slug"], project_id=project_id)
        if not registered or registered["id"] != project_id:
            raise RuntimeError("Registration changed during migration")
        register_folders(workspace, effective, folders, profile=registered["profile"])
        if verify_registration(workspace, effective) != project_id:
            raise RuntimeError("Registration changed during migration")
        if approved_manifest(workspace, ref=ref)[1] != revision:
            raise ValueError("The trusted project ref changed during migration. Retry with the updated revision.")
        write_runtime_json(home / PROJECT_ADOPTION_FILE, expected)
        write_runtime_text(source_pin, source + "\n")
        write_runtime_text(ref_pin, ref + "\n")
        # The plain marker remains active until both trusted pins are in place.
        # Leaving it in place after an interruption makes the migration resumable.
        (home / PLAIN_REPOSITORY_FILE).unlink()
        return project_id


def configured_board(workspace, *, home=None):
    home = deployment_home(workspace) if home is None else Path(home)
    settings = plain_workspace(workspace, home=home)
    if settings is not None:
        return settings["board"]
    pin = home / PROJECT_REF_FILE
    if pin.exists() or pin.is_symlink():
        return load_manifest(workspace)["board"]
    return ""


def main():
    actions = {"--board": configured_board,
               "--home": deployment_home, "--default-workspace": default_workspace,
               "--workspace": workspace_from_home}
    if len(sys.argv) != 3 or sys.argv[1] not in actions:
        print(f"Usage: {sys.argv[0]} (--board | --home | --workspace | --default-workspace) PATH", file=sys.stderr)
        return 2
    try:
        print(actions[sys.argv[1]](Path(sys.argv[2])))
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
