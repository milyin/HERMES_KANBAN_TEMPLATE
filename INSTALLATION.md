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

The dashboard starts in the background on loopback and direnv prints the SSH tunnel command. Its Files tab is rooted at the repository. This is a browsing default, not a sandbox for agent commands.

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

Install from the workspace root. The workflow installer uses Bash on Linux, macOS, and WSL. [Hermes profile distributions](https://hermes-agent.nousresearch.com/docs/user-guide/profile-distributions)

```bash
./workflow/zenoh.sh install
```

Run the same command after pulling changes. It refreshes the four `zenoh-*` profile definitions, their delegation settings, and the manager’s Advanced Delegation plugin in `.hermes-local/`. The installation preserves local model settings, credentials, sessions, and the Kanban board. Start new runs after updating so they load the new workflow.

For issue work, place a Zenoh checkout at `zenoh/`, install Rust via `rustup` for the checkout’s toolchain, and authenticate `gh` with access to publish branches and PRs. Select a working model with `hermes -p <profile> model` for any workflow profile that needs one.

With the gateway running, submit an issue by number. Submitting the same issue again reuses its existing unarchived card.

```bash
./workflow/zenoh.sh submit 1234
```

The manager records each handoff on the card. Use the dashboard to see requests for input, or subscribe the card to a gateway chat. After you merge the approved PR, unblock the card so the manager can verify the merge and finish it. [Kanban notifications](https://hermes-agent.nousresearch.com/docs/user-guide/features/kanban#gateway-notifications)
