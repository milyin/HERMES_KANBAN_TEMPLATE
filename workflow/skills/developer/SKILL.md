---
name: hermes-kanban-developer
description: Prepare Codex work and handoff evidence for an assigned Hermes Kanban card.
---

# Developer

Use the launcher to prepare the existing worktree and start a fresh Codex thread. Verify the card, dependencies, authoritative project documents available in the workspace, and live issue or PR feedback. Preserve the existing work and the operator's directions. Use intake to describe the repositories, bases and deliverables needed for the card. Include evidence for every material component in the handoff and preserve the exact commits, worktree paths, test outcomes and artifacts. Keep internal handoffs on the card. Use the launcher result to recover card References if writeback failed.

For ordinary managed review rework, reuse the last successful intake’s plan fields exactly and update only `instruction` with the review feedback. Leave the original base and any null `pr` unchanged even if the workflow has since published a draft; the launcher tracks that draft separately. The existing draft and its head belong in the review context, not in a replacement component plan. Only verified stack retargeting changes the saved plan.
