"""Expose only the installed role's allowlisted project operations to Hermes."""
# Copyright (c) 2026

import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys


NAME = "hermes_kanban_role"
PLAN = "hermes_kanban_plan"
MEMORY_TOOLSET = "hermes_kanban_memory"
WORKPROMPT = "hermes_workprompt"
MEMORY = "hermes_project_memory"
PROFILES = {"architect", "coordinator", "developer", "reviewer"}
COMMON = {
    "project": "Read the board, repository settings, available instruction files and source commit.",
    "document": "PATH from authoritative_docs.",
    "list": "[--archived] [--status LANE].",
    "show": "CARD.",
    "github": "OWNER/REPO repository|issue|pull|revision|tree|file [NUMBER] [--page N] [--ref REF] [--path PATH]. Use revision first and its returned SHA for tree and file.",
    "comment": "CARD TEXT.",
}
ROLE_ACTIONS = {
    "architect": {
        "create": "TITLE --body TEXT --key KEY [--priority N] [--parent CARD] (parent repeatable).",
    },
    "coordinator": {
        "attachments": "CARD.",
        "assign": "CARD developer|reviewer|none.",
        "edit": "CARD [--title TEXT] [--body TEXT] [--priority N].",
        "link": "CARD PARENT.",
        "specify": "CARD. Resolve an existing Triage card through native specification.",
        "promote": "CARD REASON.",
        "schedule": "CARD REASON.",
        "unblock": "CARD REASON.",
        "reopen-review": "CARD REASON. Return a settled Review card to the existing developer.",
        "escalate": "CARD QUESTION RECOMMENDATION AFTER_REPLY.",
        "clear-escalation": "CARD.",
        "dispatch": "[--max N]. Dispatch existing eligible work.",
        "evidence-only": "CARD DRAFT_URL EXACT_HEAD. Queue tests of a linked draft using the saved dependency pins and a read-only checkout.",
        "repair-publication": "CARD RUN_ID. Restore saved test evidence on the already-published App draft and route it to independent review.",
        "restart-session": "CARD REASON. Queue a fresh Codex session for a settled Developer card. Give the observed failure and why a fresh session will help.",
        "resume-stack": "CARD. Resume an interim accepted stack when its predecessor has merged.",
        "merge": "CARD PR_URL --method merge|squash|rebase.",
        "rework-conflict": "CARD PR_URL. Reopen a Done card for its Developer when its exact reviewed PR has a merge conflict.",
        "archive": "CARD. Verify all accepted PRs were merged before archiving.",
    },
}


def reopen_conflicted_card(verification):
    from hermes_cli import kanban_db as board, kanban_db_connect

    card = verification["card"]
    reviewer_run = verification["review_run_id"]
    developer = verification["developer"]
    if developer != "developer":
        raise ValueError("The reviewed handoff has no Developer to resume it")
    with kanban_db_connect.connect_closing(db_path=Path(verification["database"])) as conn:
        with board.write_txn(conn):
            task = board.get_task(conn, card)
            completion = conn.execute(
                "SELECT run_id FROM task_events WHERE task_id = ? AND kind = 'completed' ORDER BY id DESC LIMIT 1",
                (card,),
            ).fetchone()
            if (task is None or task.status != "done" or task.claim_lock or completion is None
                    or completion["run_id"] != reviewer_run):
                raise ValueError("The Done card or its review changed while checking the conflict")
            status = board._landing_status_after_parents(conn, card)
            conn.execute(
                "UPDATE tasks SET status = ?, assignee = ?, current_run_id = NULL, completed_at = NULL "
                "WHERE id = ?",
                (status, developer, card),
            )
            reason = verification["reason"]
            board.add_comment(conn, card, "coordinator", reason)
            board._append_event(conn, card, "status", {"status": status, "reason": reason})
            board._append_event(conn, card, "review_reopened", {"status": status, "implementer": developer})
            changes = board.invalidate_descendants_for_parent_reopen(conn, card, author="coordinator")
        for pid, claim_lock, started_at in changes["terminations"]:
            board._terminate_reclaimed_worker(pid, claim_lock, started_at=started_at)
    return {"status": status, "card": card, "assignee": developer, "reason": reason}


