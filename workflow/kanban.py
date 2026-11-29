#!/usr/bin/env python3
"""Install and run the repository-independent Hermes Kanban workflow."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from websockets.exceptions import WebSocketException

from codex_session import Cancelled, RpcError, WorkflowError, app_server, read_report
from repository import command, git_evidence, prepare_workspace, verified_pr


SOURCE = Path(__file__).resolve().parent
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
LEGACY_MODELS = {
    "dev-codex-astra-6-2": "gpt-6.2-astra",
    "dev-codex-sol-6-2": DEFAULT_CODEX_MODEL,
    "dev-codex-sol-6-1": "gpt-6.1-sol",
}
OPERATOR_COMMENT_AUTHORS = {"dashboard", "desktop", "default", "user", "operator"}
CARD_PATTERN = re.compile(r"t_[0-9a-f]+")
BOARD_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
NETWORK_DENIAL = re.compile(
    r'''Network access to \\?["']([a-z0-9][a-z0-9.-]*)\\?["'] was blocked: domain is not on the allowlist''',
    re.IGNORECASE,
)


def hermes_home():
    if SOURCE.name == "kanban-workflow":
        return SOURCE.parent
    return Path(os.environ.get("HERMES_HOME", SOURCE.parent / ".hermes-local")).expanduser().resolve()


def write_file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(contents.encode())
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save(path, value):
    write_file(path, json.dumps(value) + "\n")


def load(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


@contextmanager
def lock(path, *, blocking=True):
    with path.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield None
        else:
            yield file


def cli(*args):
    return shlex.join([sys.executable, str(SOURCE / "kanban.py"), *map(str, args)])


def codex_env(workspace=None):
    env = {**os.environ, "CODEX_HOME": str(hermes_home() / "codex"), "GIT_TERMINAL_PROMPT": "0"}
    if workspace is not None:
        # A Hermes scratch directory can sit inside the configuration repository.
        env["GIT_CEILING_DIRECTORIES"] = str(workspace.parent)
    return env


def cmd_install(args):
    for executable in ("hermes", "codex", "git"):
        if not shutil.which(executable):
            raise WorkflowError(f"Install {executable} before installing the workflow")
    home = hermes_home()
    destination = home / "kanban-workflow"
    launcher = shlex.join([sys.executable, str(destination / "kanban.py")])
    env = {**os.environ, "HERMES_HOME": str(home)}
    codex_config = home / "codex" / "config.toml"
    if not codex_config.exists():
        write_file(codex_config, 'default_permissions = ":workspace"\n')
    for name in ("codex_session.py", "repository.py", "kanban.py", "developer.md", "reviewer.md", "requirements.txt"):
        write_file(destination / name, (SOURCE / name).read_text())
    write_file(destination / "operator-launcher.sh", f'#!/usr/bin/env bash\nexec {launcher} "$@"\n')

    for profile in ("developer", "reviewer"):
        reviewer = profile == "reviewer"
        model = args.reviewer_model if reviewer else args.developer_model
        provider = (args.reviewer_provider or args.provider) if reviewer else args.provider
        directory = destination / "profiles" / profile
        description = "Reviews Kanban deliverables." if reviewer else "Runs Codex for Kanban development tasks."
        write_file(directory / "distribution.yaml", (
            f"name: {profile}\nversion: 1.0.0\ndescription: {description}\n"
            "distribution_owned:\n  - SOUL.md\n"
        ))
        template = (SOURCE / ("reviewer.md" if reviewer else "developer.md")).read_text()
        text = template.replace("@LAUNCHER@", launcher)
        write_file(directory / "SOUL.md", text)
        command(["hermes", "profile", "install", str(directory), "--force", "--yes"], env=env)
        profile_config = ["hermes", "-p", profile, "config", "set"]
        for key, value in (
            ("model.provider", provider), ("model.default", model),
            ("model.openai_runtime", "auto"), ("terminal.backend", "local"),
        ):
            command([*profile_config, key, value], env=env)
        if reviewer:
            command(["hermes", "-p", profile, "skills", "install", "sdlc-review", "--yes"], env=env)

    command(["hermes", "config", "set", "kanban.auto_decompose", "false"], env=env)
    command(["hermes", "kanban", "init"], env=env)
    print(f"Installed developer and reviewer in {home}")


def card_dir(args):
    if not CARD_PATTERN.fullmatch(args.card) or not BOARD_PATTERN.fullmatch(args.board):
        raise WorkflowError("Invalid Kanban card ID or board name")
    directory = hermes_home() / "kanban-workflow" / "cards" / args.board / args.card
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    return directory


def read_card(args):
    env = {**os.environ, "HERMES_HOME": str(hermes_home())}
    result = command(["hermes", "kanban", "--board", args.board, "show", "--json", "--", args.card], env=env)
    show = json.loads(result)
    card = show["task"]
    if card.get("current_run_id") is None:
        running = [run for run in show["runs"] if run["status"] == "running" and run["profile"] == card["assignee"]]
        if len(running) == 1:
            card["current_run_id"] = running[0]["id"]
    return card, show["comments"]


def verify_run(args, card):
    assignee = card["assignee"]
    if card["status"] != "running" or (assignee != "developer" and assignee not in LEGACY_MODELS):
        raise WorkflowError("The card must be running under a developer profile")
    if args.model is not None and LEGACY_MODELS.get(assignee) != args.model:
        raise WorkflowError("The requested model does not match the legacy developer profile")
    if not isinstance(card.get("current_run_id"), int) or not card.get("workspace_path"):
        raise WorkflowError("The dispatcher has not prepared this card's run")
    if getattr(args, "run_id", card["current_run_id"]) != card["current_run_id"]:
        raise WorkflowError("The card now belongs to a different Kanban run")


def files_for_run(directory, run_id):
    run_dir = directory / "runs" / str(run_id)
    run_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    return run_dir


def cmd_prepare(args):
    directory = card_dir(args)
    card, _ = read_card(args)
    verify_run(args, card)
    run_id = card["current_run_id"]
    run_dir = files_for_run(directory, run_id)
    board = ("--board", args.board)
    model_arg = (args.model,) if args.model is not None else ()
    description_path = run_dir / "description.md"
    edit = shlex.join(["env", f"HERMES_HOME={hermes_home()}", "hermes", "kanban", *board, "edit", args.card])
    read_description = f"kanban_description=$(cat -- {shlex.quote(str(description_path))})"
    emit({
        "intake_path": str(run_dir / "intake.json"),
        "description_path": str(description_path),
        "description_command": f'{read_description} && test -n "$kanban_description" && {edit} --body="$kanban_description"',
        "run_command": cli("run", *model_arg, args.card, run_id, *board),
        "session_command": cli("session", args.card, run_id, *board),
        "result_path": str(run_dir / "result.json"),
    })


def codex_model(assignee, comments):
    if assignee in LEGACY_MODELS:
        return LEGACY_MODELS[assignee]
    for comment in reversed(comments):
        if comment["author"] not in OPERATOR_COMMENT_AUTHORS:
            continue
        body = comment["body"].strip()
        if not body.startswith("model:") or len(body.splitlines()) != 1:
            continue
        return body.removeprefix("model:").strip() or DEFAULT_CODEX_MODEL
    return DEFAULT_CODEX_MODEL


def read_intake(path):
    value = load(path)
    if not isinstance(value, dict):
        raise WorkflowError("Supply the task information in the intake JSON file")
    keys = {"instruction", "repository", "branch", "pr", "deliverable"}
    if set(value) != keys or not all(item is None or isinstance(item, str) for item in value.values()):
        raise WorkflowError("Intake needs instruction, repository, branch, pr, and deliverable fields")
    value = {key: (item or "").strip() or None for key, item in value.items()}
    if not value["instruction"] or value["deliverable"] not in ("pr", "other"):
        raise WorkflowError("Specify the work and whether the deliverable is a PR or another result")
    return value


def codex_instruction(card, intake, work):
    instruction = (
        f"Implement the task for Hermes Kanban card {card['id']} in the current workspace. "
        "Keep the work and its verification inside this card's workspace. "
        "Report a concise factual summary and verification evidence. Use blocked if the task cannot be completed. "
        "List deliverable files as paths relative to the workspace.\n\n"
    )
    if work["repository"]:
        instruction += "Leave the task's Git checkout clean and publish any task commits for a PR.\n\n"
    else:
        instruction += "This card uses a standalone scratch directory. Verify the requested deliverable directly.\n\n"
    if work["target"]:
        pr = work.get("verified_pr") or work["initial_pr"]
        target = f"GitHub target {work['target']}, base branch {work['base_branch']}."
        if pr:
            target += f" Update the existing PR {pr}, using its head branch {work['push_branch']}."
        else:
            target += f" Open a PR using head branch {work['push_branch']}."
        if work["push_repository"]:
            target += f" The existing PR head repository is {work['push_repository']}."
        instruction += target + " Return the PR URL.\n\n"
    return instruction + f"Card: {card['title']}\n\n{intake['instruction']}"


def wait_for_handoff(client, initial, directory, live):
    operator_attached = False
    while True:
        try:
            client.receive(0.25)
        except TimeoutError:
            pass
        if initial not in client.completed or client.active:
            continue
        with lock(directory / "join.lock"):
            with lock(directory / "operator.lock", blocking=False) as disconnected:
                if disconnected and client.settled():
                    current = load(directory / "live.json", live)
                    operator_attached = current.get("operator_attached", False)
                    save(directory / "live.json", {**current, "accepting": False})
                    break
    return operator_attached


def safe_artifacts(workspace, items):
    artifacts = []
    for item in items:
        try:
            candidate = (workspace / item).resolve(strict=True)
        except (OSError, ValueError, RuntimeError):
            continue
        if candidate.is_relative_to(workspace) and candidate.is_file():
            relative = candidate.relative_to(workspace)
            if not set(relative.parts).intersection({".git", ".codex", ".aws"}):
                artifacts.append(str(candidate))
    return list(dict.fromkeys(artifacts))


def finish(directory, work, thread_id, initial, report, operator_attached, conversation):
    workspace = Path(work["cwd"])
    if not operator_attached:
        if initial["status"] != "completed" or not report:
            raise WorkflowError("Codex did not return a valid handoff. Inspect the saved session")
        if report["status"] != "ready":
            raise WorkflowError(report["summary"])

    evidence = {"workspace": work["cwd"], "codex_thread_id": thread_id}
    if work["repository"]:
        evidence.update(git_evidence(workspace))
        if evidence["local_changes"]:
            raise WorkflowError("Uncommitted files remain in the card workspace: " + ", ".join(evidence["local_changes"][:12]))
    if work["target"]:
        proposed = report.get("pr_url") if report and not operator_attached else None
        evidence.update(verified_pr(work, evidence["head_sha"], proposed))
        evidence["unpushed_commits"] = 0  # The identical head is already published on the PR.
        save(directory / "work.json", {**work, "verified_pr": evidence["pr_url"]})
    elif work["repository"] and evidence["unpushed_commits"] != 0:
        raise WorkflowError("The Git checkout contains unpushed commits or their remote state is unknown")

    return {
        "status": "needs_assessment" if operator_attached and not work["target"] else "ready",
        "summary": None if operator_attached else report["summary"],
        "verification": None if operator_attached else report["verification"],
        "metadata": evidence,
        "artifacts": safe_artifacts(workspace, report["artifacts"]) if report else [],
        "conversation": conversation if operator_attached else None,
    }


def cancel_run(_number, _frame):
    raise Cancelled("The Kanban run was stopped. Resume the saved Codex thread to continue")


def resume_or_start(client, cwd, model, previous):
    try:
        return client.open_thread(cwd, model, previous.get("thread_id"))
    except RpcError as exc:
        missing = "not found" in exc.message or "no rollout" in exc.message
        if exc.model_rejected or not previous or previous.get("started", True) or not missing:
            raise
        return client.open_thread(cwd, model, None)


def allowlist_block(log_path, error=""):
    denied = set(NETWORK_DENIAL.findall(error))
    try:
        with log_path.open(errors="replace") as log:
            for line in log:
                denied.update(NETWORK_DENIAL.findall(line))
    except FileNotFoundError:
        pass
    hosts = sorted({host.lower() for host in denied})
    if not hosts:
        return None
    config = hermes_home() / "codex" / "config.toml"
    return {
        "status": "blocked",
        "reason": f"Please add {', '.join(hosts)} to the active Codex network allowlist in {config}, then unblock the card.",
        "allowlist_hosts": hosts,
    }


def run_codex(directory, run_id, work, instruction, model, log_path, lease):
    cwd = Path(work["cwd"])
    previous = load(directory / "thread.json", {})
    if previous and previous["cwd"] != str(cwd):
        raise WorkflowError("The saved Codex thread uses a different workspace")
    with app_server(cwd, codex_env(cwd), log_path, lease_fd=lease.fileno()) as (client, endpoint):
        thread_id = resume_or_start(client, cwd, model, previous)
        thread = {"thread_id": thread_id, "cwd": str(cwd),
                  "started": thread_id == previous.get("thread_id") and previous.get("started", True)}
        save(directory / "thread.json", thread)
        initial = client.start_turn(cwd, model, instruction)
        save(directory / "thread.json", {**thread, "started": True})
        live = {"run_id": run_id, "thread_id": thread_id, "socket": str(endpoint), "accepting": True}
        save(directory / "live.json", live)
        operator_attached = wait_for_handoff(client, initial, directory, live)
        initial_turn = client.completed[initial]
        failed = next((turn for turn in client.completed.values() if turn["status"] == "failed"), None)
        if failed:
            error = failed.get("error") or {"message": "A turn in the Codex session failed"}
            if failed is initial_turn:
                raise RpcError("turn/completed", error)
            raise WorkflowError(error.get("message", "A turn in the Codex session failed"))
        transcript = client.conversation(initial) if operator_attached else None
        report = read_report(client.messages.get(initial))
    return allowlist_block(log_path) or finish(
        directory, work, thread_id, initial_turn, report, operator_attached, transcript,
    )


def cmd_run(args):
    directory = card_dir(args)
    run_dir = files_for_run(directory, args.run_id)
    log_path = run_dir / "app-server.log"
    with lock(directory / "run.lock", blocking=False) as lease:
        if lease is None:
            raise WorkflowError("This card's launcher is already running or cleaning up its Codex session")
        if (saved := load(run_dir / "result.json")) is not None:
            emit(saved)
            return
        signal.signal(signal.SIGTERM, cancel_run)
        signal.signal(signal.SIGINT, cancel_run)
        fallback_from = None
        try:
            card, comments = read_card(args)
            verify_run(args, card)
            model = codex_model(card["assignee"], comments)
            kind = card["workspace_kind"]
            if kind not in ("scratch", "worktree"):
                raise WorkflowError("Choose a Hermes scratch or worktree workspace for this card")
            intake = read_intake(run_dir / "intake.json")
            workspace = Path(card["workspace_path"]).resolve(strict=True)
            work = prepare_workspace(workspace, kind, args.card, intake, load(directory / "work.json"))
            save(directory / "work.json", work)
            instruction = codex_instruction(card, intake, work)
            try:
                result = run_codex(directory, args.run_id, work, instruction, model, log_path, lease)
            except RpcError as exc:
                if card["assignee"] != "developer" or model == DEFAULT_CODEX_MODEL or not exc.model_rejected:
                    raise
                fallback_from = model
                result = run_codex(directory, args.run_id, work, instruction, DEFAULT_CODEX_MODEL, log_path, lease)
        except (WorkflowError, OSError, ValueError, KeyError, WebSocketException) as exc:
            reason = str(exc)
            if NETWORK_DENIAL.search(reason):
                result = allowlist_block(log_path, reason)
            else:
                result = {"status": "blocked", "reason": reason}
        finally:
            with lock(directory / "join.lock"):
                (directory / "live.json").unlink(missing_ok=True)

        if fallback_from is not None:
            result["model_fallback"] = {"requested": fallback_from, "used": DEFAULT_CODEX_MODEL}
        save(run_dir / "result.json", result)
        emit(result)


def cmd_session(args):
    directory = card_dir(args)
    result_path = files_for_run(directory, args.run_id) / "result.json"
    deadline = time.monotonic() + 15
    board = () if args.board == "default" else ("--board", args.board)
    session = shlex.join(["./workflow/session.sh", args.card, *board])
    while True:
        live = load(directory / "live.json", {})
        thread = load(directory / "thread.json", {})
        if live.get("run_id") == args.run_id and live.get("accepting") and Path(live["socket"]).is_socket():
            emit({"status": "active", "operator_command": session, "thread_id": live["thread_id"]})
            return
        if result_path.exists():
            command = session if thread and thread.get("started", True) else None
            emit({"status": "finished", "operator_command": command})
            return
        if time.monotonic() >= deadline:
            emit({"status": "starting"})
            return
        time.sleep(0.25)


def attach_live(directory):
    with (directory / "operator.lock").open("a") as lease:
        with lock(directory / "join.lock"):
            live = load(directory / "live.json", {})
            if not live.get("accepting") or not Path(live["socket"]).is_socket():
                return
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkflowError("An operator is already attached to this card") from exc
            save(directory / "live.json", {**live, "operator_attached": True})
        # Replace this process so the operator lease follows the terminal client.
        os.set_inheritable(lease.fileno(), True)
        env = codex_env()
        os.execvpe("codex", ["codex", "--remote", f"unix://{live['socket']}", "resume", live["thread_id"]], env)


def resume_saved(directory, lease):
    thread = load(directory / "thread.json")
    if not thread or not thread.get("started", True):
        raise WorkflowError("This card has no saved Codex thread")
    workspace = Path(thread["cwd"])
    options = ["--no-daemon"]
    if not workspace.is_dir():
        print(f"Original workspace cleaned up: {workspace}. Opening the saved conversation read-only.", file=sys.stderr)
        workspace = directory / "inspection"
        workspace.mkdir(exist_ok=True, mode=0o700)
        options.extend(["--sandbox", "read-only", "--ask-for-approval", "never"])
    os.set_inheritable(lease.fileno(), True)
    os.execvpe("codex", ["codex", "resume", *options, "-C", str(workspace), thread["thread_id"]], codex_env(workspace))


def cmd_connect(args):
    directory = card_dir(args)
    deadline = time.monotonic() + 15
    while True:
        # A free run lock lets us resume exclusively, even if a dead worker left live.json.
        with lock(directory / "run.lock", blocking=False) as lease:
            if lease is not None:
                resume_saved(directory, lease)
                return
        attach_live(directory)
        if time.monotonic() >= deadline:
            raise WorkflowError("The card's Codex session is busy. Retry when the worker has finished starting or stopping, or the other operator has exited")
        time.sleep(0.25)


def cmd_inspect(args):
    directory = card_dir(args)
    work = load(directory / "work.json")
    if not work:
        raise WorkflowError("The developer has not prepared this card's workspace")
    workspace = Path(work["cwd"])
    if not workspace.is_dir():
        raise WorkflowError(f"The card workspace is unavailable: {workspace}")
    evidence = {"workspace": str(workspace), "repository": work["repository"]}
    if work["repository"]:
        evidence.update(git_evidence(workspace))
    if work["target"]:
        try:
            evidence.update(verified_pr(work, evidence["head_sha"]))
            evidence["unpushed_commits"] = 0
        except WorkflowError as exc:
            evidence["pr_problem"] = str(exc)
    emit(evidence)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    install = subcommands.add_parser("install", help="install or update the native Hermes profiles")
    install.add_argument("--provider", required=True)
    install.add_argument("--developer-model", required=True)
    install.add_argument("--reviewer-model", required=True)
    install.add_argument("--reviewer-provider")
    install.set_defaults(handler=cmd_install)
    for name, handler in (("prepare", cmd_prepare), ("run", cmd_run), ("session", cmd_session),
                          ("connect", cmd_connect), ("inspect", cmd_inspect)):
        aliases = ["attach", "resume"] if name == "connect" else []
        sub = subcommands.add_parser(name, aliases=aliases)
        if name in ("prepare", "run"):
            sub.add_argument("model", nargs="?", help=argparse.SUPPRESS)
        sub.add_argument("card")
        if name in ("run", "session"):
            sub.add_argument("run_id", type=int)
        sub.add_argument("--board", default=os.environ.get("HERMES_KANBAN_BOARD") or "default")
        sub.set_defaults(handler=handler)
    args = parser.parse_args()
    try:
        args.handler(args)
    except (WorkflowError, ValueError, OSError, KeyError, WebSocketException) as exc:
        emit({"status": "blocked", "reason": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
