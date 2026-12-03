# Deploy a Hermes Kanban project

## Use an ordinary repository

Choose the Git repository that contains the code. Fresh installations place its checkout in `.hermes-kanban-project-workspace/` under the installation root. If you select a local source, setup imports its committed revision and leaves uncommitted changes in the source. The installer sets the board’s default working directory and the native project’s primary folder to the installed checkout. Hermes creates one linked worktree of the repository per worktree card, at `<repository>/.worktrees/<card-id>/`. The card checkout uses the source revision at the time Hermes creates it. A first commit is necessary for Git to create a worktree.

Use the conventional `AGENTS.md` for repository guidance if you have it. The installer requires no harness-specific files and adds no policy or ignore rules to an existing checkout. Local work can proceed without an origin, GitHub credentials, or a component list. The Architect saves reports under `$HERMES_HOME/project-state/`. GitHub PR delivery requires a GitHub remote and the relevant authentication. An ordinary checkout alone grants no automated merge authority.

## Adapt the roles for this project

The installer creates or clones the **project workflow prompts** repository at `.hermes-kanban-project-workflow/` in the installation directory. The shared template lives beside it at `.hermes-kanban-workflow/`. The board’s source repository is `.hermes-kanban-project-workspace/`.

Setup creates a commit containing `developer.md`, `reviewer.md`, `coordinator.md`, and `architect.md`. For example, put the project's review criteria in `reviewer.md` and the Architect's project priorities in `architect.md`. Keep repository build instructions that apply to everyone in the source checkout's usual `AGENTS.md`.

Hermes reads each role's committed prompt. For example, ask the Reviewer to remember a project-specific regression check. The Reviewer uses the `hermes_workprompt` tool to read its current instructions and commit the edit. You can also edit a file and commit it yourself. A saved but uncommitted edit stays out of role instructions. Inspect the history with `git -C ../.hermes-kanban-project-workflow log -p -- reviewer.md`. A Git remote is optional. Configure and push one yourself if you want to share that history. Template updates preserve the project workflow prompts repository.

The base profiles, managed skills and card workflow belong to the template. The deployment makes its tracked source files and their directories read-only during normal use. The operator's updater temporarily opens the directories for a fast-forward. Git metadata remains available to the updater. File modes protect against ordinary writes. The operating-system owner can change them. To promote a project adaptation into the shared workflow, review it in a separate development checkout of the template and distribute it through the usual update.

### Apply project policy

`codex-sandbox.json` and `github-app.json` live at the root of the project workflow repository. Commit the changes you want to use. Run `./update.sh --project-policy` from the installation directory to review and confirm the exact revision. For scripting, the project shell also supports separate preview and apply commands.

```sh
python3 "$HERMES_KANBAN_HOME/kanban-workflow/project_policy.py" preview
python3 "$HERMES_KANBAN_HOME/kanban-workflow/project_policy.py" apply --revision FULL_COMMIT_SHA
```

The preview reads the installed project workflow checkout’s committed HEAD. If you edited a separate source repository, first bring its commit into the installed checkout. For a branch that can fast-forward, run `git -C .hermes-kanban-project-workflow pull --ff-only` from the installation directory. If the branch also contains local role edits, reconcile those commits in Git before reviewing the combined revision.

The operator’s apply command activates both settings together for this installation. A role prompt edit has its usual effect when committed. A commit containing a sandbox or App change needs a separate apply before it changes worker or publisher permissions.

The default Codex worker sandbox allows workspace edits with outbound network disabled. The project file supports a read-only or writable workspace, network enablement, limited or full network mode, local socket binding, and hostname allow/deny rules. For example, a project that needs to download a package can use the following committed settings.

```json
{
  "version": 1,
  "filesystem": "workspace",
  "network": {
    "enabled": true,
    "mode": "limited",
    "allow_local_binding": false,
    "domains": {"registry.npmjs.org": "allow"}
  }
}
```

