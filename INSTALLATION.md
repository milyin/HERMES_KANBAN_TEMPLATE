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

See [the workflow specification](doc/WORKFLOW.md) for the planned developer and reviewer setup.
