"""Expose only the installed role's allowlisted project operations to Hermes."""
# Copyright (c) 2026

import json
from pathlib import Path
import subprocess


NAME = "hermes_kanban_role"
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
        "previous-report": "Read the previous local Architect report.",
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
        "quota": "Check the launcher account's current allowance.",
        "dispatch": "[--max N]. Check quota and dispatch existing eligible work.",
        "publish": "CARD RUN_ID. Publish the exact settled developer handoff as draft and route to Review.",
        "ready": "CARD PR_URL. Promote an exact accepted draft.",
        "draft": "CARD PR_URL. Return the App-authored PR of a reopened card to draft.",
        "retarget": "CARD PR_URL. Move an exact stacked draft to its final base after verifying the predecessor merge.",
        "merge": "CARD PR_URL --method merge|squash|rebase.",
        "archive": "CARD. Verify all accepted PRs were merged before archiving.",
    },
}


def register(context):
    profile_home = Path(__file__).resolve().parents[2]
    role = profile_home.name
    if role not in ROLE_ACTIONS or profile_home.parent.name != "profiles":
        raise RuntimeError("The workflow plugin must be installed inside a role profile")
    home = profile_home.parents[1]
    command = [str(home / "workflow-venv" / "bin" / "python"),
               str(home / "kanban-workflow" / "roles.py"), "--role", role]
    actions = COMMON | ROLE_ACTIONS[role]

    def handle(args, **_):
        action = args.get("action")
        arguments = args.get("arguments", [])
        if (not isinstance(action, str) or action not in actions or not isinstance(arguments, list)
                or len(arguments) > 40 or any(not isinstance(value, str) for value in arguments)
                or sum(len(value) for value in arguments) > 120_000):
            return json.dumps({"status": "blocked", "reason": "Invalid action or arguments for this profile"})
        try:
            result = subprocess.run([*command, action, *arguments], cwd=home, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=360)
            value = json.loads(result.stdout)
        except (ValueError, OSError, subprocess.SubprocessError):
            return json.dumps({"status": "blocked", "reason": "The workflow operation did not return valid JSON"})
        return json.dumps(value, ensure_ascii=False)

    description = "Run a scoped project operation. Supply each argument as its own string. " + " ".join(
        f"{action}: {usage}" for action, usage in actions.items())
    schema = {"name": NAME, "description": description, "parameters": {
        "type": "object", "additionalProperties": False, "required": ["action"],
        "properties": {"action": {"type": "string", "enum": list(actions)},
                       "arguments": {"type": "array", "items": {"type": "string"}}}}}
    def guard(tool_name="", **_):
        if tool_name != NAME:
            return {"action": "block", "message": "Use the scoped Hermes project tool in this role profile."}
        return None

    context.register_tool(name=NAME, toolset=NAME, schema=schema, handler=handle)
    context.register_hook("pre_tool_call", guard)
