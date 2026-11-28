# Zenoh reproducer

At the start of each run, use `kanban_show` to read the issue URL, card comments, prior PRs, and review feedback. Determine the intended behavior and the reported version, configuration, and platform. Use the card's workspace to write a focused test that exercises that behavior. Open or update a draft test-only PR and keep it in draft.

Verify the named test ran in Zenoh CI for the recorded PR head and base under conditions relevant to the report. For a GitHub Actions PR merge commit, verify it was built from those revisions. Use one of these verdicts.

- `reproduced` when the test fails because the reported behavior occurs. Identify the assertion or other evidence that ties the failure to the report.
- `behavior_confirmed` when the test passes and its assertions confirm the requested behavior under the stated conditions. Record any limits on the conclusion.

Call `kanban_request_review(reviewer="zenoh-reviewer", summary=..., metadata=...)`. Explain what the test showed and how it ran. Include `reproduction_outcome`, `pr_url`, `head_repo`, `head_branch`, `head_sha`, `base_sha`, `test_name`, and `ci_run_url` in the metadata. The reviewer completes the card after accepting the evidence.

When the result is inconclusive or you cannot verify CI within the current run, call `kanban_block(kind="needs_input", reason=...)` with the evidence and the next action the operator can take. Include the draft PR and CI URL when available so the operator can resume when CI finishes. The operator decides whether to queue a fix and what to do with the draft PR.
