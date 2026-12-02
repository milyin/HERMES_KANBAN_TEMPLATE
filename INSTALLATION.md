# Hermes Kanban Workflow setup

Select an ordinary Git repository as the **project workspace**. Hermes uses that checkout for native card worktrees. For **project workflow prompts**, the installer suggests a sibling directory named after the workspace with `_prompts` appended. Accept it, enter a different name, or reuse an existing prompts repository. The deployed template holds the shared workflow and stays read-only during card work. Follow the [project deployment guide](doc/PROJECT.md) for initialization, registration and upgrades. Configure the [host GitHub App](doc/GITHUB_APP.md) for PR and report publication.

For the guided GitHub project setup, start the harness installer in an interactive terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/milyin/hermes-kanban-workflow/project-aware-kanban/bootstrap.sh | bash
```

Enter an absolute path or a path relative to the directory where you started the installer. For example, from `~/HERMES_DEV`, entering `HERMES_KANBAN_PREBINDGEN` installs the local Hermes instance in `~/HERMES_DEV/HERMES_KANBAN_PREBINDGEN/.hermes-local/`. Choose a dedicated directory for each installation. The installer refuses the home directory itself. The shared workflow, project workspace and project workflow prompts are sibling Git checkouts alongside a private `.hermes-local/` runtime in the guided layout. An existing template checkout can start the same wizard with `./install.sh`. Cloning a private workspace requires Git access to it. Creating a workspace repository requires an authenticated GitHub CLI (`gh`) and permission to create a repository in the selected account.

## 1. Prerequisites

Install Bash, Git, `flock`, Python 3.9 or later with `venv` and `ensurepip`, and [Codex CLI](https://learn.chatgpt.com/docs/quickstart) 0.172.0 or later. Hermes must support `hermes pm install`, `hermes dashboard --isolated`, and `hermes kanban boards set-default-workdir`. You can reuse an existing Hermes installation.

Use APT to install the system packages on Debian or Ubuntu, including WSL.

```bash
sudo apt update
sudo apt install ca-certificates curl git libatomic1 python3 python3-venv util-linux
```

If you need to install Hermes, run its installer outside this repository. [Hermes installation guide](https://hermes-agent.nousresearch.com/docs/getting-started/installation)

```bash
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --non-interactive
```

## 2. Choose project workspace settings

Choose **local** if the browser runs on the Hermes host, or **ssh** if the browser connects through a tunnel from another machine. The dashboard binds to loopback in both modes. For SSH access, the installer also asks for the connection details used to build the tunnel command.

The installer creates four profiles using the `openai-codex` provider. The Developer runs Codex on assigned cards. The Reviewer checks the results. The board is bound to the selected repository. Architect and Coordinator can read its committed root `AGENTS.md` when present.

First choose the Hermes model that manages cards for the Developer profile. The next prompt selects the default model for the Codex agent that the Developer profile launches to carry out each coding job. To override it for one job, put a line such as `model: gpt-6.2-astra` in the card description.

For a standalone installation, you can configure the Default board by entering a GitHub `owner/repo` or an HTTPS or SSH Git clone URL. The installer clones it under `.hermes-local/repos/`, uses the clone for the board’s worktree cards, and names the board after the repository. For example, `milyin/prebindgen` produces a board displayed as **prebindgen** with the internal ID `default`. Set up Git credentials on the Hermes host before cloning a private repository.

In standalone setup, press Enter to skip cloning and keep the **Default** board as-is. On reinstall, Enter keeps the current board setup, and entering the same clone URL reuses the local clone. You can create multiple boards, each with its own repository checkout.

The installer prepares the runtime, creates the workflow virtual environment, and installs the workflow profiles. Settings, credentials, and Kanban data live in the installation parent’s `.hermes-local/` directory for a new project, or the checkout’s existing runtime for a standalone installation. Commands in `.hermes-local/bin/` take precedence inside the workspace when that directory exists.

The installer saves dashboard access settings in `.hermes-local/dashboard.env`.

## 3. Open the shell and sign in

Open the project shell from the installation directory that contains `.hermes-local/`.

```bash
./env.sh
```

Your prompt shows `(hermes)` while the project settings are active. Type `exit` to return to your previous shell and environment.

In this shell, `hermes` and `codex` use the project's settings and credentials. To start the dashboard as well, set `HERMES_DASHBOARD_PORT` when you open the shell. For example:

```bash
HERMES_DASHBOARD_PORT=9120 ./env.sh
```

The dashboard uses exactly that port and the launcher prints the browser URL. Leaving the variable unset opens a CLI-only shell. If you chose SSH access, it also prints the tunnel command to run on the machine with your browser. Leave the tunnel running while using the dashboard. The Files tab opens at the repository root. Dashboard startup errors are logged to `.hermes-local/cache/dashboard.log`.

Run the authentication commands printed by the installer from the project shell. The Hermes profiles share the workspace's default Hermes login. If Hermes is logged out, sign in once with `hermes -p default auth add openai-codex --type oauth`. The Codex CLI that does the work on cards has its own session. Run `codex login` if its status reports that it is logged out. [Hermes profile authentication](https://hermes-agent.nousresearch.com/docs/user-guide/profiles)

The installer installs Hermes’s bundled `sdlc-review` skill for the reviewer and disables automatic card decomposition.

## 4. Optional GitHub setup

For local GitHub PR work, install `gh` with `sudo apt install gh`, sign in with `gh auth login`, and configure Git credentials with `gh auth setup-git`. The account needs access to the target GitHub repository and a writable head branch. Configure `.hermes-local/codex/config.toml` for the workspace, network destinations, and Git metadata writes that the jobs require. The usual `:workspace` profile protects `.git`, so publishing with shell Git needs an explicit write grant to the appropriate Git metadata. Linked worktrees may use metadata outside the checkout. [Codex permission profiles](https://learn.chatgpt.com/docs/permissions)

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

After authenticating, start the workspace gateway with `hermes gateway run` from the project shell if it is stopped. Leave it running so Hermes can run the Coordinator every 15 minutes and the Architect daily at 09:00. In another project shell, use `hermes -p default cron list` to inspect the schedules. [Hermes Kanban guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban)

Create a card in the dashboard or with `hermes kanban create` and assign it to `developer`. Give a clear goal and expected deliverable. Include the repository and branch for repository work and the PR URL when updating one. For longer tasks or operator sessions, set an appropriate card runtime limit.

A worktree card uses its board's configured checkout when no repository path is given. Hermes creates a separate branch and checkout under that repository's `.worktrees/` directory. For a different repository on the same board, pass `--workspace worktree:/absolute/path/to/checkout` when creating the card. For a project covering several repositories on one board, use the [project manifest](doc/PROJECT.md) and its component checkouts. To change an existing board's checkout from the project shell, run `hermes kanban boards set-default-workdir BOARD /absolute/path/to/checkout`.

Add a standalone line such as `model: gpt-6.2-astra` to the card description to select the Codex model for the next developer run. This line takes precedence over operator comments. With no description override, the latest standalone `model:` operator comment selects the model. An empty `model:` comment clears the comment override. If there is no override, or if Codex rejects it, the launcher uses the default chosen during installation. The card's built-in **Model** field controls Hermes.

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

If you configured a worktree checkout, also run a card with `--workspace worktree` and no path to test the board default. Use a checkout with a configured remote and access to the starting branch. Replace the example repository and branch with yours.

```bash
hermes kanban --board default create "Verify worktree setup" --assignee developer \
  --workspace worktree --max-runtime 5m \
  --body "Use owner/repo and its main branch. Report the HEAD commit and one tracked file. Leave the checkout clean."
```

Check that the card uses a linked checkout under the configured repository's `.worktrees/` directory and reaches Done.

From the workflow repository root on the Hermes host, run `./workflow/session.sh CARD_ID`. It connects to the live Codex session or resumes the saved session after the worker stops. It uses the `default` board unless you pass `--board BOARD`. If you installed the workflow with a Python interpreter outside `$HERMES_HOME/workflow-venv/bin/`, set `HERMES_WORKFLOW_PYTHON` to that interpreter's path. If Hermes has cleaned up the original workspace, the saved conversation opens read-only. After the operator disconnects and Codex is idle, Hermes hands the result to `reviewer`. Review approval completes the card.
