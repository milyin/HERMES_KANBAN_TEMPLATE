"""Configure this checkout as an isolated Hermes Kanban workspace."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import sqlite3
from urllib.parse import urlsplit

from hermes_dashboard import (
    DEFAULT_PORT, DashboardPortInUse, dashboard_access, dashboard_home, dashboard_running,
    parse_port, read_dashboard_settings, ssh_defaults,
)


from project import (
    HOME_NAME, MANIFEST_FILE, PROJECT_REF_FILE, PROJECT_SOURCE_FILE, approved_file, approved_manifest, approved_ref,
    bind_workspace, bound_workspace, default_workspace, deployment_home, environment, github_repo, hermes,
    installation_lock,
    prepare_repositories, register, require_dedicated_install_parent, run_git, validate_workspace, verify_registration,
)
from workspace_setup import ORIGIN_REFS, clone_workspace, create_workspace, github_clone_url, github_repository_name


TEMPLATE = Path(__file__).resolve().parents[1]
ROLES = {
    "developer": "gpt-6.1-terra",
    "reviewer": "gpt-6.2-sol",
    "coordinator": "gpt-6.2-sol",
    "architect": "gpt-6.2-sol",
}
MIN_CODEX = (0, 172, 0)
HERMES_PROVIDER = "openai-codex"


def check_prerequisites(workspace):
    env = environment(workspace)
    missing = [name for name in ("bash", "flock", "git", "hermes", "codex", "python3")
               if not shutil.which(name, path=env.get("PATH"))]
    if sys.version_info < (3, 9):
        missing.append("Python 3.9 or later")
    if any(importlib.util.find_spec(module) is None for module in ("venv", "ensurepip")):
        missing.append("Python venv with pip support (python3-venv on Debian/Ubuntu)")
    if missing:
        raise RuntimeError("Missing prerequisites: " + ", ".join(missing))

    probe(env, "hermes", "-p", "default", "pm", "install", "--help")
    version = re.search(r"\bcodex-cli (\d+)\.(\d+)\.(\d+)", probe(env, "codex", "--version"))
    if not version or tuple(map(int, version.groups())) < MIN_CODEX:
        raise RuntimeError("Codex CLI 0.172.0 or later is required.")
    return env


def probe(env, *command):
    result = subprocess.run(command, env=env, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError(f"{shlex.join(command)} failed:\n{result.stdout.strip()}")
    return result.stdout


def check_hermes_features(env, project):
    if "--isolated" not in probe(env, "hermes", "-p", "default", "dashboard", "--help"):
        raise RuntimeError("Upgrade Hermes to a version with hermes dashboard --isolated support.")
    probe(env, "hermes", "-p", "default", "kanban", "boards", "set-default-workdir", "--help")
    if project:
        probe(env, "hermes", "-p", "default", "project", "bind-board", "--help")
        if "--project" not in probe(env, "hermes", "-p", "default", "kanban", "create", "--help"):
            raise RuntimeError("Upgrade Hermes to a version with project-linked Kanban cards.")


def profile_model(home, profile, env):
    if not (home / "profiles" / profile / "config.yaml").is_file():
        return None
    result = subprocess.run(
        ["hermes", "-p", profile, "config", "get", "model", "--json"],
        env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True,
    )
    if result.returncode:
        return None
    try:
        model = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    if isinstance(model, dict) and model.get("provider") == HERMES_PROVIDER:
        return model.get("default")
    return None


def ask(label, default, validate=str):
    prompt = f"{label} [{default}]" if default else label
    while True:
        value = input(f"{prompt}: ").strip() or str(default)
        try:
            return validate(value)
        except (ValueError, DashboardPortInUse) as error:
            print(error, file=sys.stderr)


def access_mode(value):
    value = value.lower()
    if value not in ("local", "ssh"):
        raise ValueError("Enter local or ssh.")
    return value


def ssh_host(value):
    if not re.fullmatch(r"[\w:.%\-]+", value, re.ASCII):
        raise ValueError("Enter a hostname, SSH alias, or IP address.")
    return value


def ssh_user(value):
    if not re.fullmatch(r"[\w.][\w.\-]*", value, re.ASCII):
        raise ValueError("Enter the username used to sign in to the Hermes host.")
    return value


def codex_model_id(value):
    if len(value.split()) != 1 or value.startswith("-"):
        raise ValueError("Enter a single Codex model ID.")
    return value


def worktree_repository(value):
    if not value:
        return None
    if re.fullmatch(r"[\w.-]+/[\w.-]+", value, re.ASCII):
        value = f"https://github.com/{value}"
    parseable = "ssh://" + value.replace(":", "/", 1) if value.startswith("git@") and ":" in value else value
    remote = urlsplit(parseable)
    host = remote.hostname or ""
    parts = remote.path.strip("/").split("/")
    parts[-1] = parts[-1].removesuffix(".git")
    allowed_user = (None, "git") if remote.scheme == "ssh" else (None,)
    if (
        remote.scheme not in ("https", "ssh") or remote.username not in allowed_user
        or remote.password is not None or remote.query or remote.fragment
        or any(char.isspace() for char in value)
        or any(part in (".", "..") or not re.fullmatch(r"[\w.-]+", part, re.ASCII) for part in (host, *parts))
    ):
        raise ValueError("Enter a GitHub owner/repo or an HTTPS or SSH Git clone URL.")
    location = f"{host}-{remote.port}" if remote.port is not None else host
    return value, Path(location, *parts)


def clone_worktree_repository(home, repository):
    url, relative_path = repository
    checkout = home / "repos" / relative_path
    if checkout.exists():
        origin = subprocess.run(
            ["git", "-C", str(checkout), "config", "--local", "--get", "remote.origin.url"],
            capture_output=True, text=True,
        )
        if not (checkout / ".git").is_dir() or origin.returncode or origin.stdout.rstrip("\n") != url:
            raise ValueError(f"{checkout} already exists and does not match the requested clone URL.")
        return checkout

    checkout.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=checkout.parent, prefix=".clone-") as staging:
        staged_checkout = Path(staging) / "repository"
        subprocess.run(["git", "clone", "--", url, str(staged_checkout)], check=True)
        head = subprocess.run(
            ["git", "-C", str(staged_checkout), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
            capture_output=True,
        )
        if head.returncode:
            raise ValueError("The repository needs a default branch with at least one commit.")
        staged_checkout.rename(checkout)
    return checkout


def select_dashboard(home, settings):
    try:
        previous_port = parse_port(settings.get("HERMES_DASHBOARD_PORT") or DEFAULT_PORT)
    except ValueError:
        previous_port = DEFAULT_PORT

    def available_port(value):
        port = parse_port(value)
        dashboard_running(home, port)
        return port

    inferred_mode = "ssh" if settings.get("HERMES_DASHBOARD_SSH_HOST") or os.environ.get("SSH_CONNECTION") else "local"
    mode = ask("Dashboard access (local/ssh)", settings.get("HERMES_DASHBOARD_ACCESS") or inferred_mode,
               access_mode)
    port = ask("Dashboard port on the Hermes host", previous_port, available_port)
    settings["HERMES_DASHBOARD_ACCESS"] = mode
    settings["HERMES_DASHBOARD_PORT"] = str(port)
    if mode == "ssh":
        host, ssh_port, user = ssh_defaults()
        settings["HERMES_DASHBOARD_SSH_HOST"] = ask(
            "SSH hostname or IP (as seen by your client)", settings.get("HERMES_DASHBOARD_SSH_HOST") or host,
            ssh_host,
        )
        settings["HERMES_DASHBOARD_SSH_USER"] = ask(
            "SSH username", settings.get("HERMES_DASHBOARD_SSH_USER") or user, ssh_user,
        )
        settings["HERMES_DASHBOARD_SSH_PORT"] = str(ask(
            "SSH server port", settings.get("HERMES_DASHBOARD_SSH_PORT") or ssh_port, parse_port,
        ))
        settings["HERMES_DASHBOARD_FORWARD_PORT"] = str(ask(
            "Forwarded port on your client", settings.get("HERMES_DASHBOARD_FORWARD_PORT") or port, parse_port,
        ))
    return previous_port, port


def save_settings(settings_file, settings):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=settings_file.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            for key, value in settings.items():
                output.write(f"{key}={shlex.quote(value)}\n")
            output.close()
            temp.replace(settings_file)
        finally:
            temp.unlink(missing_ok=True)


def refresh_workflow(workspace, env, models=None, codex_model=None):
    home = deployment_home(workspace)
    venv_python = home / "workflow-venv" / "bin" / "python"
    if not venv_python.is_file():
        raise ValueError(f"Workflow Python is missing at {venv_python}. Run ./install.sh init.")
    command = [str(venv_python), str(TEMPLATE / "workflow" / "kanban.py"), "install"]
    if models is None:
        command.extend(("--refresh", "--provider", HERMES_PROVIDER))
        for role, default in ROLES.items():
            command.extend((f"--{role}-model", default))
    else:
        command.extend(("--provider", HERMES_PROVIDER, "--codex-model", codex_model))
        for role, model in models.items():
            command.extend((f"--{role}-model", model))
    destination = home / "kanban-workflow"
    destination.mkdir(mode=0o700, exist_ok=True)
    subprocess.run(command, cwd=workspace, env=env, check=True)
    with tempfile.NamedTemporaryFile(dir=destination, delete=False) as output:
        staged = Path(output.name)
        try:
            output.write((TEMPLATE / "scripts" / "project.py").read_bytes())
            output.close()
            staged.replace(destination / "project.py")
        finally:
            staged.unlink(missing_ok=True)


def initialize_workflow(workspace, env):
    home = deployment_home(workspace)
    subprocess.run(["hermes", "-p", "default", "pm", "install"], cwd=workspace, env=env, check=True)
    venv = home / "workflow-venv"
    venv_python = venv / "bin" / "python"
    if not venv_python.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "-r", str(TEMPLATE / "workflow" / "requirements.txt")],
        env=env, check=True,
    )


def install_root_launcher(workspace, home):
    parent = home.parent
    if home != workspace.parent / HOME_NAME:
        return None
    launcher = parent / "env.sh"
    template_script = shlex.quote(os.path.relpath(TEMPLATE / "env.sh", parent))
    contents = f'''#!/usr/bin/env bash
# Copyright (c) 2026
# Generated by the Hermes Kanban installer.

if [[ -z ${{BASH_VERSION-}} || ${{BASH_SOURCE[0]}} != "$0" ]]; then
    printf 'Run ./env.sh to open the project shell. Type exit to return.\\n' >&2
    return 1
fi

set -euo pipefail
root=$(CDPATH= cd -- "$(dirname -- "${{BASH_SOURCE[0]}}")" && pwd -P)
exec "$root"/{template_script} --deployment-root "$root" "$@"
'''.encode("utf-8")
    try:
        if not launcher.exists() and not launcher.is_symlink():
            with tempfile.NamedTemporaryFile(dir=parent, prefix=".hermes-env-", delete=True) as staged:
                staged.write(contents)
                staged.flush()
                os.fchmod(staged.fileno(), 0o755)
                try:
                    os.link(staged.name, launcher)
                except FileExistsError:
                    pass
                else:
                    return launcher
        if (not launcher.is_symlink() and launcher.is_file()
                and launcher.read_bytes() == contents and os.access(launcher, os.X_OK)):
            return launcher
        print(f"Using the template shell command because {launcher} is already occupied.", file=sys.stderr)
    except OSError as error:
        print(f"Using the template shell command because the root launcher is unavailable ({error}).", file=sys.stderr)
    return None


def shell_entry_command(workspace, launcher):
    directory = launcher.parent if launcher else TEMPLATE
    command = ["./env.sh"]
    if launcher is None and workspace != TEMPLATE:
        command.append(str(workspace))
    return f"{shlex.join(['cd', str(directory)])} && {shlex.join(command)}"


def show_next_steps(workspace, settings_file, settings, port, project, launcher=None):
    url, tunnel = dashboard_access(port, settings)
    print(f"\nWorkspace prepared. Dashboard settings saved to {settings_file}")
    print("\nOpen the project shell and start the dashboard.")
    print(f"  {shell_entry_command(workspace, launcher)}")
    print("Your prompt will show (hermes). Type exit to return to your previous shell.")
    print("\nCheck the shared Hermes login for the Hermes profiles.")
    print(f"  hermes -p default auth status {HERMES_PROVIDER}")
    print("If Hermes is logged out, sign in once for the profiles.")
    print(f"  hermes -p default auth add {HERMES_PROVIDER} --type oauth")
    print("\nCheck the Codex CLI login used to do the work on cards.")
    print("  codex login status")
    print("\nSign in to Codex if it is logged out.")
    print("  codex login")
    print("\nIf the workspace gateway is stopped, start it and leave it running.")
    print("  hermes gateway run")
    if project:
        print("\nRun the project's coordinator from the project shell.")
        print('  bash "$HERMES_HOME/scripts/hermes-kanban-coordinator.sh"')
        print("For scheduling and the Architect runner, see doc/PROJECT.md in the template checkout.")
    if tunnel:
        print(f"\nRun this on your client machine and leave the tunnel open.\n  {tunnel}")
    print(f"\nOpen {url}")


def existing_profiles(home):
    return {role for role in ROLES if (home / "profiles" / role / "config.yaml").is_file()}


def model_settings(home, env, non_interactive):
    installed = existing_profiles(home)
    model_file = home / "kanban-workflow" / "default-codex-model"
    codex_default = "gpt-6.2-sol"
    saved_codex = model_file.is_file()
    codex = (model_file.read_text().strip() if saved_codex else "") or codex_default
    prompt_codex = not non_interactive and not saved_codex
    if not non_interactive and (ROLES.keys() - installed or prompt_codex):
        print(
            "A Hermes profile is a named configuration for an agent role with its own model, skills, and memory.\n"
            "The developer profile sends implementation jobs to a separate Codex agent that uses its own model."
        )

    models = {}
    for role, default in ROLES.items():
        if role in installed:
            models[role] = profile_model(home, role, env) or default
        else:
            models[role] = default if non_interactive else ask(f"Hermes model for the {role} profile", default)
        if role == "developer" and prompt_codex:
            codex = ask("Codex agent model for jobs from the developer profile", codex_default, codex_model_id)
    return models, codex


def check_managed_runtime(workspace):
    home = deployment_home(workspace)
    if not (home / PROJECT_REF_FILE).is_file() or not (home / PROJECT_SOURCE_FILE).is_file():
        raise ValueError("Trusted project settings are missing. Run ./install.sh init.")
    missing = set(ROLES) - existing_profiles(home)
    if missing:
        raise ValueError(f"Missing Hermes profiles: {', '.join(sorted(missing))}. Run ./install.sh init.")
    for artifact in ("workflow-venv/bin/python", "kanban-workflow/kanban.py"):
        if not (home / artifact).is_file():
            raise ValueError(f"Missing installed workflow file: {home / artifact}. Run ./install.sh init.")


def check_deployment(workspace, manifest):
    check_managed_runtime(workspace)
    prepare_repositories(workspace, manifest)
    return verify_registration(workspace, manifest)


def install(workspace, manifest, mode, non_interactive, legacy, project_ref):
    external = bool(manifest and mode == "init" and workspace != TEMPLATE)
    home = deployment_home(workspace, external=external)
    if mode == "init":
        require_dedicated_install_parent(home)
    if manifest and mode != "update":
        validate_workspace(workspace, manifest, home=home)
    if mode == "check":
        project_id = check_deployment(workspace, manifest)
        print(f"Architect project {project_id} is bound to board {manifest['board']} at {workspace}")
        return
    if not external:
        env = check_prerequisites(workspace)
    if mode == "update":
        if not home.is_dir():
            raise ValueError(f"Deployment is missing at {home}. Run ./install.sh init.")
        with installation_lock(workspace):
            check_hermes_features(env, manifest)
            if manifest:
                check_managed_runtime(workspace)
            elif (not (home / "kanban-workflow/kanban.py").is_file()
                  or not {"developer", "reviewer"}.issubset(existing_profiles(home))):
                raise ValueError(f"No installed standalone workflow at {home}")
            refresh_workflow(workspace, env)
            launcher = install_root_launcher(workspace, home)
        print(f"Updated managed workflow files in {home}")
        print("\nOpen the project shell.")
        print(f"  {shell_entry_command(workspace, launcher)}")
        return
    with installation_lock(workspace, external=external) as home:
        if manifest:
            bind_workspace(workspace, home)
            # Serialize ref selection with init, and refuse a raced change to the trusted ref.
            approved_ref(workspace, project_ref)
        if external:
            env = check_prerequisites(workspace)
        settings_file = home / "dashboard.env"
        settings = read_dashboard_settings(settings_file)
        settings_exist = settings_file.is_file()
        if non_interactive or (settings_exist and not legacy):
            previous_port = port = parse_port(settings.get("HERMES_DASHBOARD_PORT") or DEFAULT_PORT)
            settings.setdefault("HERMES_DASHBOARD_ACCESS", "local")
            settings.setdefault("HERMES_DASHBOARD_PORT", str(port))
            dashboard_running(home, port)
        else:
            previous_port, port = select_dashboard(home, settings)
        initialize_workflow(workspace, env)
        env = environment(workspace)
        check_hermes_features(env, manifest)
        models, codex_model = model_settings(home, env, non_interactive)
        repository = None
        if legacy and not non_interactive:
            repository = ask("Default repository (GitHub owner/repo or Git clone URL)", "", worktree_repository)
        if manifest:
            prepare_repositories(workspace, manifest, clone=True)
        refresh_workflow(workspace, env, models, codex_model)
        if manifest:
            pin = home / PROJECT_REF_FILE
            source = home / PROJECT_SOURCE_FILE
            if not pin.exists():
                hermes(workspace, "config", "set", "kanban.dispatch_in_gateway", "false")
            if not source.exists():
                repo = manifest["workspace"]
                source.write_text(github_repo(repo.get("source_url", repo["url"])) + "\n", encoding="utf-8")
            if not pin.exists():
                pin.write_text(project_ref + "\n", encoding="utf-8")
            project_id = register(workspace, manifest)
            print(f"Architect project {project_id} is bound to board {manifest['board']}")
        elif repository is not None:
            checkout = clone_worktree_repository(home, repository)
            subprocess.run(
                ["hermes", "-p", "default", "kanban", "boards", "set-default-workdir", "default", str(checkout)],
                cwd=workspace, env=env, check=True,
            )
            subprocess.run(
                ["hermes", "-p", "default", "kanban", "boards", "rename", "default", "--", checkout.name],
                cwd=workspace, env=env, check=True,
            )
        dashboard_running(home, port)
        if previous_port != port and dashboard_home(previous_port) == str(home):
            subprocess.run(["hermes", "-p", "default", "dashboard", "--stop"], cwd=workspace, env=env, check=True)
        if not settings_exist or legacy:
            save_settings(settings_file, settings)
        launcher = install_root_launcher(workspace, home)
    show_next_steps(workspace, settings_file, settings, port, bool(manifest), launcher)


def project_refs(workspace):
    origin = run_git(workspace, "config", "--local", "--get", "remote.origin.url")
    if origin.returncode:
        return []
    try:
        github_repo(origin.stdout.rstrip("\n"))
    except ValueError:
        return []
    refs = run_git(workspace, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", ORIGIN_REFS)
    if refs.returncode:
        raise ValueError(f"Could not list origin branches for {workspace}")
    candidates = []
    for line in refs.stdout.splitlines():
        ref, revision, symbolic = line.split(" ", 2)
        if symbolic or ref == ORIGIN_REFS + "HEAD":
            continue
        try:
            approved_file(workspace, revision, MANIFEST_FILE)
        except ValueError:
            continue
        candidates.append(ref)
    return candidates


def select_project_ref(workspace, refs):
    default = approved_ref(workspace)
    pinned = (deployment_home(workspace) / PROJECT_REF_FILE).is_file()
    if pinned:
        if default not in refs:
            raise ValueError(f"Fetch {default} with a committed {MANIFEST_FILE} in {workspace}")
        refs = [default]
    if not refs:
        raise ValueError(f"Fetch a branch from origin with a committed {MANIFEST_FILE} in {workspace}")
    if default not in refs:
        upstream = run_git(workspace, "rev-parse", "--symbolic-full-name", "@{upstream}").stdout.strip()
        head = run_git(workspace, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        default = next((ref for ref in (upstream, ORIGIN_REFS + head) if ref in refs), min(refs))

    origin = run_git(workspace, "config", "--local", "--get", "remote.origin.url")
    print(f"Workspace origin: {github_repo(origin.stdout.rstrip())}")
    if len(refs) > 1:
        print("Fetched origin refs containing a project manifest:")
        for ref in refs:
            print(f"  {ref}")

    def trusted_ref(value):
        ref = value if value.startswith(ORIGIN_REFS) else ORIGIN_REFS + value
        if ref not in refs:
            raise ValueError(f"Select a listed origin ref containing {MANIFEST_FILE}: {', '.join(refs)}")
        return approved_ref(workspace, ref)

    print(
        "The trusted workspace branch is a fetched origin branch of this workspace repository.\n"
        "Its committed manifest and project guidance govern the Hermes agents. Local edits take effect\n"
        "after they are committed, pushed to this branch, and fetched here. The manifest configures\n"
        "component repository branches separately."
    )
    return ask("Trusted workspace branch", default, trusted_ref)


def select_cloned_ref(checkout, destination):
    refs = project_refs(checkout)
    if not refs:
        raise ValueError(
            f"No fetched origin branch for {destination.name} contains a committed {MANIFEST_FILE}. "
            "Commit the manifest, ignore patterns, and project guidance on a governing branch and push it, "
            "then retry the clone. See doc/PROJECT.md."
        )
    return select_project_ref(checkout, refs)


def create_project(parent):
    repo = ask("Name of new GitHub repository (owner/repo)", "", github_repository_name)
    name = ask("Project name", repo.split("/", 1)[1])

    def visibility_choice(value):
        value = value.lower()
        if value not in ("private", "public"):
            raise ValueError("Enter private or public.")
        return value

    visibility = ask("GitHub repository visibility (private/public)", "private", visibility_choice)
    print(
        "The new workspace will trust its fetched origin/main branch. The initial commit supplies\n"
        "the manifest and project guidance that govern the Hermes agents."
    )
    confirmation = ask(f"Create {visibility} GitHub repository {repo} and push the initial main commit (yes/no)", "no")
    if confirmation.lower() != "yes":
        raise EOFError
    return create_workspace(parent, repo, name, visibility)


def select_project():
    parent = TEMPLATE.parent
    install_parent = os.environ.get("HERMES_INSTALL_PARENT")
    if install_parent and Path(install_parent).resolve(strict=True) != parent:
        raise ValueError(f"HERMES_INSTALL_PARENT must match the template's parent directory {parent}")
    if not install_parent:
        print(
            "Hermes Kanban setup\n"
            f"For a new project alongside this template, {parent} is the local Hermes instance root.\n"
            "Its .hermes-local/ directory stores the runtime and state.\n"
            f"  {TEMPLATE.name}/ holds the workflow, profiles, and skills shared across projects.\n"
            "  The workspace directory holds project goals, rules, and component repository checkouts.\n",
            flush=True,
        )
    runtime = parent / HOME_NAME
    binding = bound_workspace(runtime) if runtime.is_dir() and not runtime.is_symlink() else None
    template_project = (binding == TEMPLATE or (TEMPLATE / MANIFEST_FILE).exists()
                        or (TEMPLATE / HOME_NAME / PROJECT_REF_FILE).exists())
    candidates = {TEMPLATE: project_refs(TEMPLATE)} if template_project else {}
    for path in sorted(parent.iterdir()):
        if path == TEMPLATE or path.is_symlink() or not (path / ".git").exists():
            continue
        refs = project_refs(path)
        local_pin = path / HOME_NAME / PROJECT_REF_FILE
        if path == binding or refs or (path / MANIFEST_FILE).exists() or local_pin.is_file():
            candidates[path] = refs

    def yes_or_no(value):
        value = value.lower()
        if value in ("y", "yes"):
            return True
        if value in ("n", "no"):
            return False
        raise ValueError("Enter yes or no.")

    for path in sorted(candidates, key=lambda path: path != binding):
        if ask(f"Use the detected project workspace at {path} (yes/no)", "yes", yes_or_no):
            return path, select_project_ref(path, candidates[path])

    standalone = not template_project and not install_parent

    def declined_checkout(path):
        for candidate in candidates:
            if path.is_relative_to(candidate):
                return candidate
            try:
                if any(ancestor.samefile(candidate) for ancestor in (path, *path.parents)):
                    return candidate
            except FileNotFoundError:
                continue
        return None

    def workspace_choice(value):
        if value.lower() in ("clone", "create"):
            return value.lower()
        if standalone and value.lower() == "standalone":
            return TEMPLATE
        if not value:
            raise ValueError("Enter a workspace checkout path or GitHub repository, clone, or create.")
        try:
            path = Path(value).expanduser().resolve(strict=True)
        except OSError as error:
            try:
                return github_clone_url(value)
            except ValueError:
                raise ValueError(f"Workspace path does not exist: {value}") from error
        declined = declined_checkout(path)
        if declined is not None:
            raise ValueError(f"You declined {declined}. Choose a different checkout or a GitHub repository.")
        if not (path / ".git").exists():
            raise ValueError(f"{path} must be a Git checkout root")
        if install_parent and path.parent != parent:
            raise ValueError(f"Choose a workspace checkout directly under {parent}.")
        if path == TEMPLATE and not template_project:
            raise ValueError("Choose a separate project workspace checkout.")
        return path

    default = "standalone" if standalone and not candidates else "clone"
    choices = "path, GitHub owner/repo or URL, clone, create"
    if standalone:
        choices += ", or standalone"
    workspace = ask(f"Project workspace checkout ({choices})", default, workspace_choice)
    if workspace == "create":
        return create_project(parent)
    if isinstance(workspace, str):
        url = workspace
        if workspace == "clone":
            url = ask("GitHub workspace repository (owner/repo or clone URL)", "", github_clone_url)
        return clone_workspace(parent, url, select_cloned_ref, ask=ask, excluded=set(candidates) | {TEMPLATE})
    if workspace == TEMPLATE and standalone:
        return workspace, None
    return workspace, select_project_ref(workspace, project_refs(workspace))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("init", "update", "check"), nargs="?")
    parser.add_argument("workspace", type=Path, nargs="?", help="checkout with hermes-project.json")
    parser.add_argument("--project-ref", help="trusted refs/remotes/origin/<branch> for a new project")
    parser.add_argument("--non-interactive", action="store_true", help="use defaults for new settings")
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    try:
        wizard_ref = None
        if not argv and sys.stdin.isatty():
            workspace, wizard_ref = select_project()
        elif args.workspace is not None:
            workspace = args.workspace.resolve(strict=True)
        elif args.mode in ("update", "check"):
            workspace = default_workspace(TEMPLATE)
        else:
            workspace = TEMPLATE
        home = deployment_home(workspace)
        legacy = (args.mode in (None, "update")
                  and wizard_ref is None
                  and not (workspace / MANIFEST_FILE).exists()
                  and not (home / PROJECT_REF_FILE).exists())
        if args.project_ref and (legacy or args.mode in ("check", "update")):
            parser.error("--project-ref can only be used with project init")
        manifest = None
        project_ref = None
        if not legacy:
            if args.mode in (None, "init") and workspace != TEMPLATE:
                deployment_home(workspace, external=True)
            project_ref = approved_ref(workspace, wizard_ref or args.project_ref)
            manifest, revision = approved_manifest(workspace, ref=project_ref)
            for doc in manifest.get("authoritative_docs", []):
                approved_file(workspace, revision, doc)
        install(workspace, manifest, args.mode or "init", args.non_interactive, legacy, project_ref)
    except (EOFError, KeyboardInterrupt):
        print("\nInstallation cancelled.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        print(f"Installation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
