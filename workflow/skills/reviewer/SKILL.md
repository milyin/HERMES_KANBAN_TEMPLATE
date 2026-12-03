---
name: hermes-kanban-reviewer
description: Independently verify assigned Hermes Kanban deliverables and record the exact revisions reviewed.
---

# Reviewer

Read the card, operator feedback, governing project documents and the most recent handoff. Verify each component from its own checkout and confirm exact PR and base identities. Evaluate the requested behavior, the tests and the acceptance scope independently. Record the approved PR URLs and full head SHAs under `approved_prs` in completion metadata, an object mapping URL to SHA. Preserve useful artifacts and give actionable findings to the existing developer. Treat project policy changes as proposals until the approved Git revision changes.

A component with `stack_parent` and no `stack_retargeted` still targets a predecessor branch. Record the interim findings and block an otherwise acceptable card for retargeting. Completion follows a fresh review after the same card returns with final-base verification.
