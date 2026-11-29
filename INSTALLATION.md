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

Run `direnv allow` from the repository root. Once the shell loads `.envrc`, run `hermes pm install` to prepare the local runtime. Run `hermes model` if you still need to select a model or authenticate with its provider. [Hermes quickstart](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart)

```bash
hermes config set terminal.cwd "$PWD"
hermes config set kanban.auto_decompose false
hermes kanban init
hermes gateway status
```

If the gateway is stopped, run `hermes gateway run` and leave it running. Open a second terminal at the repository root for the remaining steps. With automatic decomposition disabled, cards in Triage wait for you to decide what to do. [Hermes Kanban guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban)

## 4. Install the developer and reviewer profiles

Install Codex CLI 0.172 or later. Install `python3-venv` and, for GitHub PR tasks, `gh`. Choose two models available from your Hermes provider. The first is the inexpensive coordinator used by all developer profiles and the second is the review model. The coding models come from the developer profile names. [Codex installation](https://learn.chatgpt.com/docs/quickstart)

```bash
sudo apt install python3-venv gh
python3 -m venv .hermes-local/workflow-venv
.hermes-local/workflow-venv/bin/pip install -r workflow/requirements.txt
.hermes-local/workflow-venv/bin/python workflow/kanban.py install \
  --provider openai-codex --developer-model gpt-6.1-terra --reviewer-model gpt-6.2-sol
CODEX_HOME="$PWD/.hermes-local/codex" codex login status
```

If Codex reports no login, run `CODEX_HOME="$PWD/.hermes-local/codex" codex login`. The shared Codex home uses separate credentials and permission settings. The installer also restores Hermes’s bundled `sdlc-review` skill for the reviewer. Run the installer again after pulling workflow changes. Use `--reviewer-provider` if the reviewer uses a different Hermes provider.

For local PR work, sign in with `gh auth login` and configure Git credentials with `gh auth setup-git`. The account needs access to the target GitHub repository and a writable head branch. Configure `.hermes-local/codex/config.toml` for the workspace, network destinations, and Git metadata writes that the jobs require. The usual `:workspace` profile protects `.git`, so publishing with shell Git needs an explicit write grant to the appropriate Git metadata. Linked worktrees may use metadata outside the checkout. [Codex permission profiles](https://learn.chatgpt.com/docs/permissions)

For scratch clones using GitHub over HTTPS, this example covers GitHub source and releases, common Actions downloads, and Rust dependencies and toolchains. Merge the settings into the existing `.hermes-local/codex/config.toml`. The scoped glob covers the changing Azure Blob hostnames used by Actions. Add exact hostnames for other destinations requested on blocked cards when the task needs them. [GitHub runner endpoints](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#communication-requirements-for-github-hosted-runners) · [Cargo registry](https://doc.rust-lang.org/cargo/reference/registry-index.html) · [Rustup downloads](https://rust-lang.github.io/rustup/environment-variables.html)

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
"codeload.github.com" = "allow"
"raw.githubusercontent.com" = "allow"
"objects.githubusercontent.com" = "allow"
"github-releases.githubusercontent.com" = "allow"
"release-assets.githubusercontent.com" = "allow"
"results-receiver.actions.githubusercontent.com" = "allow"
"productionresultssa*.blob.core.windows.net" = "allow"
"crates.io" = "allow"
"index.crates.io" = "allow"
"static.crates.io" = "allow"
"static.rust-lang.org" = "allow"
```

## 5. Run a card

Create a card in the dashboard or with `hermes kanban create` and assign it to `developer`. Give a clear goal and expected deliverable. Include the repository and branch for repository work and the PR URL when updating one. For longer tasks or operator sessions, set an appropriate card runtime limit.

To select a Codex model, post a standalone comment such as `model: gpt-6.2-astra` in the dashboard before assigning or unblocking the card. The launcher passes the latest selection to Codex on the next developer run. With no selection or an empty `model:` comment, it uses `gpt-6.2-sol`. If Codex rejects the requested model, the launcher tries `gpt-6.2-sol` once. The card's built-in **Model** field controls Hermes.

```bash
hermes kanban comment CARD_ID 'model: gpt-6.2-astra' --author operator
```

To create a PR task from a GitHub issue, run the helper below. It assigns `developer` and prints the exact Kanban command it runs. The developer reads the issue path from the card to identify the repository and look up its default branch.

```bash
./workflow/create-issue-task.sh https://github.com/owner/repo/issues/123
```

To verify a fresh installation, create a card that exercises the developer, Codex, and reviewer without needing GitHub access. Check that it reaches Done.

```bash
hermes kanban create "Verify Hermes Codex workflow" --assignee developer \
  --workspace scratch --max-runtime 5m \
  --body "Explain in one sentence why six times seven equals 42. The sentence is the deliverable. No repository or PR is needed."
hermes kanban list
```

From the workflow repository root on the Hermes host, run `./workflow/session.sh CARD_ID`. It connects to the live Codex session or resumes the saved session after the worker stops. It uses the `default` board unless you pass `--board BOARD`. If Hermes has cleaned up the original workspace, the saved conversation opens read-only. After the operator disconnects and Codex is idle, Hermes hands the result to `reviewer`. Review approval completes the card.
