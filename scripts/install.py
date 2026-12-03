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

from cron_setup import ensure_default_jobs
from hermes_dashboard import parse_port, read_dashboard_settings, ssh_defaults


from project import (
    HOME_NAME, PLAIN_REPOSITORY_FILE, WORKSPACE_NAME, PROJECT_REF_FILE, PROJECT_SOURCE_FILE, approved_file, approved_manifest,
    approved_ref,
    bind_workspace, bound_workspace, default_workspace, deployment_home, environment, github_repo, hermes,
    installation_lock, migrate_workspace, plain_workspace, prepare_repositories, register, register_workspace,
    require_dedicated_install_parent, run_git, validate_git_workspace, validate_workspace, verify_registration,
    verify_workspace_registration,
)
from template_guard import protect_if_deployed
from workprompts import initialize as initialize_workprompts, prompt_commit, read_prompt, register as register_workprompts
from workprompts import recorded_repository, registered_repository
from workspace_setup import (
    DEPLOYMENT_NAMES, ORIGIN_REFS, TEMPLATE_NAME, WORKPROMPTS_NAME, clone_workspace, clone_workprompts, create_workspace,
    destination_key, github_clone_url, github_repository_name, import_workspace, validate_workprompts_checkout,
    workprompts_destination,
    workprompts_request, workprompts_source,
)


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
        except ValueError as error:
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


def select_dashboard(settings):
    inferred_mode = "ssh" if settings.get("HERMES_DASHBOARD_SSH_HOST") or os.environ.get("SSH_CONNECTION") else "local"
    mode = ask("Dashboard access (local/ssh)", settings.get("HERMES_DASHBOARD_ACCESS") or inferred_mode,
               access_mode)
    settings["HERMES_DASHBOARD_ACCESS"] = mode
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
        forward_port = ask(
            "Forwarded port on your client (optional)", settings.get("HERMES_DASHBOARD_FORWARD_PORT") or "",
            lambda value: str(parse_port(value)) if value else "",
        )
        if forward_port:
            settings["HERMES_DASHBOARD_FORWARD_PORT"] = forward_port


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
    for filename in ("project.py", "project_policy.py"):
        with tempfile.NamedTemporaryFile(dir=destination, delete=False) as output:
            staged = Path(output.name)
            try:
                output.write((TEMPLATE / "scripts" / filename).read_bytes())
                output.close()
                staged.replace(destination / filename)
            finally:
                staged.unlink(missing_ok=True)


def offer_project_policy(home, env, *, interactive=False):
    command = [str(home / "workflow-venv/bin/python"), str(home / "kanban-workflow/project_policy.py"),
               "--home", str(home), "offer"]
    if not interactive:
        command.append("--non-interactive")
    subprocess.run(command, env=env, check=True)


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


