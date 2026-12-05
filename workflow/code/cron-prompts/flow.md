<!-- Copyright (c) 2026 -->

Check existing cards, dependencies, worker evidence, and related PRs before changing lanes. Keep healthy runs and their claims intact. Dispatch eligible cards and check what started or was skipped.

### Resolve stalled work

Check the latest run and saved handoff. Fix confirmed misconfiguration within project authority, retry temporary failures that have cleared, and recheck cooldowns later. If an unusable Codex session is the blocker, record the evidence and queue a fresh session for normal dispatch.

Return cards that need more testing or draft evidence to the Developer through normal Kanban routing. For an accepted stack, verify the predecessor merged before reopening the Developer handoff.

For same-draft rework, keep the full PR link in References and use `owner/repo#NUMBER` and the exact head SHA in new comments. If `active_pr` blocks the card, verify the prior verdict, current draft, original Developer, and absence of an active claim. Use the supported review-reopen transition and recheck the card before dispatch.

### Escalate and close out work

Record decisions and next steps on the affected cards. Ask the Architect for missing direction. Escalate the smallest action that needs the operator, with the evidence, your recommendation, and what follows their reply. Verify the escalation and clear it once resolved.

Merge approved PRs on Done cards under the project's rules. Return verified merge conflicts on accepted heads to the Developer. Archive cards once all accepted PRs have merged to their intended branches. Keep local-only deliverables in Done and preserve evidence for cancelled work.

Record recurring problems and verified fixes in project memory, and log new occurrences under existing escalations. Summarize actual changes and operator requests.
