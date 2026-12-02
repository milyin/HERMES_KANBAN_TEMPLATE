# Hermes Kanban template

Point the Kanban board at the Git repository you develop. Hermes creates a linked Git worktree for each worktree card. The Developer works directly in that checkout, and the Reviewer checks the changes on the same card. Repository instructions go in the usual `AGENTS.md`. A project manifest, separate knowledge repository, and GitHub remote are all optional.

## Install

From an interactive terminal, run:

```bash
curl -fsSL https://raw.githubusercontent.com/milyin/HERMES_KANBAN_TEMPLATE/project-aware-kanban/bootstrap.sh | bash
```

Choose the installation directory, then select the Git checkout that will supply the card worktrees. You can also clone a repository or create one on GitHub through the wizard. For example, to work on prebindgen itself, select the `prebindgen` source checkout. Hermes branches each card from the repository’s current commit when the worker materializes the worktree.

```text
HERMES_KANBAN_MYPROJECT/
├── env.sh                    opens this installation’s Hermes shell
├── update.sh                 updates this installation’s workflow
├── HERMES_KANBAN_TEMPLATE/    installer, role profiles and skills
├── my-project/                ordinary Git checkout used as the board source
│   └── .worktrees/<card-id>/   created by Hermes when a worktree card runs
└── .hermes-local/             local Hermes runtime, credentials, board and sessions
```

Use a dedicated parent directory for each installation. The parent can be an ordinary directory outside Git. Cleaning or replacing either checkout leaves the sibling runtime in place. From the installation directory, run `./env.sh`, then use `hermes` there. Type `exit` to leave it.

Run `./update.sh` from the installation directory to fetch the latest changes on the template’s tracked branch and refresh the installed profiles, skills, and workflow helpers. Both root commands forward to their implementations in `HERMES_KANBAN_TEMPLATE/`. Project memory stays in `.hermes-local/`.

The [project deployment guide](doc/PROJECT.md) covers board binding, schedules, upgrades, and optional manifest-based installations. The [workflow specification](doc/WORKFLOW.md) describes card handoffs and release authority. The [installation guide](INSTALLATION.md) covers prerequisites, authentication and the original single-checkout setup.

## Optional direnv activation

If you use direnv with its shell hook enabled, run `direnv allow` in the template checkout. Its `.envrc` loads the same project settings automatically when you enter that checkout. [Shell hook setup](https://direnv.net/docs/hook.html)
