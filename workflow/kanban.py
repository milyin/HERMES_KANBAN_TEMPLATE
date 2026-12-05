#!/usr/bin/env python3
"""Install the workflow and verify Hermes Kanban card handoffs."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import sys
import tempfile

from websockets.exceptions import WebSocketException

from codex_session import WorkflowError
from components import (COMMIT, check_component_stack, check_components, component_plans, intake_components,
                        project_final, save_verified_components)
from evidence_only import check_draft, load_request
from references import add_references, reference_url, write_references
from repository import (PR_PATTERN, command, git_evidence, github_repo, head_repository, pr_evidence, read_pr,
                        verify_native_worktree, verify_pr_checkout)


SOURCE = Path(__file__).resolve().parent
CODEX_MODEL_FILE = "default-codex-model"
SESSION_RESTART = "session-restart.json"
PUBLICATION_EVIDENCE = "publication-evidence.json"
CARD_PATTERN = re.compile(r"t_[0-9a-f]+")
BOARD_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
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
        from project_policy import read_yaml
        from runtime_packages import ROLES, SKILL_ROOTS, deploy, prepare, write_atomic
    finally:
        sys.path.pop(0)
    packages = prepare(SOURCE.parent, home)
    destination = home / "kanban-workflow"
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
        write_atomic(directory / "SOUL.md", (SOURCE / f"{profile}.md").read_bytes(), 0o600)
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
        skill = SKILL_ROOTS[profile]
        if (skill / "SKILL.md").as_posix() in packages.sources and not managed_skill_locked(profile_home, skill.name):
            needs_lock.append((profile, profile_home, skill.name))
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
            # Present these tools directly to the profile.
            command([*profile_config, "tools.tool_search.enabled", "off"], env=env)
            settings = read_yaml(profile_home / "config.yaml") or {}
            platforms = settings.get("platform_toolsets") or {}
            defaults = ["hermes_workprompt", "hermes_kanban_memory"]
            native = ["kanban", "terminal", "file"]
            if profile == "coordinator":
                native.append("hermes_kanban_delivery")
            for platform in ("cli", "local", "cron"):
                current = platforms.get(platform)
                existing = defaults if current is None else current
                enabled = list(dict.fromkeys([
                    *(name for name in existing if name not in {"hermes_kanban_role", "hermes_kanban_planning"}),
                    *native,
                ]))
                if enabled != current:
                    command([*profile_config, f"platform_toolsets.{platform}", json.dumps(enabled)], env=env)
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


def saved_thread(directory):
    thread = load(directory / "thread.json", {})
    return thread if thread.get("started", True) and thread.get("thread_id") else None


def pending_session_restart(directory, thread):
    restart = load(directory / SESSION_RESTART, {})
    return restart if thread and restart.get("thread_id") == thread["thread_id"] else None


def read_intake(path):
    return validate_intake(load(path))


def validate_intake(value):
    if not isinstance(value, dict) or not isinstance(value.get("instruction"), str):
        raise WorkflowError("Supply an instruction string in the input JSON")
    instruction = value["instruction"]
    deliverable = value.get("deliverable")
    if isinstance(deliverable, str):
        deliverable = deliverable.strip()
    if "deliverable" in value and deliverable not in ("pr", "other"):
        raise WorkflowError("Use pr or other for the deliverable")

    if "components" in value:
        if value.keys() - {"instruction", "deliverable", "components"}:
            raise WorkflowError("Specify repository and PR details in the component entries")
        components = intake_components(value["components"], deliverable)
        deliverable = "pr" if any(item["mode"] == "pr" for item in components) else "other"
        return dict(instruction=instruction, deliverable=deliverable, components=components)

    checkout_fields = {"repository", "branch", "pr"}
    if value.keys() - checkout_fields - {"instruction", "deliverable"}:
        raise WorkflowError("Use repository, branch, or pr to specify checkout details")
    checkout = {key: value.get(key) for key in checkout_fields}
    if not all(item is None or isinstance(item, str) for item in checkout.values()):
        raise WorkflowError("Checkout details must be strings or null")
    checkout = {key: (item or "").strip() or None for key, item in checkout.items()}
    deliverable = deliverable or ("pr" if checkout["pr"] else "other")
    return dict(instruction=instruction, deliverable=deliverable, **checkout)


def native_worktree_evidence(work, evidence):
    workspace = Path(work["cwd"])
    branch = work["push_branch"]
    evidence.update(workspace_mode="single-repository", repository=work["repository"], worktree_branch=branch,
                    starting_head_sha=work.get("starting_head_sha"))
    verify_native_worktree(workspace, work["source_workspace"], branch)
    evidence.update(git_evidence(workspace))


def reported_pr_evidence(args, work, urls, *, reviewing=False, native_head=None):
    previous = {reference_url(item["pr_url"]): item for item in work["reported_prs"]}
    native = work.get("workspace_mode") == "single-repository"
    native_repo = None
    if native and work["repository"]:
        try:
            native_repo = github_repo(work["repository"])
        except WorkflowError:
            pass
    project_bases = work.get("project_pr_bases")
    allowed = work.get("allowed_pr_repositories")
    pulls = []
    for url in dict.fromkeys(reference_url(link) for link in urls):
        repository = PR_PATTERN.fullmatch(url)[1]
        if native and repository != native_repo:
            raise WorkflowError(f"{url} belongs to a different repository from the Hermes card worktree")
        if allowed is not None and repository not in allowed:
            raise WorkflowError(f"{repository} is outside the configured GitHub App repositories")
        if project_bases is not None and repository not in project_bases:
            raise WorkflowError(f"{repository} is outside the project's approved PR repositories")

        pr = read_pr(url, repository)
        head = pr["headRefOid"]
        saved = previous.get(url, {})
        merged = pr["state"] == "MERGED" and saved.get("head_sha") == head
        if reference_url(pr["url"]) != url or not COMMIT.fullmatch(head or "") or (pr["state"] != "OPEN" and not merged):
            raise WorkflowError(f"{url} must be open or merged at its previously verified head")
        if reviewing and (head != saved["head_sha"] or pr["baseRefName"] != saved["base_branch"]):
            raise WorkflowError(f"The published head or base changed after handoff for {url}")

        evidence = pr_evidence(pr)
        if native:
            if head_repository(pr).lower() != repository or pr["headRefName"] != work["push_branch"]:
                raise WorkflowError(f"{url} must use the Hermes worktree branch {work['push_branch']}")
            if native_head != head:
                raise WorkflowError(f"Published PR head {head} differs from the Hermes worktree at {native_head}")
            evidence["verification_checkout"] = work["cwd"]
        if project_bases is not None:
            base = pr["baseRefName"]
            branch = f"kanban/{args.card}"
            if pr["headRefName"] != branch or head_repository(pr).lower() != repository:
                raise WorkflowError(f"{url} must use the project card branch {branch} in {repository}")
            required_head = None
            if base not in project_bases[repository]:
                parent = base.removeprefix("kanban/")
                if not base.startswith("kanban/") or not CARD_PATTERN.fullmatch(parent):
                    raise WorkflowError(f"{url} targets a branch outside the approved project bases")
                proof = verified_stack_base(args, parent, repository)
                required_head = proof["head_sha"]
                evidence.update(stack_parent=parent, stack_base=proof)
            elif saved.get("stack_parent"):
                parent = saved["stack_parent"]
                proof = verified_stack_base(args, parent, repository, merged=True)
                if any(proof.get(key) != value for key, value in saved["stack_base"].items()):
                    raise WorkflowError(f"The merged predecessor no longer matches the original stack for {url}")
                required_head = proof["merge_sha"]
                evidence.update(stack_parent=parent, stack_base=proof, stack_retargeted=True)
            if required_head and command(
                ["gh", "api", f"repos/{repository}/compare/{required_head}...{head}", "--jq", ".status"]
            ) not in {"ahead", "identical"}:
                raise WorkflowError(f"{url} does not include the verified predecessor commit {required_head}")
        if merged:
            evidence["already_merged"] = True
        pulls.append({**evidence, "target": repository, "published_head_sha": head})
    return pulls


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
    if "reported_prs" in work:
        try:
            evidence["pull_requests"] = reported_pr_evidence(
                args, work, [item["pr_url"] for item in work["reported_prs"]],
                reviewing=True, native_head=evidence.get("head_sha"),
            )
        except (WorkflowError, OSError, ValueError, RuntimeError) as exc:
            evidence["pr_problem"] = str(exc)
    elif work["target"]:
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
    for name, handler in (("inspect", cmd_inspect), ("references", cmd_references), ("handoff", cmd_handoff)):
        sub = subcommands.add_parser(name)
        sub.add_argument("card")
        if name in ("references", "handoff"):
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
    # Older cards can contain a command pointing to this script.
    if len(sys.argv) > 1 and sys.argv[1] in ("run", "session", "connect", "network-proxy"):
        os.execv(sys.executable, [sys.executable, str(SOURCE / "codex_runner.py"), *sys.argv[1:]])
    sys.exit(main())
