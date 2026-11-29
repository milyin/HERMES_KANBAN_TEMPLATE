# Hermes Kanban configuration

This repository provides a project-independent Hermes Kanban workspace and dashboard setup.

Turn on direnv in your Bash terminal so it loads the project's settings automatically.

```bash
eval "$(direnv hook bash)"
```

Enter the project directory and wait for the prompt. Then run the interactive installer.

```bash
./install.sh
```

See the [installation guide](INSTALLATION.md) for prerequisites and startup instructions. The [workflow specification](doc/WORKFLOW.md) describes how cards, Codex sessions, and review work together.
