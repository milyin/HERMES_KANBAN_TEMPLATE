# Publish project work as a GitHub App

The Coordinator publishes verified work through a GitHub App installation. The same App opens draft pull requests and publishes saved Architect reports. GitHub attributes those actions to the App bot. Pushing a Git commit preserves its recorded author and committer.

## Set up the installation

1. Create a GitHub App and install it on the selected publication repositories in your project manifest. Grant repository **Contents** and **Pull requests** read/write. Grant **Workflows** write if the project publishes changes under `.github/workflows/`.
2. Keep the PEM private key on the host. The installed helper reads `$HERMES_KANBAN_HOME/kanban-workflow/credentials/github-app.pem` inside the project shell. Use a private directory (mode `0700`) and key (mode `0600`).
3. Save `github-app.json` in the root of the installed `.hermes-kanban-project-workflow/` checkout. It holds the App’s numeric ID, bot slug, and the repository allowlist. Add `wiki_repository` when the Architect should publish to an initialized GitHub wiki on one of those repositories.

```json
{
  "app_id": "123456",
  "slug": "example-project-app",
  "repositories": ["example/workspace", "example/component"],
  "wiki_repository": "example/workspace"
}
```

The publisher reads the current `github-app.json` when it runs. Commit edits to record them in Git. The App’s GitHub installation grants, repository allowlist and project delivery rules all apply. [Project settings](PROJECT.md#edit-project-settings)

In the new installation’s project shell, provision the key using its local source path.

```sh
install -d -m 0700 "$HERMES_KANBAN_HOME/kanban-workflow/credentials"
install -m 0600 /path/to/app.pem "$HERMES_KANBAN_HOME/kanban-workflow/credentials/github-app.pem"
```

Open the project's shell and check the installation on each publication target:

```sh
python3 "$HERMES_KANBAN_HOME/kanban-workflow/github_app.py" check example/workspace
python3 "$HERMES_KANBAN_HOME/kanban-workflow/github_app.py" check example/component
```

The check requests a short-lived installation token scoped to one repository. Publication uses the configured App and stops if App authentication fails. [GitHub App installation authentication](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)

## Draft pull requests

When the developer hands off a tested commit, the Coordinator checks the target repository and base against the approved project manifest. Publication requires the same clean checkout and tested head, with the verified base unchanged on GitHub. It pushes the exact commit to `kanban/CARD_ID` and verifies that the App-authored draft has the expected base, head repository, and head commit.

If a push succeeds but the draft is missing, the Coordinator can retry the same handoff to open or recover the draft. An already verified draft can also be reused on retry. A conflicting branch, a pull request from another author, or a pull request already marked ready blocks draft publication and leaves it for reconciliation.

## Architect reports

The Architect runner saves reports locally before attempting publication. With a wiki destination the App publishes the page and updates the Architect-Reports index. With a manifest report destination the App creates the report in the workspace repository at the configured `report_path` on its approved `base_branch` and verifies the exact bytes on GitHub. Retrying identical bytes at the same path returns a verified, commit-specific GitHub link. A different file at that path is preserved. [GitHub repository contents API](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents)
