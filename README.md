# Hermes Kanban configuration

This repository provides a project-independent Hermes Kanban workspace and dashboard setup.

Run the interactive installer from the project directory.

```bash
./install.sh
```

Load the project settings with `source ./env.sh` in Bash or Zsh. For automatic loading, enable direnv's shell hook and run `direnv allow` in the project directory. See the [installation guide](INSTALLATION.md) for prerequisites and startup instructions. The [workflow specification](doc/WORKFLOW.md) describes how cards, Codex sessions, and review work together.
