---
name: project-memory
description: Save durable project facts, log recurring problems, and review memory and escalations.
metadata:
  hermes:
    requires_tools: [hermes_project_memory]
---

<!-- Copyright (c) 2026 -->

# Project memory

Save verified facts, decisions, and fixes that will help future runs. Use one descriptive name per fact, with lowercase letters, digits, hyphens, or underscores. Leave task-specific details on the card and keep secrets and personal details out of memory.

Use `hermes_project_memory` with `action: read` to get your facts, escalations, occurrence logs, and revision. To save changes, use `action: commit` with the returned revision as `expected_revision` and both of these maps:

- `facts` maps each changed name to its Markdown or to `null` to delete it.
- `escalations` maps each changed name to an object with optional `summary` Markdown and `occurrences`, a map from stable event IDs to observations. Use `null` to resolve the problem and remove its active summary and log.

Omit unchanged names and use `{}` for an unchanged map. Reuse the escalation name for the same problem. During normal work, add each new occurrence to its existing escalation. Reuse the same event ID on retries. The tool commits the changes together in the project workflow repository. Reread before retrying a conflicting edit.

## Nightly review

Consolidate duplicates, remove temporary or superseded facts, and keep lessons that still apply. Look for recurring failures, conflicting requirements, and gaps in guidance, including problems you have worked around.

Open an escalation when an operator decision or lasting fix would help. Summarize the problem, its impact, and the decision or repair needed. Log known occurrences. For an existing escalation, add only new evidence.

Resolve an escalation when there is a verified fix or enough later relevant activity to show the problem has stopped recurring. Keep any lesson that still applies. Commit the review in one update when there are changes.
