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
from urllib.parse import urlsplit

from hermes_dashboard import (
    DEFAULT_PORT, DashboardPortInUse, dashboard_access, dashboard_home, dashboard_running,
    parse_port, read_dashboard_settings, ssh_defaults,
)


WORKSPACE = Path(__file__).resolve().parents[1]
HERMES_HOME = WORKSPACE / ".hermes-local"
SETTINGS_FILE = HERMES_HOME / "dashboard.env"
CODEX_MODEL_FILE = HERMES_HOME / "kanban-workflow" / "default-codex-model"
MIN_CODEX = (0, 172, 0)
HERMES_PROVIDER = "openai-codex"


def check_prerequisites():
    env = os.environ.copy()
    local_bin = HERMES_HOME / "bin"
    if local_bin.is_dir():
        env["PATH"] = os.pathsep.join((str(local_bin), os.environ.get("PATH", os.defpath)))
    missing = [name for name in ("bash", "flock", "git", "hermes", "codex", "python3")
               if not shutil.which(name, path=env.get("PATH"))]
    if sys.version_info < (3, 9):
        missing.append("Python 3.9 or later")
    if any(importlib.util.find_spec(module) is None for module in ("venv", "ensurepip")):
        missing.append("Python venv with pip support (python3-venv on Debian/Ubuntu)")
    if missing:
        raise RuntimeError("Missing prerequisites: " + ", ".join(missing))

    def probe(*command):
        result = subprocess.run(command, env=env, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(f"{shlex.join(command)} failed:\n{result.stdout.strip()}")
        return result.stdout

    if "--isolated" not in probe("hermes", "dashboard", "--help"):
        raise RuntimeError("Upgrade Hermes to a version with hermes dashboard --isolated support.")
    probe("hermes", "pm", "install", "--help")
    probe("hermes", "kanban", "boards", "set-default-workdir", "--help")
    version = re.search(r"\bcodex-cli (\d+)\.(\d+)\.(\d+)", probe("codex", "--version"))
    if not version or tuple(map(int, version.groups())) < MIN_CODEX:
        raise RuntimeError("Codex CLI 0.172.0 or later is required.")
    return env


def direnv_active(env):
    envrc = env.get("DIRENV_FILE")
    return bool(envrc and env.get("DIRENV_DIFF") and Path(envrc).resolve() == WORKSPACE / ".envrc")


def profile_model(profile, env):
    if not (HERMES_HOME / "profiles" / profile / "config.yaml").is_file():
        return None
    result = subprocess.run(
        ["hermes", "-p", profile, "config", "get", "model", "--json"],
        env={**env, "HERMES_HOME": str(HERMES_HOME)}, stdin=subprocess.DEVNULL,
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


def clone_worktree_repository(repository):
    url, relative_path = repository
    checkout = HERMES_HOME / "repos" / relative_path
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
    try:
        previous_port = parse_port(settings.get("HERMES_DASHBOARD_PORT") or DEFAULT_PORT)
    except ValueError:
        previous_port = DEFAULT_PORT

    def available_port(value):
        port = parse_port(value)
        dashboard_running(HERMES_HOME, port)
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


def save_settings(settings):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=HERMES_HOME, delete=False) as output:
        temp = Path(output.name)
        try:
            for key, value in settings.items():
                output.write(f"{key}={shlex.quote(value)}\n")
            output.close()
            temp.replace(SETTINGS_FILE)
        finally:
            temp.unlink(missing_ok=True)


def prepare_workspace(previous_port, port, developer_model, reviewer_model, codex_model, repository):
    env = {**os.environ, "HERMES_DASHBOARD_AUTOSTART": "0"}
    workspace_shell = ["bash", "-c", 'source ./.hermes-env.sh && exec "$@"', "hermes-setup"]
    HERMES_HOME.mkdir(mode=0o700, exist_ok=True)
    subprocess.run([*workspace_shell, "hermes", "pm", "install"], env=env, check=True)
    venv = HERMES_HOME / "workflow-venv"
    python = venv / "bin" / "python"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "-r", "workflow/requirements.txt"], check=True)
    subprocess.run([
        *workspace_shell, str(python), "workflow/kanban.py", "install",
        "--provider", HERMES_PROVIDER, "--developer-model", developer_model, "--reviewer-model", reviewer_model,
        "--codex-model", codex_model,
    ], env=env, check=True)
    if repository is not None:
        checkout = clone_worktree_repository(repository)
        subprocess.run([
            *workspace_shell, "hermes", "kanban", "boards", "set-default-workdir", "default", str(checkout),
        ], env=env, check=True)
        subprocess.run([
            *workspace_shell, "hermes", "kanban", "boards", "rename", "default", "--", checkout.name,
        ], env=env, check=True)
    dashboard_running(HERMES_HOME, port)
    if previous_port != port and dashboard_home(previous_port) == str(HERMES_HOME.resolve()):
        subprocess.run([*workspace_shell, "hermes", "dashboard", "--stop"], env=env, check=True)