def requeue_session_restart(verification):
    from hermes_cli import kanban_db as board, kanban_db_connect
    from hermes_cli.kanban_db_dispatch import check_respawn_guard

    card = verification["card"]
    evidence = verification.get("status") == "evidence_pending"
    with kanban_db_connect.connect_closing(db_path=Path(verification["database"])) as conn:
        task = board.get_task(conn, card)
        run = board.latest_run(conn, card)
        if (task is None or task.assignee != "developer" or task.current_run_id or task.claim_lock
                or run is None or run.id != verification["run_id"] or run.outcome != verification["outcome"]):
            raise ValueError("The Developer card changed while preparing session recovery")
        if task.status == "blocked":
            moved = board.unblock_task(conn, card)
        elif task.status == "triage":
            moved = board.specify_triage_task(conn, card)
        else:
            moved = False
        current = board.get_task(conn, card)
        if current is None or current.status not in {"ready", "todo"} or current.assignee != "developer":
            raise ValueError("Hermes could not return the card to the Developer’s dispatch queue")
        if moved or verification["first_request"]:
            note = verification["reason"] if evidence else (f"Recovering the Codex session for run {run.id}. "
                   f"{verification['reason']}\n\nStart a fresh session using the saved plan, checkout, and evidence.")
            board.add_comment(conn, card, "coordinator", note)
        result = {"status": current.status, "card": card}
        if evidence:
            result["run_mode"] = "evidence-only"
        else:
            result.update(codex_session="restart", previous_thread_id=verification["thread_id"])
        if current.status == "ready" and (hold := check_respawn_guard(conn, card, lane="ready")):
            if not evidence or hold != "active_pr":
                result["dispatch_hold"] = hold
        return result


def review_repaired_publication(verification):
    from hermes_cli import kanban_db as board, kanban_db_connect

    card = verification["card"]
    with kanban_db_connect.connect_closing(db_path=Path(verification["database"])) as conn:
        task = board.get_task(conn, card)
        run = board.latest_run(conn, card)
        if (task is None or task.assignee != "developer" or task.current_run_id or task.claim_lock
                or run is None or run.id != verification["run_id"] or run.profile != "developer" or not run.ended_at):
            raise ValueError("The card changed before the repaired publication could enter Review")
        if task.status == "blocked":
            board.unblock_task(conn, card)
        elif task.status == "triage":
            board.specify_triage_task(conn, card)
        ok, reason = board.request_review(conn, card, reviewer="reviewer", summary=verification["summary"],
                                          metadata=verification["metadata"], with_reason=True)
        if not ok:
            raise ValueError(f"Draft evidence repaired. Hermes held the Review handoff: {reason}")
        current = board.get_task(conn, card)
        if current.status != "review" or current.assignee != "reviewer":
            raise ValueError("Hermes did not confirm the repaired Review handoff")
    return {"status": "review", "card": card, "pull_requests": verification["metadata"]["pull_requests"]}


