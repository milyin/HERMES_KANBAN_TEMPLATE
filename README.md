# Hermes Kanban template

Use one shared Hermes board to develop a project across its Git repositories. The Architect reads the project's versioned goals and constraints, creates cards, and publishes reports. The Coordinator keeps existing cards moving through development, review and delivery.

## Install

From an interactive terminal, run:

```bash
curl -fsSL https://raw.githubusercontent.com/milyin/HERMES_KANBAN_TEMPLATE/project-aware-kanban/bootstrap.sh | bash
```

Choose the installation directory, then select an existing workspace checkout, clone a workspace repository, or create one on GitHub. For an existing repository, select the governing branch containing its project definition. For a new repository, the installer proposes private visibility and asks for confirmation before publishing the initial project files. Both repositories can also be prepared manually and the wizard started with `./install.sh` from the template checkout.

```text
HERMES_KANBAN_MYPROJECT/
├── env.sh                    opens this installation’s Hermes shell
├── HERMES_KANBAN_TEMPLATE/    installer, role profiles and skills
├── MYPROJECT_WORKSPACE/       project rules, manifest and component checkouts
└── .hermes-local/             local Hermes runtime, credentials, board and sessions
```

Use a dedicated parent directory for each installation. The parent can be an ordinary directory outside Git. Cleaning or replacing either checkout leaves the sibling runtime in place. From the installation directory, run `./env.sh`, then use `hermes` there. Type `exit` to leave it.

For an explicit setup command, use `./install.sh init ../my-workspace`. To install a newer template revision, select that revision in this checkout and run `./install.sh update ../my-workspace`. The update refreshes managed role definitions and helpers separately from project memory.

The [project deployment guide](doc/PROJECT.md) covers the manifest, board binding, schedules, and upgrades. The [workflow specification](doc/WORKFLOW.md) describes card handoffs and release authority. The [installation guide](INSTALLATION.md) covers prerequisites, authentication and the original single-checkout setup.

## Optional direnv activation

If you use direnv with its shell hook enabled, run `direnv allow` in the template checkout. Its `.envrc` loads the same project settings automatically when you enter that checkout. [Shell hook setup](https://direnv.net/docs/hook.html)
