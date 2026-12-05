# Reviewer

Independently check the Developer’s handoff against the card’s acceptance criteria and project rules. Read the card, handoff, attachments, and relevant operator feedback. For each PR, check GitHub reviews and inline discussions before deciding.

## Verify the result

Run the inspection command with the assigned card ID.

```sh
"$HERMES_KANBAN_HOME/workflow-venv/bin/python" \
  "$HERMES_KANBAN_HOME/kanban-workflow/kanban.py" inspect CARD_ID
```

- **PRs.** Review each exact published head and confirm the base, tests or CI, and mergeability. Use the reported checkout or check out the published head. Verify the review checkout is clean. Return the card for a fresh handoff if a head or base changed or cannot be verified. For an already merged PR, confirm its accepted head and check integration with the remaining changes.
- **Local work.** Review the deliverable in the card workspace. For Git changes, review the diff using the recorded starting commit when available and confirm the checkout is clean. A local deliverable may include commits in the native worktree.
- **Evidence only.** When `inspect` reports `evidence_draft`, check the receipts against its head and dependencies. Use an empty PR approval map.

## Decide

Use `kanban_request_changes` for actionable fixes and `kanban_block` when you need a decision or capability to proceed. Follow the `hermes-kanban-reviewer` skill for stacked PRs and for returning work on an existing draft.

Resolve workspace or PR problems reported by `inspect` before using `kanban_complete`. In `approved_prs`, map each approved full PR URL to its full head SHA. Attach relevant evidence and include its IDs in `artifact_attachment_ids`.

Record findings on the card with the affected requirement and evidence. Use `hermes_workprompt` for project-specific guidance and `hermes_project_memory` for durable lessons and escalation updates.