def show_next_steps(settings, port, automatic_env):
    url, tunnel = dashboard_access(port, settings)
    shell = "zsh" if Path(os.environ.get("SHELL", "")).name == "zsh" else "bash"
    startup_file = "~/.zshrc" if shell == "zsh" else "~/.bashrc"
    print(f"\nWorkspace prepared. Dashboard settings saved to {SETTINGS_FILE}")
    if not automatic_env:
        print("\nOpen the project shell and start the dashboard.")
        print(f"  {shlex.join(['cd', str(WORKSPACE)])}")
        print("  ./env.sh")
        print("Your prompt will show (hermes). Type exit to return to your previous shell.")
        print(f"\nFor automatic loading, install direnv and add these lines once after your prompt setup in {startup_file}.")
        print(f'  eval "$(direnv hook {shell})"')
    else:
        print(f"\nFor the (hermes) prompt, update {startup_file} once after your prompt setup.")
    if shell == "zsh":
        print("  setopt PROMPT_SUBST")
    print("  PS1='${HERMES_KANBAN_PROMPT-}'\"$PS1\"")
    print("Open a new terminal and enter the project directory.")
    print("\nFor automatic loading, approve this project's .envrc from the project directory.")
    print("  direnv allow")
    print("Direnv then loads the settings and starts the dashboard when you enter the directory.")
    print("\nCheck the shared Hermes login for the developer and reviewer.")
    print(f"  hermes -p default auth status {HERMES_PROVIDER}")
    print("If Hermes is logged out, sign in once for both agents.")
    print(f"  hermes -p default auth add {HERMES_PROVIDER} --type oauth")
    print("\nCheck the Codex CLI login used to do the work on cards.")
    print("  codex login status")
    print("\nSign in to Codex if it is logged out.")
    print("  codex login")
    print("\nIf the workspace gateway is stopped, start it and leave it running.")
    print("  hermes gateway run")
    if tunnel:
        print(f"\nRun this on your client machine and leave the tunnel open.\n  {tunnel}")
    print(f"\nOpen {url}")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        os.chdir(WORKSPACE)
        env = check_prerequisites()
        settings = read_dashboard_settings(SETTINGS_FILE)
        previous_port, port = select_dashboard(settings)
        developer_default = profile_model("developer", env) or "gpt-6.1-terra"
        reviewer_default = profile_model("reviewer", env) or "gpt-6.2-sol"
        codex_default = "gpt-6.2-sol"
        if CODEX_MODEL_FILE.is_file():
            codex_default = CODEX_MODEL_FILE.read_text().strip() or codex_default
        print("\nThe installer creates two Hermes agents for the Kanban board.")
        print("  The card coordinator (developer) reads assigned cards and uses Codex to do the work.")
        print("  The reviewer checks the result and approves it or asks for changes.")
        print(f"\nBoth agents use the {HERMES_PROVIDER} provider. Choose a Hermes model for each agent")
        print("and a default Codex model for the developer jobs.")
        print("Add a line such as 'model: gpt-6.2-astra' to a card description to override the Codex default.")
        print("Press Enter to accept the value in brackets.\n")
        developer_model = ask("Hermes model for the card coordinator", developer_default)
        reviewer_model = ask("Hermes model for the reviewer", reviewer_default)
        codex_model = ask("Default Codex model for developer jobs", codex_default, codex_model_id)
        print("\nHermes supports multiple boards. You can create a board for each additional repository later.")
        print("Enter a repository to clone and use for the Default board, or press Enter to skip repository setup.")
        repository = ask("Default repository (GitHub owner/repo or Git clone URL)", "", worktree_repository)
        prepare_workspace(previous_port, port, developer_model, reviewer_model, codex_model, repository)
        save_settings(settings)
        show_next_steps(settings, port, direnv_active(env))
    except (EOFError, KeyboardInterrupt):
        print("\nInstallation cancelled.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Installation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
