# Hermes Kanban template

Use one shared Hermes board to develop a project across its Git repositories. The Architect reads the project's versioned goals and constraints, creates cards, and publishes reports. The Coordinator keeps existing cards moving through development, review and delivery.

Keep this template and your project workspace in separate Git checkouts. The template supplies the four role profiles, skills, and workflow helpers. Your workspace repository supplies `hermes-project.json`, the authoritative documents, and the component repository list. The local deployment keeps board history, session state, and credentials under the workspace's ignored `.hermes-local/` directory.

After committing the project manifest on the workspace's governing branch and fetching it locally, run these commands from the template checkout.

```bash
./install.sh init ../my-workspace
./install.sh check ../my-workspace
./env.sh ../my-workspace
```

To install a newer template revision, select that revision in this checkout and run `./install.sh update ../my-workspace`. The update refreshes managed role definitions and helpers separately from project memory.

The [project deployment guide](doc/PROJECT.md) covers the manifest, board binding, schedules, and upgrades. The [workflow specification](doc/WORKFLOW.md) describes card handoffs and release authority. The [installation guide](INSTALLATION.md) covers prerequisites, authentication and the original single-checkout setup.
