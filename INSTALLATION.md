# Hermes Kanban setup

These steps use Bash on Debian or Ubuntu, including WSL.

## 1. Install Hermes Agent and direnv

Run outside the repository so Hermes installs to its usual location.

```bash
sudo apt update
sudo apt install ca-certificates curl direnv git libatomic1 python3 util-linux
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --non-interactive
```

The installer provisions Python, Node.js, and Hermes dependencies. [Hermes installation guide](https://hermes-agent.nousresearch.com/docs/getting-started/installation)

## 2. Enable the repository environment

Add this line to the end of `~/.bashrc`, then open a new terminal. [direnv shell setup](https://direnv.net/docs/hook.html)

```bash
eval "$(direnv hook bash)"
```

The repository's `.envrc` keeps Hermes settings, credentials, and the Kanban board in the Git-ignored `.hermes-local/` directory. If `.hermes-local/bin/` exists, its commands take precedence over global ones while you're in the workspace.

The dashboard starts in the background on loopback and direnv prints the SSH tunnel command. Its Files tab is rooted at the repository.

## 3. Configure Hermes and start Kanban

Run `direnv allow` from the repository root. Once the shell loads `.envrc`, run `hermes pm install` to prepare the local runtime and `hermes model` to select a model and authenticate with its provider. [Hermes quickstart](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart)

```bash
hermes config set terminal.cwd "$PWD"
hermes config set kanban.auto_decompose false
hermes kanban init
hermes gateway run
```

With automatic decomposition disabled, cards in Triage wait for you to decide what to do. On an existing installation, set `kanban.auto_decompose` to `false` using the same command. The gateway picks it up on the next dispatcher tick.

Leave the gateway running. In a second terminal at the repository root, queue a test card for the `default` profile and check that it reaches `done`. [Hermes Kanban guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban)

```bash
hermes kanban create "Verify Kanban worker" --assignee default \
  --body "Complete this card with a short confirmation. No file changes are needed."
hermes kanban list
```

## 4. Install the developer and reviewer profiles

Install Codex CLI 0.172 or later. Install `python3-venv` and, for GitHub PR tasks, `gh`. Choose two models available from your Hermes provider. The first is the inexpensive coordinator used by all developer profiles and the second is the review model. The coding models come from the developer profile names. [Codex installation](https://learn.chatgpt.com/docs/quickstart)

```bash
sudo apt install python3-venv gh
python3 -m venv .hermes-local/workflow-venv
.hermes-local/workflow-venv/bin/pip install -r workflow/requirements.txt
.hermes-local/workflow-venv/bin/python workflow/kanban.py install \
  --provider openai-codex --developer-model gpt-5.4-mini --reviewer-model gpt-6.2-sol
CODEX_HOME="$PWD/.hermes-local/codex" codex login
```

Run the installer again after pulling workflow changes. Use `--reviewer-provider` if the reviewer uses a different Hermes provider. Configure Hermes credentials with `hermes model` or `hermes auth` as needed. The shared Codex home uses its own login and permission settings.

For local PR work, sign in with `gh auth login` and configure Git credentials with `gh auth setup-git`. The account needs access to the target GitHub repository and a writable head branch. Configure `.hermes-local/codex/config.toml` for the workspace, network destinations, and Git metadata writes that the jobs require. The usual `:workspace` profile protects `.git`, so publishing with shell Git needs an explicit write grant to the appropriate Git metadata. Linked worktrees may use metadata outside the checkout. [Codex permission profiles](https://learn.chatgpt.com/docs/permissions)

For scratch clones using GitHub over HTTPS, one option is to select this permission profile in `.hermes-local/codex/config.toml`. Merge the settings into any existing tables.

```toml
default_permissions = "kanban-github"

[features]
network_proxy = true

[permissions.kanban-github]
extends = ":workspace"

[permissions.kanban-github.filesystem.":workspace_roots"]
".git" = "write"

[permissions.kanban-github.network]
enabled = true

[permissions.kanban-github.network.domains]
"github.com" = "allow"
"api.github.com" = "allow"
```

## 5. Run a card

Create a card in the dashboard or with `hermes kanban create` and assign one of the three developer profiles in the [workflow specification](doc/WORKFLOW.md). Give a clear goal and expected deliverable. Include the repository and branch for repository work and the PR URL when updating one. For longer tasks or operator sessions, set an appropriate card runtime limit.

When the developer posts a live attach command, run it on the Hermes host to join that Codex thread. Use the saved resume command after the worker stops. If Hermes has cleaned up the original workspace, the saved conversation opens read-only. After the operator disconnects and Codex is idle, Hermes hands the result to `reviewer`. Review approval completes the card.
