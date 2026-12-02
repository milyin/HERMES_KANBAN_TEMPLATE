# Deploy a Hermes Kanban project

The **project workspace** is the Git repository where you keep the project's goals, rules, and `hermes-project.json`. Its manifest lists the component repositories where agents work on code. Hermes registers the workspace checkout as the primary folder for the shared board.

The **trusted workspace branch** is the branch of that repository from which Hermes reads the manifest and governing documents. Choose the branch whose rules you want the agents to follow. For example, selecting `main` uses the last fetched commit at `origin/main`. Each component repository can have its own development branch.

## Commit the project manifest

Add `hermes-project.json` to the workspace repository’s governing branch. The example uses an upstream component checkout for development and a fork as the destination for pull requests.

```json
{
  "version": 1,
  "slug": "example-project",
  "name": "Example Project",
  "board": "example-project",
  "description": "Workspace policy and implementation coordination",
  "workspace": {
    "url": "example/workspace",
    "base_branch": "main",
    "final_branch": "main",
    "approvers": ["example-maintainer"]
  },
  "repositories": [
    {
      "path": "component",
      "source_url": "upstream/component",
      "url": "example/component",
      "base_branch": "main",
      "final_branch": "main",
      "approvers": ["example-maintainer"],
      "required_checks": ["Component CI"]
    }
  ],
  "operator": "example-maintainer",
  "quota_limit_id": "codex",
  "quota_policy": "exhaustion",
  "authoritative_docs": ["AGENTS.md", "doc/acceptance.md"],
  "report_path": "reports/architect"
}
```

- `version`, `slug`, `name`, `board`, and `workspace.url` are required. The slug identifies the Architect's Hermes project. The board is the internal Hermes board ID.
- `workspace.url` and component `url` values identify GitHub publication targets. Use `owner/repo`, an HTTPS GitHub clone URL, or an SSH GitHub clone URL. An optional `source_url` identifies the checkout's expected `origin` and defaults to `url`. Keep authentication in the machine's Git and GitHub configuration.
- Each `repositories` entry names a workspace-relative checkout path. The installer clones missing checkouts from the source URL and verifies existing origins. Existing component branches and work are preserved. Set `base_branch` for the working PR base, `final_branch` for the final target, and `approvers` to authorize GitHub review. List mandatory GitHub check names in `required_checks` when the project relies on named CI jobs. Set `operator` to the operator's GitHub login.
- `authoritative_docs` lists tracked text files in the workspace repository. `report_path` is a workspace-relative directory for reports intended for GitHub. `quota_limit_id` selects which Codex usage limit governs scheduling and defaults to `codex`. With `quota_policy: "exhaustion"` (default), hold new work when an applicable window is exhausted. Use `"paced"` to also hold when the percentage already used exceeds the elapsed percentage of the window. An unreadable allowance holds new dispatch under either policy. The workspace root, checkout paths, and documents have the same relative layout on every machine.

Ignore `/.worktrees/` and each component checkout in the workspace repository. If you also use the legacy in-checkout runtime, ignore `/.hermes-local/` there as well.

```gitignore
/.hermes-local/
/.worktrees/
/component/
```

Push the manifest, ignore patterns, and documents to the governing branch and fetch the branch on the Hermes host. The installer stores the selected origin ref in its local deployment. Policy and authoritative documents come from the same commit at that ref. Local edits and commits leave the approved policy unchanged until they reach the trusted origin branch and are fetched.

## Initialize and check

Run the [guided installer](../INSTALLATION.md), or start `./install.sh` from the template checkout. When setup finds a project workspace inside the installation directory, it shows the full path and asks whether to use it. Declining removes that checkout from consideration for the rest of the run.

To download a workspace, enter its GitHub repository, confirm the destination directory, then confirm the trusted workspace branch. The destination defaults to a directory named after the repository inside the installation directory. If you declined that path, the wizard suggests another one. It can reuse an empty directory or a checkout of the requested repository. The trusted branch must contain `hermes-project.json`; the installer saves your choice for future runs. You can also create a new workspace repository from the wizard.

For explicit initialization from the template checkout, supply the workspace path. By default, `init` uses the branch named by `refs/remotes/origin/HEAD`, or `refs/remotes/origin/main` if the origin default ref is absent. Use `--project-ref refs/remotes/origin/BRANCH` to select a different governing branch for a new deployment. Add `--non-interactive` to use defaults for new settings.

