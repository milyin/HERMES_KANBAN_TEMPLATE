# Hermes Kanban setup

These steps use Bash on Debian or Ubuntu, including WSL.

## 1. Install Hermes Agent and direnv

Run outside the repository so Hermes installs to its usual location.

```bash
sudo apt update
sudo apt install ca-certificates curl direnv gh git libatomic1 python3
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
hermes kanban init
hermes gateway run
```

Leave the gateway running. In a second terminal at the repository root, queue a test card for the `default` profile and check that it reaches `done`. [Hermes Kanban guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban)

```bash
hermes kanban create "Verify Kanban worker" --assignee default \
  --body "Complete this card with a short confirmation. No file changes are needed."
hermes kanban list
```

## 4. Install or update the Zenoh issue workflow

Install the Codex CLI, then run the workflow installer from the workspace root. It uses Bash on Linux, macOS, and WSL. [Hermes Codex runtime](https://hermes-agent.nousresearch.com/docs/user-guide/features/codex-app-server-runtime)

```bash
./workflow/zenoh.sh install
```

Run the same command after pulling changes. It refreshes `zenoh-reproducer`, `zenoh-developer`, and `zenoh-reviewer` and configures them to use `codex_app_server`. Existing Codex model selections, credentials, sessions, and cards are preserved. Finish any cards from the old manager workflow before updating the profiles.

Sign in to Codex for the workflow’s shared Codex home. If Hermes also needs an OpenAI Codex provider login, run `hermes auth add openai-codex` from the workspace. The two logins are separate. [Codex authentication](https://hermes-agent.nousresearch.com/docs/user-guide/features/codex-app-server-runtime#prerequisites)

```bash
CODEX_HOME="$PWD/.hermes-local/codex" codex login
```

Clone Zenoh into `zenoh/`, install `rustup`, and run `rustup show` from that checkout to install its pinned toolchain. On Debian or Ubuntu, install `build-essential`, `pkg-config`, and `libssl-dev` for local builds. Pre-fetch Cargo dependencies from the checkout if workers will run tests locally. [Zenoh contributing guide](https://github.com/eclipse-zenoh/zenoh/blob/main/CONTRIBUTING.md)

Configure a GitHub MCP server in `.hermes-local/codex/config.toml` with access to issues, branches, PRs, and Actions runs and logs. Give the publishing account a writable branch location, such as a fork, and ensure GitHub Actions can run on its PRs. Hermes disables shell network access for Codex workers. If your integration lacks a remote operation, the worker blocks and asks the operator to perform it. [GitHub MCP setup for Codex](https://github.com/github/github-mcp-server/blob/main/docs/installation-guides/install-codex.md) · [Codex worker sandbox](https://hermes-agent.nousresearch.com/docs/user-guide/features/codex-app-server-runtime#kanban-workers)

## 5. Run the workflow

With the gateway running, submit an issue URL or number. Keep the returned reproduction card ID.

```bash
./workflow/zenoh.sh submit https://github.com/eclipse-zenoh/zenoh/issues/1234
```

The reproducer opens a draft test PR and hands it to the reviewer with the CI evidence. The reviewer completes the card when the evidence shows either that the bug reproduces or that the requested behavior already works. A request for changes sends the card back to the reproducer.

Queue a fix only when you want to proceed. You can do this before or after reproduction review. Replace `REPRODUCTION_CARD_ID` with the ID from `submit`.

```bash
./workflow/zenoh.sh fix REPRODUCTION_CARD_ID
```

Repeat either command to reuse the existing unarchived card. Hermes holds the fix until the reproduction card finishes. The developer reads the parent card's comments and review handoff before starting. If the reviewer confirms the behavior already works, an already queued fix asks for clarification. To cancel the issue workflow, archive the fix first if one exists. Hermes also releases dependencies when a parent is archived. Leave decisions from any Codex conversation on the card so the next worker can read them. [Hermes Kanban guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban)

Use the dashboard to resolve blockers, including pending CI or approval to run CI on a fork, then unblock the affected card. When fix review passes, merge the approved PR yourself and unblock the fix card so the reviewer can verify the merge. The draft test PR can then be closed, or handled separately when it independently passes CI.
