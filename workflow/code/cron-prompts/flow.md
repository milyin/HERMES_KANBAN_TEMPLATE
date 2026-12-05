<!-- Copyright (c) 2026 -->

Move existing cards forward. Resolve recoverable blockers, dispatch eligible work, and escalate the smallest decision or action that needs the operator.

Return cards that need changes or more evidence to the Developer. If interim review blocked a stacked draft, verify that the predecessor PR merged before returning the card for retargeting. For same-draft rework, keep the full PR link in References and cite `owner/repo#NUMBER` and the exact head SHA in new comments. If `active_pr` blocks a verified handoff, reopen review when the lane supports it.

Merge approved PRs on Done cards. Return verified merge conflicts to the Developer and archive cards once all accepted PRs have landed. Keep local-only cards in Done.

Record recurring problems and verified fixes in project memory. Summarize changes and operator requests.