```sh
./install.sh init ../my-workspace
./install.sh check ../my-workspace
cd ..
./env.sh
```

`init` can adopt an existing deployment under the workspace checkout's `.hermes-local/` directory. Choose the existing board ID in the manifest to preserve its cards. A new named board is created if needed. Initialization creates missing role profiles, adds declared folders to the Architect's project, and checks that the board points back to the same project and workspace. An archived project or a board already linked to a different project requires an explicit operator decision. Run `init` again after committing and fetching changes to the set of project checkouts.

`check` verifies the installed profiles, checkout origins, Architect registry, board project ID, and workdir. In the project shell, inspect the same project and board using:

```sh
hermes -p architect project show example-project
hermes kanban boards list --json
```

File project cards as the Architect profile so Hermes can resolve the project in that profile's registry. For example, an operator can file a parked card and confirm its `project_id` and workspace fields before dispatching it:

```sh
hermes -p architect kanban --board example-project create \
  --project example-project --triage --json \
  'Plan the next approved project increment'
```

Run `./env.sh` in the installation parent. The shell opens there with the board and profiles of the bound workspace. Existing deployments with an in-workspace home keep their original location. Dashboard settings, profile memory, Codex state, credential stores, and Kanban databases stay under `.hermes-local/`. Run `./workflow/session.sh CARD_ID --board BOARD` from the template checkout within that project shell to open a developer session.

## Update managed files

From the installation root, run:

```sh
./update.sh
```

The root launcher calls the template’s `update.sh`, which fast-forwards its current branch from the configured upstream and applies the managed files to the bound workspace. To apply an already selected template revision directly, run `./install.sh update ../my-workspace` from the template checkout.

`update` refreshes the installed workflow and distribution-owned role files. It preserves profile memory, local settings, credentials, the project registry, checkouts, and card history. Use `init` to create missing profiles or register added folders.

On Hermes versions with `curator lock`, the installer locks only the four template skills named `hermes-kanban-architect`, `hermes-kanban-coordinator`, `hermes-kanban-developer`, and `hermes-kanban-reviewer` in their respective profiles. Hermes keeps these skills readable while preventing agent edits and curator archival. The installer can refresh them and leaves already locked skills' usage records intact. On older Hermes versions, installation completes with a message. Upgrade Hermes and rerun the installer to enable the locks.

To refresh an older standalone deployment, point the new template at its original checkout, for example `./install.sh update ../old-kanban-checkout`. This preserves the existing home, board, and saved session paths and installs missing role definitions. Project-bound planning and orchestration require a workspace manifest and project initialization. A new workspace installed alongside an older deployment starts with its own board and sessions. Keep using the original installation for its in-flight cards until their handoffs are complete.

## Run the Architect and Coordinator

Project initialization turns off the gateway's automatic Kanban dispatch so the Coordinator controls quota-aware dispatch. If you adopted a deployment with a running gateway, restart that workspace gateway to load its new setting.

From the project shell, run a single Architect or Coordinator pass:

```sh
bash "$HERMES_HOME"/scripts/hermes-kanban-architect.sh
bash "$HERMES_HOME"/scripts/hermes-kanban-coordinator.sh
```

With the workspace gateway running, create schedules for unattended passes using the Hermes cron CLI. This example runs the Coordinator every 15 minutes and the Architect each morning. Choose frequencies and a timezone appropriate for the project.

```sh
hermes cron create '*/15 * * * *' --script hermes-kanban-coordinator.sh --no-agent --name 'Example Coordinator'
hermes cron create '0 9 * * *' --script hermes-kanban-architect.sh --no-agent --name 'Example Architect' --timezone Europe/Paris
```


## Verify template changes

Run the regression suites from the template checkout with Python from the workflow virtual environment, or another Python environment with `workflow/requirements.txt` installed. These commands create disposable Git checkouts. The second command also exercises registration and card inheritance using the installed Hermes CLI.

```bash
PYTHONPATH=workflow:scripts python3 -m unittest discover -s workflow/tests
TEST_HERMES_PROJECT_CLI=1 python3 -m unittest discover -s scripts/tests
```
