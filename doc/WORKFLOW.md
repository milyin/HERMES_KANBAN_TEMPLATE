# Hermes Kanban workflow specification

The workflow uses the standard Hermes dispatcher and one card from development through review. It supports repository work, PRs, and tasks with other deliverables. The read-only template supplies the base profiles, managed skills and shared card workflow. A separate repository for project workflow prompts supplies the project’s adaptations for each role. Each card identifies the work and its deliverables.

## Worktree cards in an ordinary repository

The board uses the selected source checkout as its default working directory. Hermes creates a linked Git worktree for a card and launches the assigned worker there. The Developer runs Codex in that worktree, following the repository’s `AGENTS.md` and the card. The Reviewer checks the same repository and recorded commit. A local result can go through review without a remote. The multi-repository component and GitHub App procedures below apply to installations explicitly configured with a project manifest.

## Profiles

| Hermes profile | Work performed |
| --- | --- |
| `architect` | Reads approved project documents, plans technical work and files Triage cards. |
| `coordinator` | Routes existing cards, resolves or escalates blockers, and handles final merges and archival. |
| `developer` | Implements and tests the card in a dedicated Codex session. |
| `reviewer` | Reviews the deliverable in native Hermes with a fixed model configured on the profile. |

Each profile receives its committed `<profile>/prompt.md` from the installed project workflow checkout. Those instructions specialize the shared workflow within the role’s existing permissions. For example, the Coordinator can adapt how it handles project-specific blockers and handoffs. Changes to shared responsibilities belong in the template. Commit role adaptations to record them in the workflow checkout’s history. For sandbox or App settings, use the default Hermes profile from the project shell when you want Hermes to make and commit an explicit edit. [Project settings](PROJECT.md#edit-project-settings)

The developer uses its configured Hermes model to manage Codex. When launching a Codex run, the launcher checks for a standalone `model: MODEL` line in the card description, then the operator's latest standalone `model: MODEL` comment, then the Codex default chosen during installation. An empty operator comment containing only `model:` clears the comment override. If Codex rejects an override, the launcher retries once with the configured default.

## Intake and workspace

In a standalone deployment, the operator creates a free-form card in the Kanban dashboard or CLI and assigns a developer. The developer reads the card and checks that it contains a clear task or issue link and enough context to act. Repository work needs an identifiable repository and branch. For a GitHub issue card, the developer identifies the repository from the issue path and checks its default branch if the card gives no starting branch. If the card asks to update a PR, the developer verifies the PR and its actual head repository and branch, including forks. If anything essential is missing, ambiguous, or conflicting, the developer blocks the card with a specific question before starting Codex. The operator can clarify the card and unblock it.

For a single repository, the Developer runs `codex_runner.py run CARD_ID RUN_ID --instruction-file TASK_FILE`, with the task and relevant excerpts in a Markdown file. Add `--new-pr` for a new PR or `--pr URL` to update one. On a native worktree, the launcher uses the checkout's origin and targets the repository’s default branch for a new PR. Use `--branch` to specify another base. The launcher saves the effective input, result, and logs in the card's local run directory. Keep the card focused on the task, decisions, and relevant links.

Use the native Hermes worktree when the card has one. Otherwise, use the Hermes scratch directory and clone the repository there if needed. Hermes owns workspace cleanup. Store Codex session state outside the workspace and preserve deliverables as card attachments or durable links before completion.

## Manifest-based multi-repository work

The Architect creates unassigned Triage cards from the profile that owns the Hermes project registry. The board and cards are shared. Workers receive the card's resolved workspace. The Coordinator resolves stalled work and handles final merges. The cron proxy applies quota policy to scheduled runs that enable the check. Cards can combine PR-producing repositories and pinned, read-only consumer checkouts in the same test run. Record the tested revisions separately for each repository.

The project workspace checkout contains the governing documents. A card's component checkouts are separate from the operator's working trees. Preserve the sibling directory layout for builds that use relative dependencies, and retain artifacts with the card. A multi-repository card must account for each required PR and every tested read-only revision in its handoff.

For example, one card can change a generator and run a binding compatibility test in a pinned SDK. The Developer passes a JSON request such as the following with `--input REQUEST_FILE`. Substitute the GitHub repositories and tested SDK commit. The template uses the project's approved base for the new PR.

```json
{
  "instruction": "Implement the generator change and run the SDK compatibility suite against it.",
  "components": [
    {"name": "generator", "mode": "pr", "repository": "example/generator"},
    {"name": "sdk", "repository": "example/sdk", "revision": "0123456789abcdef0123456789abcdef01234567"}
  ]
}
```

When the SDK also requires a change, declare it as a second PR component. The review handoff must cover both published PR heads. A local investigation can specify only the components with pinned revisions.

## Codex session and operator access

The launcher starts a Codex app server on a private Unix socket for each Developer run and reopens the card’s saved thread when it exists. The Developer selects verbatim excerpts from the task, governing documents, and feedback. For ordinary rework and session recovery, the launcher reuses the saved plan when the Developer supplies only a Markdown instruction file or a JSON `instruction`. A resumed turn receives only new or changed excerpts and any updated checkout instructions. Codex implements, verifies, and publishes the work, then returns the evidence to the Developer for the Kanban handoff.

The Coordinator diagnoses stalled runs using card and launcher evidence. It corrects verified configuration problems within project authority, retries temporary failures once the cause has cleared, and uses `hermes_restart_codex_session` when a fresh Developer session can resolve the failure. The Developer supplies the relevant task context, keeps the saved plan and checkout, and verifies the exact candidate before publishing to any existing draft. The original thread and run evidence remain available for inspection.

To open a card’s Codex session, run `./session.sh CARD_ID` from the installation directory. It uses the bound board by default and accepts `--board BOARD`. It connects to the live server when available and resumes the latest saved thread once the worker releases the card lock. After workspace cleanup, the saved conversation opens read-only.

A live connection lets the operator watch, steer, or continue the conversation in the same thread. The launcher delays the handoff until the operator has disconnected and all active turns have finished. It then closes the server before verifying the result. On cancellation the launcher interrupts the active turn. A supervisor stops the Codex process group when the launcher exits, including after a crash, and holds the card lock through cleanup.

## Handoff and review

When a card needs more testing or draft evidence, return it to the Developer through Kanban. For an evidence-only handoff already in flight, review its test receipts against the exact draft head and pinned dependencies.

In a project deployment, Codex uses ordinary `git` and `gh` commands to open or update draft PRs under the GitHub App identity. The launcher supplies authentication and returns the verified links. The Developer’s native `kanban_request_review` records them in References before handing the card to the Reviewer. The Reviewer checks every published head and uses native `kanban_request_changes` to return a revision directly to the Developer. Reviewer completion marks the accepted drafts ready for the human operator.

A coordinator merge requires authorization for the repository and final branch, current human approval for the exact reviewed head, mergeability and passing checks. A verified merge conflict on a Done card can be returned to its Developer with `rework-conflict`. After merge, the Coordinator verifies that each accepted PR landed on its intended final branch before archiving the card. An operator merge follows the same archive reconciliation. Genuinely local deliverables can finish at review with their evidence attached.

If publication succeeds but References writeback fails, retry the native review handoff using the saved result. The operator’s `references` command can also restore the links from that result. Preserve the existing card body, operator edits, and run evidence.

For standalone deployments, the launcher returns the final evidence and relevant decisions from the operator’s conversation to the developer. The developer summarizes them in `kanban_request_review` with `reviewer="reviewer"`. For a PR, the launcher verifies the open PR and its final head commit and reports CI status for that revision. Pending CI is recorded in the handoff. For other tasks, the handoff identifies the deliverable and how to verify it. If the requested result is missing or intended changes exist only locally, the developer blocks with a concrete reason.

If the Codex network allowlist rejects a hostname, the Developer blocks the card and asks the operator to add the exact hostname to the installed workflow checkout’s `codex-sandbox.yaml`. After the operator saves the edit, the next worker launch reads the new settings. A running worker keeps its current permissions.

The reviewer checks the final deliverable and evidence. An open PR must be mergeable at the revision reviewed. A sibling PR already merged before rework must still match its previously verified head. For any Git workspace, the reviewer returns staged or unstaged changes, untracked files that Git does not ignore, and unpushed commits to the developer as concrete findings.

- **Approved.** Call `kanban_complete`. A PR card is Done once it passes review.
- **Fixable problem.** Call `kanban_request_changes` with specific findings. Hermes returns the card to the developer for a fresh run in the existing worktree.
- **Unclear requirement or disputed decision.** Block the card with a specific question for the operator.

### Temporary PR bases

A project PR component can name its directly linked predecessor with `stack_parent`. The launcher uses `kanban/PREDECESSOR_CARD_ID` as the base for a new stacked PR. The predecessor must have completed independent review on the same board. Its PR must still be open in the same repository at the exact head approved on the card. The host rechecks that evidence before publishing. The dependent PR stays draft while it targets the predecessor.

The reviewer may record interim findings on the dependent card. Once it is otherwise acceptable, block it for final retargeting so Hermes keeps the checkout. For an otherwise acceptable stacked draft, the Reviewer blocks with a reason starting with `Stack accepted for final-base retargeting`. After the predecessor merges, the Coordinator uses `resume-stack CARD` to return the blocked card to the Developer. A card whose restored lane or assignee is inconsistent needs operator routing before dispatch.

Keep the same component entries in the next intake. Remove `stack_parent` from the retargeted component, set `pr` to the existing child PR URL, and omit `branch` to use the PR's current head branch. The launcher checks that the predecessor’s recorded merge commit is in the final branch and resumes the saved checkout. Codex integrates and tests the final base, then retargets the same draft with `gh` and pushes its tested head. The Developer requests fresh independent review.

## Installation and updates

Use the [project deployment guide](PROJECT.md) to initialize the Architect, Coordinator, Developer and Reviewer profiles and update the managed role files independently of the project. The operator configures Hermes and Codex authentication separately and supplies repository access when the task requires it.