def register(context):
    profile_home = Path(__file__).resolve().parents[2]
    role = profile_home.name
    if role not in PROFILES or profile_home.parent.name != "profiles":
        raise RuntimeError("The workflow plugin must be installed inside a role profile")
    home = profile_home.parents[1]
    command = [str(home / "workflow-venv" / "bin" / "python"),
               str(home / "kanban-workflow" / "roles.py"), "--role", role]
    actions = COMMON | ROLE_ACTIONS[role] if role in ROLE_ACTIONS else {}

    def run_json(argv, *, data=None, timeout=360):
        source = {"stdin": subprocess.DEVNULL} if data is None else {"input": json.dumps(data, ensure_ascii=False)}
        try:
            options = {"env": {**os.environ, "HERMES_KANBAN_NATIVE_PYTHON": sys.executable}} if role == "coordinator" else {}
            result = subprocess.run(argv, cwd=home, **source, **options, capture_output=True, text=True, timeout=timeout)
            return json.loads(result.stdout)
        except (ValueError, OSError, subprocess.SubprocessError):
            return {"status": "blocked", "reason": "The workflow operation did not return valid JSON"}

    def invoke(action, arguments=(), *, data=None):
        return run_json([*command, action, *arguments], data=data)

    def read_document(document):
        value = invoke(f"{document}-read")
        if not isinstance(value, dict):
            return {"status": "blocked", "reason": "The workflow did not return a project document receipt"}
        return value

    def register_document(name, document, description, *, toolset, fields):
        commit_fields = {*fields, "expected_revision"}

        def edit(args, **_):
            action = args.get("action")
            if action == "read" and set(args) == {"action"}:
                value = read_document(document)
                value.pop("context", None)
            elif action == "commit" and set(args) == commit_fields | {"action"}:
                value = invoke(f"{document}-commit", data={key: args[key] for key in commit_fields})
            else:
                value = {"status": "blocked", "reason": "Read this profile's document or supply its revision and changes"}
            return json.dumps(value, ensure_ascii=False)

        schema = {"name": name, "description": description + (
            " Use read to obtain the committed state and revision. Pass expected_revision from read when committing."
        ), "parameters": {
            "type": "object", "additionalProperties": False, "required": ["action"],
            "properties": {"action": {"type": "string", "enum": ["read", "commit"]},
                           "expected_revision": {"type": "string"}, **fields}}}
        context.register_tool(name=name, toolset=toolset, schema=schema, handler=edit)

    def load_workprompt(**_):
        result = read_document("workprompt")
        if result.get("status") == "blocked":
            return {"action": "block", "message": f"Could not load the {role} project context. {result['reason']}"}
        if result.get("context"):
            return {"context": result["context"]}
        return None

    register_document(WORKPROMPT, "workprompt", "Read or update project instructions for this profile.",
                      toolset=WORKPROMPT, fields={"content": {"type": "string"}})
    register_document(MEMORY, "memory", (
        "Read or update this profile's durable facts and escalations together. On commit supply both objects. "
        "In facts, map each changed fact name to its Markdown or null to remove it. In escalations, map each "
        "changed name to an object with optional summary (Markdown) and occurrences (event ID to evidence), "
        "or null to resolve the problem and remove both active files. Use the same name for repeated problems. "
        "Use a stable card/run or event ID per distinct occurrence so a retry does not add another record. "
        "Omit unchanged names and use {} for an unchanged category. Keep secrets and personal details out."
    ), toolset=MEMORY_TOOLSET, fields={"facts": {"type": "object"}, "escalations": {"type": "object"}})
    context.register_hook("pre_llm_call", load_workprompt)

    if role == "developer":
        def verify_review_references(tool_name="", args=None, **_):
            if tool_name != "kanban_request_review":
                return
            card = os.environ.get("HERMES_KANBAN_TASK", "")
            run = os.environ.get("HERMES_KANBAN_RUN_ID", "")
            board = os.environ.get("HERMES_KANBAN_BOARD", "")
            arguments = args or {}
            if (not re.fullmatch(r"t_[0-9a-f]+", card) or not re.fullmatch(r"[1-9][0-9]*", run)
                    or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", board)
                    or arguments.get("task_id") not in (None, card)
                    or arguments.get("board") not in (None, board)):
                return
            runtime = home / "kanban-workflow"
            path = runtime / "cards" / board / card / "runs" / run / "result.json"
            try:
                saved = json.loads(path.read_text())
            except FileNotFoundError:
                return
            except (OSError, ValueError):
                return {"action": "block", "message": "Could not read the Developer's saved handoff"}
            if draft := saved.get("metadata", {}).get("evidence_draft"):
                metadata = arguments.get("metadata") or {}
                if (metadata.get("evidence_draft") != draft or metadata.get("pull_requests") or metadata.get("pr_url")
                        or not metadata.get("artifact_attachment_ids")):
                    return {"action": "block", "message": "Carry the exact evidence_draft and attached test receipts into Review. "
                            "Leave publication metadata empty for an evidence-only run."}
            writeback = saved.get("references_writeback", {})
            if writeback.get("status") not in {"pending", "failed"}:
                return
            result = run_json([command[0], str(runtime / "kanban.py"), "references", card, run, "--board", board],
                              timeout=20)
            receipt = result.get("references_writeback", {})
            if receipt.get("status") != "verified":
                reason = receipt.get("reason") or result.get("reason") or "No verification receipt"
                return {"action": "block", "message": f"Could not record the verified PR links. {reason}"}

        context.register_hook("pre_tool_call", verify_review_references)

    if role == "reviewer":
        def finish_review(task_id, run_id, **_):
            if (task_id != os.environ.get("HERMES_KANBAN_TASK")
                    or str(run_id) != os.environ.get("HERMES_KANBAN_RUN_ID")):
                return
            result = invoke("finish-review", (task_id, str(run_id)))
            if result.get("status") == "blocked":
                logging.getLogger(__name__).warning("Could not make reviewed PRs ready for %s: %s",
                                                    task_id, result.get("reason"))

        context.register_hook("kanban_task_completed", finish_review)

    if not actions:
        return

    def register_operations(name, toolset, allowed):
        def handle(args, **_):
            action = args.get("action")
            arguments = args.get("arguments", [])
            if (not isinstance(action, str) or action not in allowed or not isinstance(arguments, list)
                    or len(arguments) > 40 or any(not isinstance(value, str) for value in arguments)
                    or sum(len(value) for value in arguments) > 120_000):
                return json.dumps({"status": "blocked", "reason": "Invalid action or arguments for this profile"})
            result = invoke(action, arguments)
            if action == "rework-conflict" and result.get("status") == "merge_conflict":
                try:
                    result = reopen_conflicted_card(result)
                except (ValueError, sqlite3.Error) as error:
                    result = {"status": "blocked", "reason": str(error)}
            if (action == "restart-session" and result.get("status") == "restart_pending"
                    or action == "evidence-only" and result.get("status") == "evidence_pending"):
                try:
                    result = requeue_session_restart(result)
                except (ValueError, sqlite3.Error) as error:
                    result = {"status": "blocked", "reason": str(error)}
            if action == "repair-publication" and result.get("status") == "repair_review_pending":
                try:
                    result = review_repaired_publication(result)
                except (ValueError, sqlite3.Error) as error:
                    result = {"status": "blocked", "reason": str(error)}
            return json.dumps(result, ensure_ascii=False)

        description = "Run a scoped project operation. Supply each argument as its own string. " + " ".join(
            f"{action}: {usage}" for action, usage in allowed.items())
        schema = {"name": name, "description": description, "parameters": {
            "type": "object", "additionalProperties": False, "required": ["action"],
            "properties": {"action": {"type": "string", "enum": list(allowed)},
                           "arguments": {"type": "array", "items": {"type": "string"}}}}}
        context.register_tool(name=name, toolset=toolset, schema=schema, handler=handle)

    def guard(tool_name="", **_):
        if tool_name not in (NAME, PLAN, WORKPROMPT, MEMORY):
            return {"action": "block", "message": "Use the scoped Hermes project tool in this role profile."}
        return None

    register_operations(NAME, NAME, actions)
    if role == "architect":
        register_operations(PLAN, "hermes_kanban_planning", {
            name: usage for name, usage in actions.items() if name not in {"create", "comment"}
        })
    context.register_hook("pre_tool_call", guard)
