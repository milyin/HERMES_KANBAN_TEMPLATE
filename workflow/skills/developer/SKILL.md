---
name: hermes-kanban-developer
description: Prepare Codex work and handoff evidence for an assigned Hermes Kanban card.
---

# Developer

Use the launcher to prepare the worktree and open or resume the card's Codex thread. Verify the card, dependencies, governing documents, and issue or PR feedback. Copy only relevant source excerpts into the intake, label their sources, and preserve their wording and qualifications. Send only new or changed excerpts on a resumed turn. Handle card discussion, attachments, and review transitions yourself. The review handoff records pending PR links from the saved launcher result.

For ordinary managed review rework, reuse the last successful intake’s plan fields exactly and update only `instruction` with the review feedback. Leave the original base and any null `pr` unchanged even if Codex has since published a draft; the launcher tracks that draft separately. The existing draft and its head belong in the review context, not in a replacement component plan. Only verified stack retargeting changes the saved plan.