def install_root_launcher(workspace, home, *, script="env.sh"):
    parent = home.parent
    if home != workspace.parent / HOME_NAME:
        return None
    action, source_message = {
        "env.sh": ("shell", "Run ./env.sh to open the project shell. Type exit to return."),
        "update.sh": ("update", "Run ./update.sh to update the Hermes Kanban deployment."),
    }[script]
    launcher = parent / script
    template_script = shlex.quote(os.path.relpath(TEMPLATE / script, parent))
    contents = f'''#!/usr/bin/env bash
# Copyright (c) 2026
# Generated by the Hermes Kanban installer.

if [[ -z ${{BASH_VERSION-}} || ${{BASH_SOURCE[0]}} != "$0" ]]; then
    printf '{source_message}\\n' >&2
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
        print(f"Using the template {action} command because {launcher} is already occupied.", file=sys.stderr)
    except OSError as error:
        print(f"Using the template {action} command because the root launcher is unavailable ({error}).", file=sys.stderr)
    return None


def shell_entry_command(workspace, launcher):
    directory = launcher.parent if launcher else TEMPLATE
    command = ["./env.sh"]
    if launcher is None and workspace != TEMPLATE:
        command.append(str(workspace))
    return f"{shlex.join(['cd', str(directory)])} && {shlex.join(command)}"


def show_next_steps(workspace, settings_file, project, launcher=None):
    print(f"\nWorkspace prepared. Dashboard settings saved to {settings_file}")
    print("\nOpen the project shell.")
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
    if project:
        print("\nIf the workspace gateway is stopped, start it to run the scheduled jobs.")
    else:
        print("\nIf the workspace gateway is stopped, start it and leave it running.")
    print("  hermes gateway run")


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


def check_managed_runtime(workspace, *, manifest):
    home = deployment_home(workspace)
    if manifest and (not (home / PROJECT_REF_FILE).is_file() or not (home / PROJECT_SOURCE_FILE).is_file()):
        raise ValueError("Trusted project settings are missing. Run ./install.sh init.")
    missing = set(ROLES) - existing_profiles(home)
    if missing:
        raise ValueError(f"Missing Hermes profiles: {', '.join(sorted(missing))}. Run ./install.sh init.")
    for artifact in ("workflow-venv/bin/python", "kanban-workflow/kanban.py"):
        if not (home / artifact).is_file():
            raise ValueError(f"Missing installed workflow file: {home / artifact}. Run ./install.sh init.")


def workprompts_path(workspace, home):
    current = recorded_repository(home)
    return workprompts_destination(workspace, TEMPLATE, current or workspace.parent / WORKPROMPTS_NAME)


def default_sandbox_policy():
    module_path = Path(__file__).resolve().parents[1] / "workflow" / "worker_sandbox.py"
    spec = importlib.util.spec_from_file_location("worker_sandbox", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DEFAULT_POLICY


def configure_workprompts(workspace, home, requested, *, interactive, seed_sandbox=False):
    current = registered_repository(home)
    destination = workprompts_path(workspace, home)
    source = workprompts_source(destination, requested)
    if current is not None:
        if source is not None:
            validate_workprompts_checkout(destination, source)
        return destination

    def select(value):
        return workprompts_source(destination, workprompts_request(value, github_shorthand=True))

    if requested is None and interactive:
        print(f"Project workflow prompts live at {destination}, with one Markdown file per role.")
        print("Press Enter to initialize or reuse that checkout. To clone prompts, enter a local Git repository path, "
              "file URL, or GitHub repository.")
        source = ask("Project workflow prompts source (optional)", destination, select)
    if source is not None:
        clone_workprompts(
            destination, source,
            lambda checkout, path: select_download_ref(
                checkout, path, interactive=interactive, prompt="Git branch for the project workflow prompts",
            ),
        )
    sandbox = default_sandbox_policy() if seed_sandbox else None
    path = register_workprompts(home, initialize_workprompts(destination, sandbox_policy=sandbox))
    print(f"Project workflow prompts are stored at {path}.")
    return path


def check_deployment(workspace, manifest, requested_workprompts):
    check_managed_runtime(workspace, manifest=manifest)
    prompts = registered_repository(deployment_home(workspace))
    if prompts is None:
        command = shlex.join([str(TEMPLATE / "install.sh"), "update", str(workspace)])
        raise ValueError(f"No project workflow prompts checkout is configured. Run {command}.")
    workprompts_destination(workspace, TEMPLATE, prompts)
    source = workprompts_source(prompts, requested_workprompts)
    if source is not None:
        validate_workprompts_checkout(prompts, source)
    revision = prompt_commit(prompts)
    for role in ROLES:
        read_prompt(prompts, role, revision=revision)
    if manifest:
        prepare_repositories(workspace, manifest)
        return verify_registration(workspace, manifest)
    return verify_workspace_registration(workspace)


def configure_cron_jobs(workspace):
    for role, status in ensure_default_jobs(workspace).items():
        print(f"{status.capitalize()} the {role.capitalize()} cron job.")
    print("View the schedules and next run times in the project shell with `hermes -p default cron list`.")


def install(workspace, manifest, mode, non_interactive, legacy, project_ref, *, workprompts=None):
    external = not legacy and mode == "init" and workspace != TEMPLATE
    home = deployment_home(workspace, external=external)
    if mode == "init":
        require_dedicated_install_parent(home)
    if not legacy:
        destination = workprompts_path(workspace, home)
        workprompts_source(destination, workprompts)
    if not legacy and mode != "update":
        if manifest:
            validate_workspace(workspace, manifest, home=home)
        else:
            validate_git_workspace(workspace)
    if mode == "check":
        if legacy:
            raise ValueError(f"No installed project workspace at {workspace}")
        project_id = check_deployment(workspace, manifest, workprompts)
        board = manifest["board"] if manifest else plain_workspace(workspace)["board"]
        print(f"Architect project {project_id} is bound to board {board} at {workspace}")
        return
    if not external:
        env = check_prerequisites(workspace)
    if mode == "update":
        if not home.is_dir():
            raise ValueError(f"Deployment is missing at {home}. Run ./install.sh init.")
        with installation_lock(workspace):
            check_hermes_features(env, not legacy)
            if not legacy:
                check_managed_runtime(workspace, manifest=manifest)
            elif (not (home / "kanban-workflow/kanban.py").is_file()
                  or not {"developer", "reviewer"}.issubset(existing_profiles(home))):
                raise ValueError(f"No installed standalone workflow at {home}")
            if not legacy:
                interactive = workprompts is not None and not non_interactive and sys.stdin.isatty()
                configure_workprompts(workspace, home, workprompts, interactive=interactive)
            refresh_workflow(workspace, env)
            if not legacy:
                offer_project_policy(home, env)
            launcher = install_root_launcher(workspace, home)
            install_root_launcher(workspace, home, script="update.sh")
            protect_if_deployed(TEMPLATE, workspace, home)
            if not legacy:
                configure_cron_jobs(workspace)
        print(f"Updated managed workflow files in {home}")
        print("\nOpen the project shell.")
        print(f"  {shell_entry_command(workspace, launcher)}")
        if not legacy:
            print("\nIf the workspace gateway is stopped, start it to run the scheduled jobs.")
            print("  hermes gateway run")
        return
    with installation_lock(workspace, external=external) as home:
        if not legacy:
            bind_workspace(workspace, home)
        if manifest:
            # Serialize ref selection with init, and refuse a raced change to the trusted ref.
            approved_ref(workspace, project_ref)
        if external:
            env = check_prerequisites(workspace)
        if not legacy:
            configure_workprompts(workspace, home, workprompts, interactive=not non_interactive, seed_sandbox=True)
        settings_file = home / "dashboard.env"
        settings = read_dashboard_settings(settings_file)
        settings_exist = settings_file.is_file()
        if non_interactive or (settings_exist and not legacy):
            settings.setdefault("HERMES_DASHBOARD_ACCESS", "local")
        else:
            select_dashboard(settings)
        initialize_workflow(workspace, env)
        env = environment(workspace)
        check_hermes_features(env, not legacy)
        models, codex_model = model_settings(home, env, non_interactive)
        repository = None
        if legacy and not non_interactive:
            repository = ask("Default repository (GitHub owner/repo or Git clone URL)", "", worktree_repository)
        if manifest:
            prepare_repositories(workspace, manifest, clone=True)
        refresh_workflow(workspace, env, models, codex_model)
        if not legacy:
            offer_project_policy(home, env, interactive=not non_interactive)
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
        elif not legacy:
            if plain_workspace(workspace) is None:
                hermes(workspace, "config", "set", "kanban.dispatch_in_gateway", "false")
            project_id = register_workspace(workspace)
            print(f"Architect project {project_id} is bound to board {plain_workspace(workspace)['board']}")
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
        if not settings_exist or legacy:
            save_settings(settings_file, settings)
        launcher = install_root_launcher(workspace, home)
        install_root_launcher(workspace, home, script="update.sh")
        protect_if_deployed(TEMPLATE, workspace, home)
        if not legacy:
            configure_cron_jobs(workspace)
    show_next_steps(workspace, settings_file, not legacy, launcher)


def select_download_ref(checkout, destination, *, interactive=True, prompt="Git branch to check out"):
    fetched = run_git(checkout, "for-each-ref", "--format=%(refname)%09%(symref)", ORIGIN_REFS)
    if fetched.returncode:
        raise ValueError(f"Could not list origin branches for {destination}")
    refs = []
    for line in fetched.stdout.splitlines():
        ref, symbolic = line.split("\t", 1)
        if not symbolic and ref != ORIGIN_REFS + "HEAD":
            refs.append(ref)
    if not refs:
        print(f"The repository at {destination} has no branches yet.")
        return None

    origin_head = run_git(checkout, "symbolic-ref", "--quiet", ORIGIN_REFS + "HEAD").stdout.strip()
    upstream = run_git(checkout, "rev-parse", "--symbolic-full-name", "@{upstream}").stdout.strip()
    head = run_git(checkout, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    default = next((ref for ref in (origin_head, upstream, ORIGIN_REFS + head) if ref in refs), min(refs))
    if not interactive:
        return default
    if len(refs) > 1:
        print("Fetched Git branches:")
        for ref in refs:
            print(f"  {ref.removeprefix(ORIGIN_REFS)}")

    def branch_ref(value):
        ref = value if value.startswith(ORIGIN_REFS) else ORIGIN_REFS + value
        if ref not in refs:
            raise ValueError("Enter a fetched origin branch name.")
        return ref

    return ask(prompt, default.removeprefix(ORIGIN_REFS), branch_ref)


def create_project(parent):
    repo = ask("New GitHub repository for the project workspace (owner/repo)", "", github_repository_name)

    def visibility_choice(value):
        value = value.lower()
        if value not in ("private", "public"):
            raise ValueError("Enter private or public.")
        return value

    visibility = ask("GitHub repository visibility (private/public)", "private", visibility_choice)
    print("The initial empty commit gives Git a starting point for card worktrees.")
    confirmation = ask(f"Create {visibility} GitHub repository {repo} and push the initial main commit (yes/no)", "no")
    if confirmation.lower() != "yes":
        raise EOFError
    return create_workspace(parent, repo, visibility)


def conventional_prompts_checkout(path):
    if not re.fullmatch(r".+_prompts(?:-[0-9]+)?", destination_key(path.name)):
        return False
    tracked = run_git(path, "--literal-pathspecs", "ls-files", "--error-unmatch", "--",
                      *(f"{role}.md" for role in ROLES))
    return tracked.returncode == 0


def select_project(requested_workprompts=None):
    parent = TEMPLATE.parent
    destination = parent / WORKSPACE_NAME
    install_parent = os.environ.get("HERMES_INSTALL_PARENT")
    if install_parent and Path(install_parent).resolve(strict=True) != parent:
        raise ValueError(f"HERMES_INSTALL_PARENT must match the template's parent directory {parent}")
    if not install_parent:
        print(
            "Hermes Kanban Workflow setup\n"
            f"For a new project alongside this template, {parent} is the local Hermes instance root.\n"
            "Its .hermes-local/ directory stores the runtime and state.\n"
            f"  {TEMPLATE.name}/ holds the workflow, profiles, and skills shared across projects.\n"
            f"  {WORKSPACE_NAME}/ supplies code and any AGENTS.md instructions for card worktrees.\n"
            "The project workflow prompts checkout holds Git-tracked instructions for each role.\n",
            flush=True,
        )
    runtime = parent / HOME_NAME
    installed_runtime = runtime.is_dir() and not runtime.is_symlink()
    binding = bound_workspace(runtime) if installed_runtime else None
    reserved_prompts = set()
    if installed_runtime:
        current = recorded_repository(runtime)
        if current is not None:
            reserved_prompts.add(current)
    if isinstance(requested_workprompts, Path):
        reserved_prompts.add(requested_workprompts.resolve())
    template_project = binding == TEMPLATE or (TEMPLATE / HOME_NAME / PROJECT_REF_FILE).is_file()
    candidates = [TEMPLATE] if template_project else []
    for path in sorted(parent.iterdir()):
        if (path == TEMPLATE or destination_key(path.name) in DEPLOYMENT_NAMES or path.is_symlink()
                or not (path / ".git").exists()):
            continue
        try:
            validate_git_workspace(path)
        except ValueError:
            continue
        local = path / HOME_NAME
        if not local.is_symlink() and ((local / PROJECT_REF_FILE).is_file() or (local / PLAIN_REPOSITORY_FILE).is_file()):
            current = recorded_repository(local)
            if current is not None:
                reserved_prompts.add(current)
        candidates.append(path)
    reserved_discovery = reserved_prompts | {parent / "workprompts", parent / WORKPROMPTS_NAME}
    reserved_discovery.update(path for path in candidates if conventional_prompts_checkout(path))
    reserved_names = {destination_key(path.name) for path in reserved_discovery if path.parent == parent}
    candidates = [path for path in candidates if path == binding or destination_key(path.name) not in reserved_names]

    def yes_or_no(value):
        value = value.lower()
        if value in ("y", "yes"):
            return True
        if value in ("n", "no"):
            return False
        raise ValueError("Enter yes or no.")

    for path in sorted(candidates, key=lambda path: (path != binding, path != destination)):
        if ask(f"Use the detected project workspace at {path} (yes/no)", "yes", yes_or_no):
            return path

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
        if destination_key(path.name) in DEPLOYMENT_NAMES:
            raise ValueError(f"{path} is reserved for the Hermes installation. Choose a separate project workspace.")
        if path != binding and any(path.parent == prompts.parent and destination_key(path.name) == destination_key(prompts.name)
                                   for prompts in reserved_prompts):
            raise ValueError(f"{path} holds the project workflow prompts. Choose a separate project workspace.")
        declined = declined_checkout(path)
        if declined is not None:
            raise ValueError(f"You declined {declined}. Choose a different checkout or a GitHub repository.")
        validate_git_workspace(path)
        if path == TEMPLATE and not template_project:
            raise ValueError("Choose a separate project workspace checkout.")
        return path

    default = "standalone" if standalone and not candidates else "clone"
    choices = "path, GitHub owner/repo or URL, clone, create"
    if standalone:
        choices += ", or standalone"
    workspace = ask(f"Project workspace ({choices})", default, workspace_choice)
    if workspace == "create":
        return create_project(parent)
    if isinstance(workspace, str):
        url = workspace
        if workspace == "clone":
            url = ask("GitHub repository for the project workspace (owner/repo or clone URL)", "", github_clone_url)
        if destination in candidates:
            raise ValueError(f"The workspace destination {destination} already contains a checkout.")
        return clone_workspace(parent, url, select_download_ref)
    return workspace


def ensure_project_ref(workspace, ref):
    if run_git(workspace, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0:
        return
    validate_git_workspace(workspace)
    origin = run_git(workspace, "config", "--local", "--get", "remote.origin.url")
    if origin.returncode:
        raise ValueError(f"Set a GitHub origin on {workspace} to fetch the trusted project definition")
    github_repo(origin.stdout.rstrip("\n"))
    branch = ref.removeprefix(ORIGIN_REFS)
    subprocess.run(
        ["git", "-C", str(workspace), "fetch", "--no-tags", "--no-recurse-submodules", "origin",
         f"refs/heads/{branch}:{ref}"], check=True,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("init", "update", "check", "migrate"), nargs="?")
    parser.add_argument("workspace", type=Path, nargs="?", help="project Git checkout")
    parser.add_argument("--project-ref", help="trusted refs/remotes/origin/<branch> for manifest-based init or migration")
    parser.add_argument("--clone-components", action="store_true", help="clone missing component repositories during migration")
    parser.add_argument("--workprompts", help="project prompts source repository (local path, file URL, or GitHub clone URL)")
    parser.add_argument("--non-interactive", action="store_true", help="use defaults for new settings")
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    if args.mode == "migrate" and (args.project_ref is None or args.workprompts is not None):
        parser.error("migrate requires --project-ref and keeps the existing workflow prompts checkout")
    if args.clone_components and args.mode != "migrate":
        parser.error("--clone-components requires migrate")
    try:
        requested_workprompts = workprompts_request(args.workprompts, github_shorthand=True) if args.workprompts is not None else None
        if isinstance(requested_workprompts, Path):
            requested_workprompts = requested_workprompts.absolute()
        wizard = (args.mode is None and args.workspace is None and not args.non_interactive and sys.stdin.isatty())
        if wizard:
            workspace = select_project(requested_workprompts)
        elif args.workspace is not None:
            workspace = args.workspace.resolve(strict=True)
        elif args.mode in ("update", "check", "migrate"):
            workspace = default_workspace(TEMPLATE)
        else:
            workspace = TEMPLATE
        if workspace != TEMPLATE and destination_key(workspace.name) in DEPLOYMENT_NAMES:
            raise ValueError(f"{workspace} is reserved for the Hermes installation. Choose a separate project workspace.")
        home = deployment_home(workspace)
        if args.mode in (None, "init") and workspace != TEMPLATE:
            fixed_root = TEMPLATE.name == TEMPLATE_NAME or bool(os.environ.get("HERMES_INSTALL_PARENT"))
            parent = TEMPLATE.parent if fixed_root or wizard else workspace.parent
            registered = (bound_workspace(home) == workspace or (home / PLAIN_REPOSITORY_FILE).is_file()
                          or (home / PROJECT_REF_FILE).is_file())
            if not registered or fixed_root and home != parent / HOME_NAME:
                workspace = import_workspace(parent, workspace)
                home = deployment_home(workspace)
        if args.mode == "migrate":
            check_managed_runtime(workspace, manifest=None)
            with installation_lock(workspace):
                installed_policy = home / "kanban-workflow" / "project.py"
                if (not installed_policy.is_file()
                        or installed_policy.read_bytes() != (TEMPLATE / "scripts" / "project.py").read_bytes()):
                    raise ValueError("Update the installed workflow from this template before migration")
                project_id = migrate_workspace(workspace, args.project_ref, clone=args.clone_components)
            print(f"Architect project {project_id} uses the trusted project definition at {args.project_ref}")
            return 0
        plain = plain_workspace(workspace)
        pin = home / PROJECT_REF_FILE
        manifest_mode = not plain and (args.project_ref is not None or pin.exists() or pin.is_symlink())
        if args.project_ref is not None and (plain or args.mode in ("check", "update")):
            parser.error("Use migrate --project-ref for an existing plain deployment, or init --project-ref for a new one")
        legacy = not manifest_mode and not plain and (
            workspace == TEMPLATE or args.mode == "update" and home.parent == workspace
        )
        if legacy and requested_workprompts is not None:
            parser.error("--workprompts requires a project Git checkout")
        manifest = None
        project_ref = None
        if manifest_mode:
            project_ref = approved_ref(workspace, args.project_ref)
            if args.project_ref is not None:
                ensure_project_ref(workspace, project_ref)
            manifest, revision = approved_manifest(workspace, ref=project_ref)
            for doc in manifest.get("authoritative_docs", []):
                approved_file(workspace, revision, doc)
        if wizard and not legacy and not manifest_mode:
            print(f"Project workspace for card worktrees is {workspace}.")
        install(workspace, manifest, args.mode or "init", args.non_interactive, legacy, project_ref,
                workprompts=requested_workprompts)
    except (EOFError, KeyboardInterrupt):
        print("\nInstallation cancelled.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        print(f"Installation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