The developer launcher applies the approved settings when it opens a Codex session for a worker run. An active run keeps its current permissions. For a blocked card, apply the edit before asking the Coordinator to unblock it. [Codex permission profiles](https://learn.chatgpt.com/docs/permissions)

### Publish Architect reports to a GitHub wiki

Set `wiki_repository` in the project workflow repository’s `github-app.json`, include that repository in `repositories`, and apply the revision. The App needs Contents write and the wiki must already be initialized. Keep the App private key on the host. See the [App setup guide](GITHUB_APP.md).

The Architect returns the report as Markdown. The host runner saves it locally before publishing the page and its index. If publication fails, preserve the saved file and retry the same report through the operator’s `retry-report` command after resolving the reported failure.

## Optional manifest-based projects

Existing deployments with a pinned manifest keep their multi-repository workflow. For an explicit manifest installation, use `./install.sh init ../.hermes-kanban-project-workspace --project-ref refs/remotes/origin/BRANCH`. In this mode the workspace is a separate project-definition repository and the selected ref supplies the governing documents. The following manifest settings apply to that mode.

### Adopt a trusted manifest on an existing board

Use `migrate` to adopt a project definition while keeping the existing Hermes project ID, local project slug, board, cards, and native worktrees. The trusted manifest must name the existing board and match the workspace checkout's GitHub origin. Its declared slug may differ from the installed slug. The deployment pins both values so existing Architect reports and role sessions remain discoverable under their original slug.

Fetch the governing branch without switching the workspace checkout. Ensure Git ignores `/.worktrees/` and all manifest component directories from the workspace checkout. `.git/info/exclude` is suitable for local-only patterns. Run the migration with no active card claims, manual dispatch, or role operations. An idle gateway can stay running if it started with `kanban.dispatch_in_gateway=false`.

```sh
git -C ../.hermes-kanban-project-workspace fetch origin refs/heads/project-definition:refs/remotes/origin/project-definition
./install.sh update ../.hermes-kanban-project-workspace
./install.sh migrate ../.hermes-kanban-project-workspace --project-ref refs/remotes/origin/project-definition
./install.sh check ../.hermes-kanban-project-workspace
```

Pass `--clone-components` to clone missing components from their configured source repositories. The installer verifies the origins of existing component checkouts. If adoption is interrupted, retry the same migration command. The installer continues using the original registration until it has registered the component folders and written the trusted ref and source pins.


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

For ordinary repository setup run the [guided installer](../INSTALLATION.md), or initialize explicitly from the template checkout. When setup finds a local Git checkout, it offers the path. Declining a checkout excludes it from further download choices. For downloads, select the repository and branch. The local destination is `.hermes-kanban-project-workspace/`. Use `--non-interactive` for defaults on an explicit initialization.

```sh
./install.sh init ../.hermes-kanban-project-workspace
./install.sh check ../.hermes-kanban-project-workspace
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

The root launcher calls the template’s `update.sh`, which fast-forwards its current branch from the configured upstream and applies the managed files to the bound workspace. To apply an already selected template revision directly, run `./install.sh update ../.hermes-kanban-project-workspace` from the template checkout.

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

Project setup installs two recurring Hermes cron jobs in this installation’s default profile. The Coordinator runs every 15 minutes to check quota, blockers and eligible cards. The Architect runs daily at 09:00 to review project direction and produce its report. The schedules use the default profile’s configured timezone, or the host timezone when none is configured.

After authenticating, run `hermes gateway run` in the project shell and leave it running for unattended processing. To see the next run and job ID for each role, use:

```sh
hermes -p default cron list
```

Project updates add missing default schedules. To suspend a role across updates, use `hermes -p default cron pause JOB_ID`. You can change its cadence with `hermes -p default cron edit JOB_ID --schedule '0 10 * * *'`. The installer preserves existing recurring schedules for the role scripts, including paused and customized jobs. A one-off run does not replace a recurring schedule.

## Verify template changes

Run the regression suites from the template checkout with Python from the workflow virtual environment, or another Python environment with `workflow/requirements.txt` installed. These commands create disposable Git checkouts. The second command also exercises registration and card inheritance using the installed Hermes CLI.

```bash
PYTHONPATH=workflow:scripts python3 -m unittest discover -s workflow/tests
TEST_HERMES_PROJECT_CLI=1 python3 -m unittest discover -s scripts/tests
```
