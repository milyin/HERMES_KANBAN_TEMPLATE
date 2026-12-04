---
name: hermes-kanban-reviewer
description: Independently verify assigned Hermes Kanban deliverables and record the exact revisions reviewed.
---

# Reviewer

Read the card, operator feedback, governing project documents and the most recent handoff. Verify each component from its own checkout and confirm exact PR and base identities. Evaluate the requested behavior, the tests and the acceptance scope independently. Record the approved PR URLs and full head SHAs under `approved_prs` in completion metadata, an object mapping URL to SHA. Preserve useful artifacts and give actionable findings to the existing developer. Treat project policy changes as proposals until the approved Git revision changes.

Post findings and PR links before returning the card with `kanban_request_changes`. After that transition, cite the existing References entry and identify the PR in new card comments as `owner/repo#NUMBER` plus its exact head. A new full PR URL can re-arm the `active_pr` duplicate-work guard and strand Developer rework on the same draft.

A component with `stack_parent` and no `stack_retargeted` still targets a predecessor branch. Record the interim findings and block an otherwise acceptable card with a reason starting with `Stack accepted for final-base retargeting`. After the predecessor lands, the Developer handles final-base verification and retargeting. Completion follows fresh review of the final-base verification.
