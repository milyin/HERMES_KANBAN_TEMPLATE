# Hermes Kanban workflow specification

The workflow uses the standard Hermes dispatcher and one card from development through review. It supports repository work, PRs, and tasks with other deliverables. The repository contains reusable configuration and launch scripts. Each card supplies its own project context.

## Profiles

| Hermes profile | Work performed |
| --- | --- |
| `developer` | Coordinates Codex from a native Hermes worker. |
| `reviewer` | Reviews the deliverable in native Hermes with a fixed model configured on the profile. |

The developer uses a fixed Hermes coordinator model. For a new or resumed Codex turn, the launcher checks for a standalone `model: MODEL` line in the card description, then the operator's latest standalone `model: MODEL` comment, then the Codex default chosen during installation. An empty operator comment containing only `model:` clears the comment override. If Codex rejects an override, the launcher retries once with the configured default and reuses the saved thread when available.

## Intake and workspace

The operator creates a free-form card in the Kanban dashboard or CLI and assigns a developer. The developer reads the card and checks that it contains a clear task or issue link and enough context to act. Repository work needs an identifiable repository and branch. For a GitHub issue card, the developer identifies the repository from the issue path and checks its default branch if the card gives no starting branch. If the card asks to update a PR, the developer verifies the PR and its actual head repository and branch, including forks. If anything essential is missing, ambiguous, or conflicting, the developer blocks the card with a specific question before starting Codex. The operator can clarify the card and unblock it.

Use the native Hermes worktree when the card has one. Otherwise, use the Hermes scratch directory and clone the repository there if needed. Hermes owns workspace cleanup. Store Codex session state outside the workspace and preserve deliverables as card attachments or durable links before completion.

## Codex session and operator access

The launcher starts a Codex app server on a private Unix socket for each developer run. It starts or resumes the card’s thread in the card’s workspace, then saves the thread ID as soon as it is available. The card shows one command for the operator to run from the repository root, `./workflow/session.sh <card-id>`. It connects to the live server when available and resumes the saved thread once the worker releases the card lock.

A live connection lets the operator watch, steer, or continue the conversation in the same thread. The launcher tracks when the operator attaches and exits. It keeps collecting events and delays the handoff until the operator has disconnected and all active turns have finished. It then closes the server before verifying the result. On cancellation the launcher interrupts the active turn. A supervisor stops the Codex process group when the launcher exits, including after a crash, and holds the card lock through cleanup. A retry, a review round, or a developer reassignment can resume the saved thread.

## Handoff and review

The launcher returns the final evidence and relevant decisions from the operator’s conversation to the developer. The developer summarizes them in `kanban_request_review` with `reviewer="reviewer"`. For a PR, the launcher verifies the open PR and its final head commit and reports CI status for that revision. Pending CI is recorded in the handoff. For other tasks, the handoff identifies the deliverable and how to verify it. If the requested result is missing or intended changes exist only locally, the developer blocks with a concrete reason.

If the Codex network allowlist rejects a hostname, the developer blocks the card and asks the operator to add the exact hostname to the active allowlist and unblock the card.

The reviewer checks the final deliverable and evidence. A PR must be mergeable at the revision reviewed. For any Git workspace, the reviewer returns staged or unstaged changes, untracked files that Git does not ignore, and unpushed commits to the developer as concrete findings.

- **Approved.** Call `kanban_complete`. A PR card is Done once it passes review.
- **Fixable problem.** Call `kanban_request_changes` with specific findings. Hermes returns the card to the developer, which resumes the saved Codex thread.
- **Unclear requirement or disputed decision.** Block the card with a specific question for the operator.

## Installation and updates

The installer creates or refreshes the `developer` and `reviewer` profiles and the shared launcher. It configures a fixed model for each Hermes profile. The operator configures Hermes and Codex authentication separately and supplies repository access when the task requires it.
