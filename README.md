# Hermes Kanban Workflow

Point the Kanban board at the Git repository you develop. Hermes creates a linked Git worktree for each worktree card. The Developer works directly in that checkout, and the Reviewer checks the changes on the same card. The project workspace supplies the source code and its usual `AGENTS.md`. A separate Git repository holds the project workflow prompts for the four roles.

## Install

From an interactive terminal, run:

```bash
curl -fsSL https://raw.githubusercontent.com/milyin/hermes-kanban-workflow/project-aware-kanban/bootstrap.sh | bash
```

Choose the installation directory and the **project workspace**. For **project workflow prompts**, create a new local repository or provide an existing repository to clone. The installer uses the same hidden directory names for every project.

```text
HERMES_KANBAN_PREBINDGEN/
├── env.sh                            opens this installation’s Hermes shell
├── update.sh                         refreshes the shared workflow
├── .hermes-kanban-workflow/           read-only base profiles, skills and card workflow
├── .hermes-kanban-project-workflow/   role prompts, worker sandbox and GitHub App settings
├── prebindgen/                        project workspace used as the board source
│   └── .worktrees/<card-id>/           created when a worktree card runs
└── .hermes-local/                     credentials, board, sessions and installed runtime
```

Use a dedicated parent directory for each installation. The parent can be an ordinary directory outside Git. From the installation directory, run `./env.sh`, then use `hermes` there. Type `exit` to leave it.

Project setup schedules the Coordinator every 15 minutes and the Architect daily at 09:00 in the deployment’s timezone. After authentication, run `hermes gateway run` from the project shell to process the schedules. Use `hermes -p default cron list` to see the jobs and their IDs.

Run `./update.sh` from the installation directory to fetch the latest changes on the template’s tracked branch and refresh the installed profiles, skills, and workflow helpers. Both root commands forward to their implementations in `.hermes-kanban-workflow/`. To review and activate a committed change to project permissions, run `./update.sh --project-policy`. Project memory stays in `.hermes-local/`, and role adaptations stay in their own Git history.

The [project deployment guide](doc/PROJECT.md) covers board binding, schedules, upgrades, and optional manifest-based installations. The [workflow specification](doc/WORKFLOW.md) describes card handoffs and release authority. The [installation guide](INSTALLATION.md) covers prerequisites, authentication and the original single-checkout setup.

## Optional direnv activation

If you use direnv with its shell hook enabled, run `direnv allow` in the template checkout. Its `.envrc` loads the same project settings automatically when you enter that checkout. [Shell hook setup](https://direnv.net/docs/hook.html)
