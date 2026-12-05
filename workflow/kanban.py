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
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from websockets.exceptions import WebSocketException

from codex_session import Cancelled, RpcError, WorkflowError, app_server, read_report, saved_dynamic_tools
from components import (COMMIT, check_component_stack, check_components, component_plans, intake_components,
                        prepare_components, project_final, save_verified_components)
from evidence_only import applies, approved_base, check_draft, load_request
from references import add_references, reference_url, write_references
from repository import (PR_PATTERN, command, git_evidence, github_repo, head_repository, prepare_native_workspace,
                        prepare_workspace, read_pr, verify_native_worktree, verify_pr_checkout)
from worker_sandbox import DEFAULT_POLICY, POLICY_PATH, launch_configuration, validate_policy


SOURCE = Path(__file__).resolve().parent
CODEX_MODEL_FILE = "default-codex-model"
NEXT_NETWORK_PROXY = "network-proxy.next.json"
SESSION_RESTART = "session-restart.json"
PUBLICATION_EVIDENCE = "publication-evidence.json"
OPERATOR_COMMENT_AUTHORS = {"dashboard", "desktop", "default", "user", "operator"}
DESCRIPTION_MODEL = re.compile(r"^model:[ \t]*(\S+)[ \t\r]*$", re.MULTILINE)
CARD_PATTERN = re.compile(r"t_[0-9a-f]+")
BOARD_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
NETWORK_DENIAL = re.compile(
    r'''Network access to \\?["']([a-z0-9][a-z0-9.-]*)\\?["'] was blocked: domain is not on the allowlist''',
    re.IGNORECASE,
)
PUBLISH_TOOL = {
    "type": "function",
    "name": "github_app_publish",
    "description": "Publish the tested commits and refresh verified test evidence on the same GitHub App drafts. "
                   "Returns the exact draft URLs and head SHAs after verifying the updates.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "PR title. Defaults to the card title."},
            "summary": {"type": "string", "description": "Describe the changes and the tests performed."},
            "verification": {"type": "string", "description": "Test commands and results for the current exact commits."},
            "artifacts": {"type": "array", "items": {"type": "string"}, "description": "Paths to test receipts relative to the workspace."},
            "verification_checkouts": {"type": "object", "additionalProperties": {"type": "string"},
                                       "description": "Optional component names mapped to relative Git checkout paths."},
        },
        "required": ["summary"],
        "additionalProperties": False,
    },
}
PROXY_DENIAL = re.compile(
    r'"status"\s*:\s*"blocked"\s*,\s*"host"\s*:\s*"([a-z0-9.-]+)"\s*,\s*"reason"\s*:\s*"not_allowed"',
    re.IGNORECASE,
)


def hermes_home():
    if SOURCE.name == "code" and SOURCE.parent.name == "kanban-workflow":
        return SOURCE.parent.parent
    if SOURCE.name == "kanban-workflow":
        return SOURCE.parent
    configured = os.environ.get("HERMES_KANBAN_HOME") or os.environ.get("HERMES_HOME")
    home = Path(configured) if configured else SOURCE.parent / ".hermes-local"
    return home.expanduser().resolve()


def write_file(path, contents, *, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), mode)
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


def codex_env(workspace=None, *, managed=False):
    env = {**os.environ, "CODEX_HOME": str(hermes_home() / "codex"), "GIT_TERMINAL_PROMPT": "0"}
    if managed or project_pin().is_file() or plain_repository_marker().is_file():
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
                    "HERMES_GITHUB_APP_CONFIG", "HERMES_GITHUB_APP_KEY"):
            env.pop(key, None)
    if workspace is not None:
        # A Hermes scratch directory can sit inside the configuration repository.
        env["GIT_CEILING_DIRECTORIES"] = str(workspace.parent)
    return env


def worker_sandbox_policy():
    from project_policy import read_project_setting, recorded_repository

    home = hermes_home()
    policy = read_project_setting(home, POLICY_PATH)
    if policy is not None:
        try:
            return validate_policy(policy)
        except ValueError as error:
            raise ValueError(f"{POLICY_PATH}: {error}") from error
    key = home / "kanban-workflow" / "credentials" / "github-app.pem"
    if recorded_repository(home) is not None or key.exists() or key.is_symlink():
        return DEFAULT_POLICY
    return None


def managed_skill_locked(profile_home, skill):
    sidecar = profile_home / "skills" / ".usage.json"
    try:
        records = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as error:
        raise WorkflowError(f"Could not read the skill lock records in {sidecar}") from error
    if not isinstance(records, dict):
        raise WorkflowError(f"Expected an object in the skill lock records at {sidecar}")
    record = records.get(skill)
    return isinstance(record, dict) and bool(record.get("locked"))


def lock_managed_skills(pending, env):
    if not pending:
        return
    try:
        command(["hermes", "-p", "default", "curator", "lock", "--help"], env=env)
    except WorkflowError as error:
        if not re.search(r"""invalid choice: ['"](?:curator|lock)['"]""", str(error)):
            raise
        print("Installed the managed skills. This Hermes version lacks curator lock; "
              "upgrade Hermes and rerun the installer to protect them from agent edits.", file=sys.stderr)
        return
    for profile, profile_home, skill in pending:
        command(["hermes", "-p", profile, "curator", "lock", skill], env=env)
        if not managed_skill_locked(profile_home, skill):
            raise WorkflowError(f"Hermes did not confirm the lock for {skill} in profile {profile}")


def cmd_install(args):
    if not args.refresh and (not args.codex_model or len(args.codex_model.split()) != 1):
        raise WorkflowError("Enter a single Codex model ID")
    for executable in ("hermes", "codex", "git"):
        if not shutil.which(executable):
            raise WorkflowError(f"Install {executable} before installing the workflow")
    home = hermes_home()
    installer_modules = SOURCE.parent / "scripts"
    if not (installer_modules / "runtime_packages.py").is_file():
        raise WorkflowError("Run install.sh from the workflow template checkout")
    sys.path.insert(0, str(installer_modules))
    try:
        from runtime_packages import ROLES, deploy, prepare
    finally:
        sys.path.pop(0)
    packages = prepare(SOURCE.parent, home)
    destination = home / "kanban-workflow"
    launcher = shlex.join([sys.executable, str(destination / "kanban.py")])
    env = {**os.environ, "HERMES_HOME": str(home)}
    codex_config = home / "codex" / "config.toml"
    if not args.refresh:
        if not (args.provider and args.developer_model and args.reviewer_model):
            raise WorkflowError("Supply the provider and developer and reviewer models on initial setup")
        if not codex_config.exists():
            write_file(codex_config, 'default_permissions = ":workspace"\n')
        if not (destination / CODEX_MODEL_FILE).exists():
            write_file(destination / CODEX_MODEL_FILE, args.codex_model.strip() + "\n")
    profiles = {
        "developer": (args.developer_model, args.provider),
        "reviewer": (args.reviewer_model, args.reviewer_provider or args.provider),
        "coordinator": (args.coordinator_model or args.developer_model, args.provider),
        "architect": (args.architect_model or args.reviewer_model, args.provider),
    }
    existing_profiles = set()
    for profile, description in ROLES.items():
        directory = destination / "profiles" / profile
        write_file(directory / "distribution.yaml", (
            f"name: {profile}\nversion: 1.0.0\ndescription: {description}\n"
            "distribution_owned:\n  - SOUL.md\n"
        ))
        text = (SOURCE / f"{profile}.md").read_text().replace("@LAUNCHER@", launcher)
        write_file(directory / "SOUL.md", text)
        if (home / "profiles" / profile / "config.yaml").is_file():
            existing_profiles.add(profile)
        command(["hermes", "profile", "install", str(directory), "--force", "--yes"], env=env)

    deploy(packages)
    needs_lock = []
    configured_workprompts = (destination / "workprompts-root").exists()
    runners = {role: ("run", role) for role in ("architect", "coordinator")}
    for profile, (model, provider) in profiles.items():
        profile_home = home / "profiles" / profile
        existed = profile in existing_profiles
        skill = f"hermes-kanban-{profile}"
        if not managed_skill_locked(profile_home, skill):
            needs_lock.append((profile, profile_home, skill))
        profile_cli = ["hermes", "-p", profile]
        profile_config = [*profile_cli, "config", "set"]
        if not existed:
            if model and provider:
                for key, value in (("model.provider", provider), ("model.default", model)):
                    command([*profile_config, key, value], env=env)
        if profile == "reviewer" and not existed:
            command([*profile_cli, "skills", "install", "sdlc-review", "--yes"], env=env)
        scoped_role = profile in runners
        if scoped_role or configured_workprompts:
            plugin = profile_home / "plugins" / "hermes-kanban-role"
            bootstrap_plugin = not (plugin / "plugin.yaml").is_file()
            write_file(plugin / "plugin.yaml", (SOURCE / "role-plugin.yaml").read_text())
            write_file(plugin / "__init__.py", (SOURCE / "role_plugin.py").read_text())
            if bootstrap_plugin or not existed:
                command([*profile_cli, "plugins", "enable", "hermes-kanban-role"], env=env)
        if configured_workprompts:
            for key in ("memory.memory_enabled", "memory.user_profile_enabled"):
                command([*profile_config, key, "false"], env=env)
        if scoped_role:
            # These profiles expose only a few tools. Present their schemas directly to the model
            # so the scoped guard can keep rejecting generic tool discovery and execution bridges.
            command([*profile_config, "tools.tool_search.enabled", "off"], env=env)
            if bootstrap_plugin or not existed:
                toolsets = json.dumps(["hermes_kanban_role", "hermes_workprompt", "hermes_kanban_memory"])
                for platform in ("cli", "local", "cron"):
                    command([*profile_config, f"platform_toolsets.{platform}", toolsets], env=env)
    if configured_workprompts:
        runners["memory-refresh"] = ("refresh-memory",)
    for name, arguments in runners.items():
        runner = home / "scripts" / f"hermes-kanban-{name}.sh"
        invocation = shlex.join([sys.executable, str(destination / "roles.py"), *arguments])
        write_file(runner, f"#!/usr/bin/env bash\nset -euo pipefail\nexec {invocation}\n", mode=0o700)
    if configured_workprompts:
        runner = home / "scripts" / "hermes-kanban-proxy.sh"
        invocation = shlex.join([sys.executable, str(destination / "code" / "proxy_cron.py")])
        write_file(runner, f"#!/usr/bin/env bash\nset -euo pipefail\nexec {invocation} \"$@\"\n", mode=0o700)
    lock_managed_skills(needs_lock, env)
    if not args.refresh:
        command(["hermes", "config", "set", "kanban.auto_decompose", "false"], env=env)
    print(f"Installed developer, reviewer, coordinator and architect in {home}")


def card_dir(args):
    if not CARD_PATTERN.fullmatch(args.card) or not BOARD_PATTERN.fullmatch(args.board):
        raise WorkflowError("Invalid Kanban card ID or board name")
    directory = hermes_home() / "kanban-workflow" / "cards" / args.board / args.card
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    return directory


def hermes_env():
    home = str(hermes_home())
    return {**os.environ, "HERMES_HOME": home, "HERMES_KANBAN_HOME": home}


def read_card_data(args, card_id=None):
    env = hermes_env()
    return json.loads(command(["hermes", "kanban", "--board", args.board, "show", "--json", "--",
                               card_id or args.card], env=env))


def read_card(args):
    show = read_card_data(args)
    card = show["task"]
    if card.get("current_run_id") is None:
        running = [run for run in show["runs"] if run["status"] == "running" and run["profile"] == card["assignee"]]
        if len(running) == 1:
            card["current_run_id"] = running[0]["id"]
    return card, show["comments"]


def references_db(args):
    worker = os.environ.get("HERMES_KANBAN_TASK")
    if worker:
        if (worker != args.card or os.environ.get("HERMES_KANBAN_BOARD") != args.board
                or os.environ.get("HERMES_KANBAN_RUN_ID") != str(args.run_id)):
            raise WorkflowError("The References update does not match the dispatched board, card and run")
        if pin := os.environ.get("HERMES_KANBAN_DB"):
            return Path(pin).expanduser()
        raise WorkflowError("The dispatcher did not pin the worker to a Kanban database")
    boards = json.loads(command(["hermes", "kanban", "--board", args.board, "boards", "list", "--json"],
                                env=hermes_env()))
    for board in boards:
        if board["slug"] == args.board and not board.get("archived"):
            return Path(board["db_path"]).expanduser()
    raise WorkflowError("The selected Kanban board is unavailable")


def verified_reference_urls(result):
    if result["status"] != "ready":
        return []
    evidence = result.get("metadata", {})
    requests = evidence.get("pull_requests", [evidence])
    return list(dict.fromkeys(
        reference_url(pr["pr_url"]) for pr in requests
        if pr.get("pr_url") and pr.get("head_sha") and pr["head_sha"] == pr.get("published_head_sha")
    ))


def writeback_references(args, result, *, initial):
    urls = verified_reference_urls(result)
    if not urls:
        return result
    try:
        if os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
            raise WorkflowError("References writeback requires the launcher or coordinator")
        write_references(references_db(args), args.card, urls,
                         running_run_id=args.run_id if initial else None)
        card, _ = read_card(args)
        body = card.get("body") or ""
        if card["id"] != args.card or add_references(body, urls) != body:
            raise WorkflowError("The card readback did not show the verified links in References")
        state = {"status": "verified", "urls": urls}
    except (WorkflowError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
        state = {"status": "failed", "reason": str(exc), "urls": urls,
                 "retry_command": cli("references", args.card, args.run_id, "--board", args.board)}
    return {**result, "references_writeback": state}


def cmd_references(args):
    if os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
        raise WorkflowError("References writeback requires the active Developer or operator")
    active_worker = bool(os.environ.get("HERMES_KANBAN_TASK"))
    if active_worker:
        card, _ = read_card(args)
        verify_run(args, card)
    directory = card_dir(args)
    with lock(directory / "run.lock", blocking=False) as lease:
        if lease is None:
            raise WorkflowError("Retry after the card launcher finishes")
        path = directory / "runs" / str(args.run_id) / "result.json"
        result = load(path)
        if not result or not verified_reference_urls(result):
            raise WorkflowError("This run has no verified pull request handoff to write back")
        result = writeback_references(args, result, initial=active_worker)
        save(path, result)
        emit(result)


def project_workspace():
    from project import workspace_from_home

    return workspace_from_home(hermes_home())


def project_pin():
    return hermes_home() / "kanban-workflow" / "project-ref"


def workprompt_repository():
    runtime = hermes_home()
    marker = runtime / "kanban-workflow" / "workprompts-root"
    if not marker.exists() and not marker.is_symlink():
        return None
    from workprompts import registered_repository

    return registered_repository(runtime)


def workprompt_snapshot(profile, *, include_logs=False):
    repo = workprompt_repository()
    if repo is None:
        return {"status": "unconfigured", "profile": profile}
    from workprompts import prompt_commit, read_memory, read_prompt

    revision = prompt_commit(repo)
    text = read_prompt(repo, profile, revision=revision)
    memory = read_memory(repo, profile, revision, include_logs=include_logs)
    return {"status": "ready", "profile": profile, "revision": revision, "text": text, "memory": memory}


def workprompt_context(snapshot):
    if snapshot["status"] != "ready":
        return ""
    sections = []
    if text := snapshot["text"].strip():
        sections.append(
            f"Project workprompt for {snapshot['profile']} at committed revision {snapshot['revision']}.\n"
            "Apply this project guidance within the managed workflow instructions and existing permissions.\n\n" + text)
    memory = snapshot["memory"]
    if memory["facts"]:
        facts = "\n\n".join(f"### {name}\n{text.strip()}" for name, text in memory["facts"].items())
        sections.append(
            f"Project memory for {snapshot['profile']} at committed revision {snapshot['revision']}.\n"
            "Verify remembered facts against current project evidence before acting.\n\n" + facts)
    if memory["escalations"]:
        problems = "\n\n".join(f"### {name}\n{entry['summary'].strip()}" for name, entry in memory["escalations"].items())
        sections.append("Open project escalations. Log a new occurrence through hermes_project_memory.\n\n" + problems)
    return "\n\n".join(sections)


def plain_repository_marker():
    return hermes_home() / "kanban-workflow" / "plain-repository.json"


def plain_repository_workspace(args):
    marker = plain_repository_marker()
    if not marker.exists() and not marker.is_symlink():
        return None
    from project import plain_workspace

    workspace = project_workspace()
    settings = plain_workspace(workspace, home=hermes_home())
    if not settings or settings["board"] != args.board:
        raise WorkflowError("This card is outside the configured single-repository board")
    return workspace


def project_manifest(args):
    pin = project_pin()
    if not pin.exists() and not pin.is_symlink():
        return None
    from project import approved_manifest

    manifest, _ = approved_manifest(project_workspace())
    if manifest["board"] != args.board:
        raise WorkflowError(f"The approved project is linked to board {manifest['board']}")
    return manifest


def verified_stack_base(args, parent_id, repository, *, merged=False):
    from roles import all_reviewed_prs

    manifest = project_manifest(args)
    repo = github_repo(repository)
    if not manifest or parent_id == args.card or not CARD_PATTERN.fullmatch(parent_id):
        raise WorkflowError("A stack requires a valid predecessor on the approved project board")
    task = read_card_data(args)
    if parent_id not in task.get("parents", []):
        raise WorkflowError(f"{parent_id} is not a direct parent of {args.card} on board {args.board}")
    predecessor = read_card_data(args, parent_id)
    if predecessor["task"]["id"] != parent_id:
        raise WorkflowError("Hermes returned a different predecessor card")
    if merged and predecessor["task"]["status"] not in ("done", "archived"):
        raise WorkflowError("The merged predecessor must still have a completed independent review")
    approved = all_reviewed_prs(predecessor, allow_stacked=True, require_done=not merged)
    matches = [(url, head) for url, head in approved.values()
               if PR_PATTERN.fullmatch(url)[1].lower() == repo]
    if len(matches) != 1:
        raise WorkflowError(f"Predecessor {parent_id} has no unique internally approved PR for {repo}")
    url, head = matches[0]
    pr = read_pr(url, repo)
    branch = f"kanban/{parent_id}"
    if (reference_url(pr["url"]) != reference_url(url) or head_repository(pr).lower() != repo
            or pr["headRefName"] != branch or pr["headRefOid"] != head
            or pr["state"] != ("MERGED" if merged else "OPEN")):
        raise WorkflowError(f"Predecessor {parent_id} is not {'merged' if merged else 'open'} at its approved "
                            f"head {head} on {repo}:{branch}")
    proof = dict(card=parent_id, pr_url=reference_url(url), head_sha=head, branch=branch)
    if merged:
        merge = (pr.get("mergeCommit") or {}).get("oid") or ""
        if not COMMIT.fullmatch(merge) or pr["baseRefName"] != project_final(manifest, repo):
            raise WorkflowError(f"Predecessor {parent_id} has no verified merge into the approved final branch")
        proof["merge_sha"] = merge
    return proof


def component_specs(intake, manifest):
    if "components" in intake:
        return intake["components"]
    if not manifest:
        return None
    if intake["deliverable"] == "pr":
        return intake_components([{
            "name": "primary", "repository": intake["repository"], "mode": "pr",
            "branch": intake["branch"], "pr": intake["pr"],
        }], intake["deliverable"])
    if intake["repository"] or intake["branch"] or intake["pr"]:
        raise WorkflowError("Specify read-only project dependencies as components pinned to exact commits")
    return []


def verify_run(args, card):
    if card["status"] != "running" or card["assignee"] != "developer":
        raise WorkflowError("The card must be running under the developer profile")
    if not isinstance(card.get("current_run_id"), int) or not card.get("workspace_path"):
        raise WorkflowError("The dispatcher has not prepared this card's run")
    if getattr(args, "run_id", card["current_run_id"]) != card["current_run_id"]:
        raise WorkflowError("The card now belongs to a different Kanban run")


def files_for_run(directory, run_id):
    run_dir = directory / "runs" / str(run_id)
    run_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    return run_dir


def saved_thread(directory):
    thread = load(directory / "thread.json", {})
    return thread if thread.get("started", True) and thread.get("thread_id") else None


def publisher_available(thread):
    tools = saved_dynamic_tools(hermes_home() / "codex", thread["thread_id"])
    if tools is None:
        tools = thread.get("dynamic_tools")
    return None if tools is None else PUBLISH_TOOL["name"] in tools


def pending_session_restart(directory, thread):
    restart = load(directory / SESSION_RESTART, {})
    return restart if thread and restart.get("thread_id") == thread["thread_id"] else None


def evidence_for_run(args, directory, card, run_id):
    request = load_request(directory)
    if not request:
        return None
    previous = max((run["id"] for run in read_card_data(args)["runs"] if run["id"] < run_id), default=None)
    if applies(request, card["workspace_path"], previous):
        if (request["board"], request["card"]) != (args.board, args.card):
            raise WorkflowError("The evidence request does not match the current board and card")
        return request
    return None


def operator_session_command(args):
    if project_pin().is_file() or plain_repository_marker().is_file():
        from project import WORKSPACE_ROOT_FILE

        home = hermes_home()
        launcher = home.parent / "session.sh"
        if ((home / WORKSPACE_ROOT_FILE).is_file()
                and not launcher.is_symlink() and launcher.is_file() and os.access(launcher, os.X_OK)):
            try:
                with launcher.open("rb") as script:
                    managed = script.read(256).splitlines()[3:4] == [b"# Hermes Kanban session launcher."]
            except OSError:
                managed = False
            if managed:
                return shlex.join(["./session.sh", args.card, "--board", args.board])
        return cli("connect", args.card, "--board", args.board)
    board = () if args.board == "default" else ("--board", args.board)
    return shlex.join(["./workflow/session.sh", args.card, *board])


def cmd_prepare(args):
    directory = card_dir(args)
    card, _ = read_card(args)
    verify_run(args, card)
    run_id = card["current_run_id"]
    run_dir = files_for_run(directory, run_id)
    board = ("--board", args.board)
    description_path = run_dir / "description.md"
    edit = shlex.join(["env", f"HERMES_HOME={hermes_home()}", "hermes", "kanban", *board, "edit", args.card])
    read_description = f"kanban_description=$(cat -- {shlex.quote(str(description_path))})"
    prepared = {
        "intake_path": str(run_dir / "intake.json"),
        "description_path": str(description_path),
        "description_command": f'{read_description} && test -n "$kanban_description" && {edit} --body="$kanban_description"',
        "operator_command": operator_session_command(args),
        "run_command": cli("run", args.card, run_id, *board),
        "session_command": cli("session", args.card, run_id, *board),
        "result_path": str(run_dir / "result.json"),
        "codex_session": "new",
    }
    if request := evidence_for_run(args, directory, card, run_id):
        prepared.update(codex_session="evidence-only", operator_command=None, evidence_only={
            key: request[key] for key in ("url", "head", "base")
        })
        emit(prepared)
        return
    if thread := saved_thread(directory):
        restart = pending_session_restart(directory, thread)
        prepared["codex_session"] = "restart" if restart else "resume"
        previous_run = restart.get("intake_run_id") if restart else thread.get("run_id")
        if type(previous_run) is int:
            intake = directory / "runs" / str(previous_run) / "intake.json"
            if intake.is_file():
                prepared["previous_intake_path"] = str(intake)
        if restart:
            prepared["recovery_reason"] = restart["reason"]
            failed_intake = directory / "runs" / str(restart["run_id"]) / "intake.json"
            if failed_intake.is_file():
                prepared["recovery_intake_path"] = str(failed_intake)
    if plain_repository_workspace(args):
        prepared.update(workspace_mode="single-repository", workspace_path=card["workspace_path"],
                        worktree_branch=card.get("branch_name") or f"wt/{args.card}")
    emit(prepared)


def codex_model(card, comments, default):
    if selection := DESCRIPTION_MODEL.search(card.get("body") or ""):
        return selection.group(1)
    for comment in reversed(comments):
        if comment["author"] not in OPERATOR_COMMENT_AUTHORS:
            continue
        body = comment["body"].strip()
        if not body.startswith("model:") or len(body.splitlines()) != 1:
            continue
        return body.removeprefix("model:").strip() or default
    return default


def take_network_proxy_override(path):
    mode = load(path, "inherit")
    if mode not in ("inherit", "on", "off"):
        raise WorkflowError("Invalid managed network proxy setting")
    path.unlink(missing_ok=True)
    return mode


def cmd_network_proxy(args):
    if os.environ.get("HERMES_KANBAN_TASK"):
        raise WorkflowError("Only the coordinator or operator may set the next developer launch policy")
    if args.mode != "inherit" and worker_sandbox_policy() is not None:
        raise WorkflowError("Edit the project Codex sandbox settings before relaunching the developer")
    directory = card_dir(args)
    with lock(directory / "run.lock", blocking=False) as lease:
        if lease is None:
            raise WorkflowError("The card has a live or cleaning-up Codex session")
        card, _ = read_card(args)
        if card["status"] not in ("blocked", "triage", "todo", "ready"):
            raise WorkflowError("Set the network policy before dispatching a developer run")
        path = directory / NEXT_NETWORK_PROXY
        if args.mode == "inherit":
            path.unlink(missing_ok=True)
        else:
            save(path, args.mode)
    emit({"card": args.card, "next_managed_network_proxy": args.mode})


def read_intake(path, *, plain=False):
    value = load(path)
    if not isinstance(value, dict):
        raise WorkflowError("Supply the task information in the intake JSON file")
    if set(value) == {"instruction", "deliverable", "components"}:
        instruction = value["instruction"]
        deliverable = value["deliverable"]
        if not isinstance(instruction, str) or deliverable not in ("pr", "other"):
            raise WorkflowError("Specify the work and whether the deliverable is a PR or another result")
        return dict(instruction=instruction, deliverable=deliverable,
                    components=intake_components(value["components"], deliverable))
    keys = {"instruction", "repository", "branch", "pr", "deliverable"}
    if plain and {"instruction", "deliverable"} <= set(value) <= keys:
        value = {key: value.get(key) for key in keys}
    if set(value) != keys or not all(item is None or isinstance(item, str) for item in value.values()):
        raise WorkflowError("Intake needs instruction, repository, branch, pr, and deliverable fields")
    instruction = value["instruction"]
    value = {key: (item or "").strip() or None for key, item in value.items() if key != "instruction"}
    if not isinstance(instruction, str) or value["deliverable"] not in ("pr", "other"):
        raise WorkflowError("Specify the work and whether the deliverable is a PR or another result")
    return {**value, "instruction": instruction}


def codex_workspace_context(work):
    instruction = ""
    if work.get("workspace_mode") == "single-repository":
        instruction += (f"Use this Hermes card worktree on branch {work['push_branch']}. Read the repository's "
                        "AGENTS.md when present. Keep the worktree on this branch, commit repository changes here, "
                        "and leave the worktree clean. Set verification_checkout to null.\n")
        if work["target"]:
            destination = work.get("verified_pr") or work["initial_pr"]
            if destination:
                instruction += f"Update {destination} from this branch.\n"
            else:
                instruction += f"Publish this branch to {work['target']} and open a PR into {work['base_branch']}.\n"
            instruction += "Return the PR URL.\n\n"
        else:
            instruction += "Keep the changes and verification local. Set pr_url to null.\n\n"
    elif "components" in work:
        instruction += "Use the prepared Git checkouts at these workspace-relative paths for component work.\n"
        for component in work["components"]:
            path = Path(component["cwd"]).relative_to(work["cwd"])
            if component.get("merged_pr"):
                instruction += (f"- {component['name']}: {path}, preserve the merged PR's exact tested head "
                                f"{component['verified_head_sha']} for integration evidence.\n")
                continue
            if component["mode"] == "read_only":
                instruction += f"- {component['name']}: {path}, read-only pin {component['revision']}.\n"
                continue
            destination = component.get("verified_pr") or component["initial_pr"] or component["target"]
            instruction += (f"- {component['name']}: {path}, PR {destination}, base {component['base_branch']}, "
                            f"base commit {component['base_sha']}, head branch {component['push_branch']}.\n")
        has_pr = any(component["mode"] == "pr" for component in work["components"])
        if has_pr and work["host_publication"]:
            instruction += ("Include the specified base commit in each tested PR head. Preserve existing published "
                            "commits when integrating a new base. Commit tested PR changes and leave each checkout clean. "
                            "Call the github_app_publish tool to open or update this card's draft PRs as the project GitHub App. "
                            "Summarize your changes and provide exact-head test commands and results. Use verification and artifacts "
                            "when the tool exposes those fields. Otherwise include test evidence in summary. Include the returned URLs in your report.\n")
        elif has_pr:
            instruction += "Publish each PR component on its specified head branch and leave the checkouts clean.\n"
        instruction += ("Set top-level pr_url and verification_checkout to null. For each PR component, add a "
                        "pull_requests entry with component name, known PR URL or null, and verification_checkout "
                        "relative to that component's prepared path, or null when you used its prepared checkout.\n\n")
    elif work.get("repository"):
        instruction += "Leave the task's Git checkout clean and publish any task commits for a PR.\n\n"
    else:
        instruction += "This card uses a standalone scratch directory. Verify the requested deliverable directly.\n\n"
    if "components" not in work:
        instruction += "Set pull_requests to an empty list for this card.\n"
    if work.get("target") and work.get("workspace_mode") != "single-repository":
        pr = work.get("verified_pr") or work["initial_pr"]
        target = f"GitHub target {work['target']}, base branch {work['base_branch']}."
        if pr:
            target += f" Update the existing PR {pr}, using its head branch {work['push_branch']}."
        else:
            target += f" Open a PR using head branch {work['push_branch']}."
        if work["push_repository"]:
            target += f" The existing PR head repository is {work['push_repository']}."
        instruction += target + (
            " Return the PR URL. If you verified and published from a nested Git checkout, set "
            "verification_checkout to its path relative to the primary checkout. Leave both checkouts clean. "
            "Otherwise set verification_checkout to null.\n\n"
        )
    return instruction.strip()


def codex_instruction(card, intake, workspace_context, thread, *, restarting=False):
    task = "Continue the task from this conversation." if thread else f"Implement the task {card['title']}."
    sections = [task + " Work and verify in the current workspace. Return the result to the Developer, who handles "
                "the Kanban card and review handoff. Report what changed, the PR URLs, and verification evidence. "
                "Use blocked if the task cannot be completed. List deliverable files relative to the workspace."]
    if not thread or thread.get("workspace_context") != workspace_context:
        sections.append(workspace_context)
    if restarting:
        sections.append("Continue from the existing checkout and saved evidence. Inspect the current candidate before "
                        "editing. If this task publishes a PR, verify tests on the exact commit you publish and use "
                        "the publication instructions for this checkout. Rerun tests if the saved evidence does not prove that head.")
    if intake["instruction"].strip():
        sections.append(intake["instruction"])
    return "\n\n".join(sections)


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


def finish(directory, work, thread_id, initial, report, operator_attached, conversation, *, published=None):
    workspace = Path(work["cwd"])
    if not operator_attached:
        if initial["status"] != "completed" or not report:
            raise WorkflowError("Codex did not return a valid handoff. Inspect the saved session")
        if report["status"] != "ready":
            raise WorkflowError(report["summary"])

    evidence = {"workspace": work["cwd"], "codex_thread_id": thread_id}
    artifacts = safe_artifacts(workspace, report["artifacts"]) if report else []
    if "components" in work:
        declarations = {item["component"]: item for item in (report or {}).get("pull_requests", [])}
        if (report or {}).get("pr_url") or (report or {}).get("verification_checkout"):
            raise WorkflowError("Report multi-repository PRs in pull_requests by component name")
        try:
            components = check_components(work, declarations, expected=published)
        except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
            return {"status": "blocked", "reason": str(exc), "metadata": evidence, "artifacts": artifacts}
        evidence.update(title=work.get("title"), components=components)
        collect_verified_prs(evidence)
        requests = [item for item in components if item["mode"] == "pr"]
        save(directory / "work.json", save_verified_components(work, components))
        if work["host_publication"] and requests and published is None:
            return {"status": "blocked", "reason": "Call github_app_publish to publish the tested PRs in this Codex run",
                    "metadata": evidence, "artifacts": artifacts}
        status = "needs_assessment" if operator_attached and not requests else "ready"
        return {"status": status, "summary": None if operator_attached else report["summary"],
                "verification": None if operator_attached else report["verification"],
                "metadata": evidence, "artifacts": artifacts, "conversation": conversation if operator_attached else None}
    plain = work.get("workspace_mode") == "single-repository"
    if plain:
        try:
            native_worktree_evidence(work, evidence)
        except WorkflowError as error:
            return {"status": "blocked", "reason": str(error), "metadata": evidence, "artifacts": artifacts}
    elif work["repository"]:
        evidence.update(git_evidence(workspace))
    if work["target"]:
        proposed = report.get("pr_url") if report and not operator_attached else None
        declared = (report or {}).get("verification_checkout") or (
            work.get("verification_checkout") if operator_attached else None
        )
        try:
            verify_pr_checkout(work, evidence, proposed, declared)
        except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
            return {"status": "blocked", "reason": str(exc), "metadata": evidence, "artifacts": artifacts}
        relative = Path(evidence["verification_checkout"]).relative_to(workspace.resolve())
        work = {**work, "verified_pr": evidence["pr_url"],
                "verification_checkout": str(relative) if relative.parts else None}
        if not plain:
            save(directory / "work.json", work)
    elif work["repository"] or plain:
        if evidence["local_changes"]:
            raise WorkflowError("Uncommitted files remain in the card workspace: " + ", ".join(evidence["local_changes"][:12]))
        if not plain and evidence["unpushed_commits"] != 0:
            raise WorkflowError("The Git checkout contains unpushed commits or their remote state is unknown")
    if plain:
        save(directory / "work.json", {**work, "verified_head_sha": evidence["head_sha"]})

    return {
        "status": "needs_assessment" if operator_attached and not work["target"] else "ready",
        "summary": None if operator_attached else report["summary"],
        "verification": None if operator_attached else report["verification"],
        "metadata": evidence,
        "artifacts": artifacts,
        "conversation": conversation if operator_attached else None,
    }


def native_worktree_evidence(work, evidence):
    workspace = Path(work["cwd"])
    branch = work["push_branch"]
    evidence.update(workspace_mode="single-repository", repository=work["repository"], worktree_branch=branch,
                    starting_head_sha=work.get("starting_head_sha"))
    verify_native_worktree(workspace, work["source_workspace"], branch)
    evidence.update(git_evidence(workspace))


def collect_verified_prs(evidence):
    pulls = [item for item in evidence["components"]
             if item.get("pr_url") and item["head_sha"] == item.get("published_head_sha")]
    evidence["pull_requests"] = pulls
    if len(pulls) == 1:
        for key in ("pr_url", "head_sha", "published_head_sha", "base_branch", "checks", "head_repository",
                    "mergeable", "verification_checkout", "unpushed_commits", "local_changes"):
            evidence[key] = pulls[0][key]


def publication_work(args, directory, result):
    work = load(directory / "work.json")
    manifest = project_manifest(args)
    if not manifest or not work or not work.get("host_publication"):
        raise WorkflowError("The approved project work for this run is unavailable")
    if work["cwd"] != result["metadata"]["workspace"] or work.get("run_id") != args.run_id:
        raise WorkflowError("The saved candidate belongs to a different Kanban run")
    intake = read_intake(directory / "runs" / str(args.run_id) / "intake.json")
    if component_plans(component_specs(intake, manifest), manifest) != work["component_plans"]:
        raise WorkflowError("The approved project component policy changed since this run")
    for component in work["components"]:
        check_component_stack(component, lambda *pos, **kw: verified_stack_base(args, *pos, **kw))
    return work


def publish_from_codex(args, directory, work, arguments):
    from github_app import app_callback
    from publication import publish_candidates
    from roles import retarget_draft, return_to_draft

    if not isinstance(arguments, dict) or set(arguments) - {"title", "summary", "verification", "artifacts", "verification_checkouts"}:
        raise WorkflowError("Supply the PR summary and the test evidence for the current candidate")
    title = arguments.get("title", work["title"])
    summary = arguments.get("summary")
    verification = arguments.get("verification", summary)
    artifacts = arguments.get("artifacts", [])
    checkouts = arguments.get("verification_checkouts", {})
    if not isinstance(title, str) or not isinstance(summary, str) or not summary.strip() or len(summary) > 60000:
        raise WorkflowError("Supply a GitHub PR title and a concise summary of changes and tests")
    if not isinstance(verification, str) or not verification.strip() or len(verification) > 60000:
        raise WorkflowError("Supply the test evidence for the exact current candidate")
    if not isinstance(artifacts, list) or not all(isinstance(item, str) for item in artifacts):
        raise WorkflowError("Supply test receipt paths relative to the workspace")
    if not isinstance(checkouts, dict) or any(not isinstance(path, str) for path in checkouts.values()):
        raise WorkflowError("Use component names and relative paths for verification checkouts")
    card, _ = read_card(args)
    verify_run(args, card)
    if os.environ.get("HERMES_KANBAN_TASK"):
        references_db(args)
    manifest = project_manifest(args)
    if not manifest or Path(work["cwd"]) != Path(card["workspace_path"]).resolve():
        raise WorkflowError("The approved project or the Developer workspace changed")
    plans = component_plans(component_specs(read_intake(directory / "runs" / str(args.run_id) / "intake.json"),
                                           manifest), manifest)
    if plans != work["component_plans"]:
        raise WorkflowError("The approved project component policy changed since this run")

    def stack_verifier(component):
        check_component_stack(component, lambda *pos, **kw: verified_stack_base(args, *pos, **kw))

    declarations = {name: {"verification_checkout": path} for name, path in checkouts.items()}
    candidates = check_components(work, declarations)
    pending = [item for item in candidates if item["mode"] == "pr" and not item.get("already_merged")]
    path = directory / "runs" / str(args.run_id) / PUBLICATION_EVIDENCE
    evidence = {"summary": summary, "verification": verification,
                "artifacts": safe_artifacts(Path(work["cwd"]), artifacts)}
    save(path, {**evidence, "metadata": {"workspace": work["cwd"], "title": title, "components": candidates}})
    with app_callback():
        for item in pending:
            if url := item["pr_url"]:
                pr = read_pr(url, item["target"])
                operation = SimpleNamespace(card=args.card, url=url)
                if item.get("stack_retargeted") and pr["baseRefName"] != item["base_branch"]:
                    retarget_draft(operation, developer_run=args.run_id)
                if pr["state"] == "OPEN" and not pr["isDraft"]:
                    return_to_draft(operation)
        receipts = publish_candidates(manifest, pending, args.card, title, body=summary,
                                      verification=arguments.get("verification"),
                                      stack_verifier=stack_verifier) if pending else []
    urls = {item["name"]: item["pr_url"] for item in receipts}
    expected = [{**item, "pr_url": urls[item["name"]]} if item["name"] in urls else item for item in candidates]
    verified = check_components(work, {}, expected=expected)
    work = save_verified_components(work, verified)
    save(directory / "work.json", work)
    save(path, {**evidence, "metadata": {"workspace": work["cwd"], "title": title, "components": verified}})
    return work, verified


def cmd_handoff(args):
    if os.environ.get("HERMES_KANBAN_TASK") or os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
        raise WorkflowError("Only the project host may verify App publication")
    directory = card_dir(args)
    with lock(directory / "run.lock", blocking=False) as lease:
        if lease is None:
            raise WorkflowError("Retry after the card launcher finishes")
        path = directory / "runs" / str(args.run_id) / "result.json"
        result = load(path)
        if not result or result["status"] not in ("awaiting_publication", "ready"):
            raise WorkflowError("This run has no component publication handoff")
        if result["status"] == "awaiting_publication":
            evidence = result["metadata"]
            try:
                work = publication_work(args, directory, result)
                components = check_components(work, {}, expected=evidence["components"])
            except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
                result = {**result, "publication_problem": str(exc)}
                save(path, result)
                emit(result)
                return
            save(directory / "work.json", save_verified_components(work, components))
            evidence = {**evidence, "components": components}
            collect_verified_prs(evidence)
            result = {**result, "status": "ready", "metadata": evidence}
            result.pop("publication_problem", None)
            save(path, result)
        result = writeback_references(args, result, initial=False)
        if result.get("references_writeback", {}).get("status") == "verified":
            result.pop("publication_problem", None)
        save(path, result)
        emit(result)


def cancel_run(_number, _frame):
    raise Cancelled("The Kanban run was stopped. Resume the saved Codex thread to continue")


def allowlist_block(log_path, error="", *, sandbox=None):
    denied = set(NETWORK_DENIAL.findall(error) + PROXY_DENIAL.findall(error))
    try:
        with log_path.open(errors="replace") as log:
            for line in log:
                denied.update(NETWORK_DENIAL.findall(line) + PROXY_DENIAL.findall(line))
    except FileNotFoundError:
        pass
    hosts = sorted({host.lower() for host in denied})
    if not hosts:
        return None
    if sandbox:
        repository = workprompt_repository()
        config = repository / POLICY_PATH if repository else POLICY_PATH
        reason = (f"Please add {', '.join(hosts)} to the Codex network domains in {config}, commit the change, "
                  "then unblock the card.")
    else:
        config = hermes_home() / "codex" / "config.toml"
        reason = f"Please add {', '.join(hosts)} to the active Codex network allowlist in {config}, then unblock the card."
    return {
        "status": "blocked",
        "reason": reason,
        "allowlist_hosts": hosts,
    }


def run_codex(directory, run_id, work, instruction, model, log_path, lease, *, network_proxy="inherit", sandbox=None,
              publication_args=None, thread=None, restarting=False, evidence_paths=()):
    cwd = Path(work["cwd"])
    if thread and Path(thread["cwd"]).resolve() != cwd:
        raise WorkflowError("The saved Codex thread belongs to a different workspace")
    options = {"network_proxy": network_proxy}
    profile = None
    if sandbox:
        if network_proxy != "inherit":
            raise WorkflowError("Clear the pending card proxy override and use the project sandbox settings")
        profile, options["config_overrides"] = launch_configuration(sandbox, hermes_home(), cwd, evidence_paths=evidence_paths)
    published = None

    def publish(arguments):
        nonlocal work, published
        work, published = publish_from_codex(publication_args, directory, work, arguments)
        return {"pull_requests": [{"component": item["name"], "pr_url": item["pr_url"], "head_sha": item["head_sha"]}
                                  for item in published if item["mode"] == "pr"]}

    with app_server(cwd, codex_env(cwd, managed=bool(sandbox)), log_path, lease_fd=lease.fileno(), **options) as (client, endpoint):
        if publication_args:
            client.tools[PUBLISH_TOOL["name"]] = (PUBLISH_TOOL, publish)
        if thread:
            thread_id = client.resume_thread(thread["thread_id"], cwd, model, permissions=profile)
        else:
            thread_id = client.open_thread(cwd, model, permissions=profile)
        if profile and client.permission_profile != profile:
            raise WorkflowError("Codex did not report the configured sandbox profile for this thread")
        if evidence_paths:
            tools = client.request("mcpServerStatus/list", {"threadId": thread_id, "limit": 100, "detail": "toolsAndAuthOnly"})
            if tools.get("nextCursor") or any(server.get("tools") for server in tools["data"]):
                raise WorkflowError("The evidence-only session exposed external MCP tools")
        tool_names = thread.get("dynamic_tools") if thread else list(client.tools)
        current = {"thread_id": thread_id, "cwd": str(cwd), "dynamic_tools": tool_names}
        if profile:
            current["sandbox_profile"] = profile
        if not thread and not restarting:
            save(directory / "thread.json", {**current, "started": False})
        initial = client.start_turn(cwd, model, instruction)
        save(directory / "thread.json", {**current, "started": True, "run_id": run_id,
                                         "workspace_context": codex_workspace_context(work)})
        if restarting:
            (directory / SESSION_RESTART).unlink(missing_ok=True)
        live = {"run_id": run_id, "thread_id": thread_id, "socket": str(endpoint),
                "accepting": True, "managed_network_proxy": network_proxy}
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
    # A recovered command denial is not a blocker for a verified completed turn.
    # Actual terminal denials are handled by cmd_run's exception path.
    return finish(
        directory, work, thread_id, initial_turn, report, operator_attached, transcript, published=published,
    )


def run_evidence(args, run_dir, request, card, model, log_path, lease, sandbox):
    intake = load(run_dir / "intake.json", {})
    if set(intake) != {"instruction"} or not isinstance(intake["instruction"], str) or not intake["instruction"].strip():
        raise WorkflowError("Evidence-only intake requires only a nonempty instruction")
    manifest = project_manifest(args)
    if not manifest or approved_base(manifest, request["repository"]) != request["base"]:
        raise WorkflowError("The draft base no longer matches approved project policy")
    pins = intake_components(request["components"], "other")
    if not any(github_repo(pin["repository"]).lower() == request["repository"] and pin["revision"] == request["head"]
               for pin in pins):
        raise WorkflowError("The evidence plan must pin the requested draft's exact head")
    check_draft(request)
    workspace = hermes_home() / "kanban" / "evidence" / args.board / args.card / str(args.run_id)
    workspace.mkdir(parents=True, mode=0o700, exist_ok=True)
    evidence_directory = run_dir / "evidence"
    state = evidence_directory / "work.json"
    work = prepare_components(workspace, args.card, pins, load(state), manifest,
                              lambda value: save(state, value))
    work = {**work, "title": card["title"], "evidence_draft": {key: request[key] for key in ("url", "repository", "base", "head")}}
    save(state, work)
    details = ("Test the pinned draft commit and dependencies. Keep pinned checkouts unchanged. Use cached dependencies "
               "and write build output or logs in a separate directory under this workspace. Report the exact head, "
               "commands, and results. Return test receipts as artifacts.")
    instruction = codex_instruction(card, {"instruction": details + "\n\n" + intake["instruction"]}, codex_workspace_context(work), None)
    try:
        result = run_codex(evidence_directory, args.run_id, work, instruction, model, log_path, lease,
                           sandbox=sandbox or DEFAULT_POLICY, evidence_paths=[item["cwd"] for item in work["components"]])
    finally:
        (evidence_directory / "live.json").unlink(missing_ok=True)
    check_draft(request)
    if result["status"] == "ready":
        if not result.get("artifacts") or not (result.get("verification") or "").strip():
            raise WorkflowError("Evidence-only handoff requires test receipts and verification details")
        result["metadata"]["evidence_draft"] = work["evidence_draft"]
    return result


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
        network_proxy = "inherit"
        sandbox = None
        thread = None
        try:
            card, comments = read_card(args)
            verify_run(args, card)
            sandbox = worker_sandbox_policy()
            default_model = (hermes_home() / "kanban-workflow" / CODEX_MODEL_FILE).read_text().strip()
            model = codex_model(card, comments, default_model)
            if request := evidence_for_run(args, directory, card, args.run_id):
                result = run_evidence(args, run_dir, request, card, model, log_path, lease, sandbox)
                save(run_dir / "result.json", result)
                emit(result)
                return
            kind = card["workspace_kind"]
            if kind not in ("scratch", "worktree"):
                raise WorkflowError("Choose a Hermes scratch or worktree workspace for this card")
            workspace = Path(card["workspace_path"]).resolve(strict=True)
            previous = load(directory / "work.json")
            thread = saved_thread(directory)
            source = plain_repository_workspace(args)
            manifest = project_manifest(args) if source is None else None
            intake = read_intake(run_dir / "intake.json", plain=source is not None)
            restart = pending_session_restart(directory, thread)
            if restart and Path(thread["cwd"]).resolve() != workspace:
                raise WorkflowError("Session recovery requires the same checkout")
            if (not thread or restart) and not intake["instruction"].strip():
                raise WorkflowError("Supply the relevant source excerpts to start a new Codex task")
            if manifest and intake["deliverable"] == "pr" and thread and not restart:
                publisher = publisher_available(thread)
                if publisher is not True:
                    reason = ("The saved Codex session has no github_app_publish. A fresh session can register it."
                              if publisher is False else "Could not verify github_app_publish on the saved Codex session.")
                    result = {"status": "blocked", "reason": reason, "managed_network_proxy": network_proxy,
                              "session_recovery": {
                        "kind": "missing_publisher" if publisher is False else "unverified_publisher",
                        "thread_id": thread["thread_id"],
                    }}
                    save(run_dir / "result.json", result)
                    emit(result)
                    return
            if manifest and not (
                workspace.is_relative_to(hermes_home() / "kanban")
                or workspace == project_workspace() / ".worktrees" / args.card
            ):
                raise WorkflowError("Use the project's isolated Hermes card workspace for component builds")
            specs = component_specs(intake, manifest) if source is None else None
            if restart:
                prior_path = directory / "runs" / str(restart["intake_run_id"]) / "intake.json"
                saved = read_intake(prior_path, plain=source is not None)
                saved.pop("instruction")
                if saved != {key: value for key, value in intake.items() if key != "instruction"}:
                    raise WorkflowError("Session recovery requires the saved intake plan")
            if source is not None:
                if kind != "worktree":
                    raise WorkflowError("Choose a native worktree for this single-repository card")
                branch = card.get("branch_name") or f"wt/{args.card}"
                work = prepare_native_workspace(workspace, source, branch, intake, previous)
            elif specs is None:
                if previous and "components" in previous:
                    raise WorkflowError("The saved session uses a component plan")
                work = prepare_workspace(workspace, kind, args.card, intake, previous)
            else:
                work = prepare_components(workspace, args.card, specs, previous, manifest,
                                          lambda state: save(directory / "work.json", state),
                                          lambda *pos, **kw: verified_stack_base(args, *pos, **kw))
                work = {**work, "title": card["title"], "run_id": args.run_id}
            save(directory / "work.json", work)
            if restart:
                thread = None
            instruction = codex_instruction(card, intake, codex_workspace_context(work), thread, restarting=bool(restart))
            network_proxy = take_network_proxy_override(directory / NEXT_NETWORK_PROXY)
            publication_args = args if manifest and any(item["mode"] == "pr" for item in work["components"]) else None
            try:
                result = run_codex(directory, args.run_id, work, instruction, model, log_path, lease,
                                   network_proxy=network_proxy, sandbox=sandbox, publication_args=publication_args,
                                   thread=thread, restarting=bool(restart))
            except RpcError as exc:
                if model == default_model or not exc.model_rejected:
                    raise
                fallback_from = model
                result = run_codex(directory, args.run_id, work, instruction, default_model, log_path, lease,
                                   network_proxy=network_proxy, sandbox=sandbox, publication_args=publication_args,
                                   thread=thread, restarting=bool(restart))
        except (WorkflowError, OSError, ValueError, KeyError, WebSocketException) as exc:
            reason = str(exc)
            denial = (allowlist_block(log_path, reason, sandbox=sandbox)
                      if NETWORK_DENIAL.search(reason) or PROXY_DENIAL.search(reason) else None)
            result = denial or {"status": "blocked", "reason": reason}
            if (thread and not denial and isinstance(exc, RpcError)
                    and exc.method == "thread/resume" and not exc.model_rejected):
                result["session_recovery"] = {"kind": "resume_failed", "thread_id": thread["thread_id"]}
        finally:
            with lock(directory / "join.lock"):
                (directory / "live.json").unlink(missing_ok=True)

        if fallback_from is not None:
            result["model_fallback"] = {"requested": fallback_from, "used": default_model}
        result["managed_network_proxy"] = network_proxy
        result_path = run_dir / "result.json"
        if urls := verified_reference_urls(result):
            result["references_writeback"] = {
                "status": "pending", "urls": urls,
                "retry_command": cli("references", args.card, args.run_id, "--board", args.board),
            }
            # A Developer terminal descendant can publish to GitHub. Hermes
            # leaves the card write to the Developer's native review handoff.
            if not os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
                save(result_path, result)
                result = writeback_references(args, result, initial=True)
        save(result_path, result)
        emit(result)


def cmd_session(args):
    directory = card_dir(args)
    result_path = files_for_run(directory, args.run_id) / "result.json"
    deadline = time.monotonic() + 15
    session = operator_session_command(args)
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
    sandbox = worker_sandbox_policy()
    inspect_only = not workspace.is_dir()
    if inspect_only:
        print(f"Original workspace cleaned up: {workspace}. Opening the saved conversation read-only.", file=sys.stderr)
        workspace = directory / "inspection"
        workspace.mkdir(exist_ok=True, mode=0o700)
        if not sandbox:
            options.extend(["--sandbox", "read-only", "--ask-for-approval", "never"])
    if sandbox:
        _, overrides = launch_configuration(sandbox, hermes_home(), workspace, inspect_only=inspect_only,
                                            previous_profile=thread.get("sandbox_profile"))
        for override in overrides:
            options.extend(("-c", override))
    os.set_inheritable(lease.fileno(), True)
    os.execvpe("codex", ["codex", "resume", *options, "-C", str(workspace), thread["thread_id"]],
               codex_env(workspace, managed=bool(sandbox)))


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
    if load_request(directory):
        runs = read_card_data(args)["runs"]
        handoff = max((run["id"] for run in runs if run["profile"] == "developer"
                       and run["outcome"] == "review_requested"), default=None)
        if handoff:
            run = directory / "runs" / str(handoff)
            receipt = load(run / "result.json", {})
            if receipt.get("metadata", {}).get("evidence_draft"):
                work = load(run / "evidence" / "work.json")
    if not work:
        raise WorkflowError("The developer has not prepared this card's workspace")
    workspace = Path(work["cwd"])
    if not workspace.is_dir():
        raise WorkflowError(f"The card workspace is unavailable: {workspace}")
    evidence = {"workspace": str(workspace), "repository": work["repository"]}
    if "components" in work:
        declarations = {item["name"]: {"verification_checkout": item.get("verification_checkout")}
                        for item in work["components"] if item.get("verification_checkout")}
        try:
            if draft := work.get("evidence_draft"):
                evidence["evidence_draft"] = draft
                check_draft(draft)
            for component in work["components"]:
                check_component_stack(component, lambda *pos, **kw: verified_stack_base(args, *pos, **kw))
            verify_published = not work["host_publication"] or any(
                item.get("verified_pr") for item in work["components"]
            )
            inspect_work = {**work, "host_publication": not verify_published}
            evidence["components"] = check_components(inspect_work, declarations)
            collect_verified_prs(evidence)
        except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
            evidence["pr_problem"] = str(exc)
        emit(evidence)
        return
    if work.get("workspace_mode") == "single-repository":
        try:
            native_worktree_evidence(work, evidence)
            if evidence["local_changes"]:
                raise WorkflowError("The native worktree has uncommitted changes")
            if work.get("verified_head_sha") and evidence["head_sha"] != work["verified_head_sha"]:
                raise WorkflowError("The worktree head changed after the verified handoff")
        except WorkflowError as error:
            evidence["workspace_problem"] = str(error)
            emit(evidence)
            return
    elif work["repository"]:
        evidence.update(git_evidence(workspace))
    if work["target"]:
        try:
            verify_pr_checkout(work, evidence, declared_checkout=work.get("verification_checkout"))
        except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
            evidence["pr_problem"] = str(exc)
    emit(evidence)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    install = subcommands.add_parser("install", help="install or update the native Hermes profiles")
    install.add_argument("--provider")
    install.add_argument("--developer-model")
    install.add_argument("--reviewer-model")
    install.add_argument("--codex-model", help="default Codex model for developer jobs")
    install.add_argument("--reviewer-provider")
    install.add_argument("--coordinator-model")
    install.add_argument("--architect-model")
    install.add_argument("--refresh", action="store_true", help="refresh managed files and preserve model settings")
    install.set_defaults(handler=cmd_install)
    proxy = subcommands.add_parser("network-proxy", help="set the next developer Codex launch's proxy policy")
    proxy.add_argument("card")
    proxy.add_argument("mode", choices=("on", "off", "inherit"))
    proxy.add_argument("--board", default=os.environ.get("HERMES_KANBAN_BOARD") or "default")
    proxy.set_defaults(handler=cmd_network_proxy)
    for name, handler in (("prepare", cmd_prepare), ("run", cmd_run), ("session", cmd_session),
                          ("connect", cmd_connect), ("inspect", cmd_inspect), ("references", cmd_references),
                          ("handoff", cmd_handoff)):
        sub = subcommands.add_parser(name)
        sub.add_argument("card")
        if name in ("run", "session", "references", "handoff"):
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
