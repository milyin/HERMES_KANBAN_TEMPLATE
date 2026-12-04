# Publish project work as a GitHub App

The Coordinator publishes verified work through a GitHub App installation. The same App opens draft pull requests and publishes saved Architect reports. GitHub attributes those actions to the App bot. Pushing a Git commit preserves its recorded author and committer.

## Set up the installation

During interactive installation, choose to create an App, configure an existing App, or skip. If the workflow checkout already has App settings, choose `import` to supply a PEM without reentering them. Rerun `./install.sh init` in the installed template checkout to add or change an App later. Skipping keeps an existing configuration. Basic Kanban cards and local reports work without an App. The wizard guides you through GitHub in your browser. Updates and non-interactive installs skip the wizard.

1. Register an App under your account or organization, or open the settings for an existing App. Leave webhooks inactive for this workflow. Grant repository **Contents** and **Pull requests** read/write for draft PR publication. Grant **Workflows** write if the App publishes changes under `.github/workflows/`. Architect report publication uses **Contents** write. [Register a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)
2. In the App settings, choose **Install App** and **Only select repositories**. Select the repositories the workflow will publish to, including the report destination if you use one. [Install your own GitHub App](https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app)
3. Generate or locate a PEM private key for the App. In the current GitHub interface, open **Credentials** → **Key pairs** and choose **New key**. Your GitHub account handles registration and installation in the browser. At runtime, the Hermes host uses the key to sign a JWT and request short-lived installation tokens. [Manage App private keys](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps) · [Authenticate as an App installation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)
4. Return to the wizard and enter the App ID, slug and allowed repositories. Give it the path to a PEM already on the Hermes host, or defer key setup. If your browser downloaded the PEM to another machine, transfer it to the host before importing it. Keep the key outside Git and enter only its path. App publication becomes available once the host has a valid key and GitHub grants access.

The wizard saves only the public settings to `github-app.yaml` at the root of the installed `.hermes-kanban-project-workflow/` checkout and commits the edit locally. The slug omits the `[bot]` suffix. Set `wiki_repository` to an initialized GitHub wiki’s repository and include it in `repositories` to publish Architect reports there.

```yaml
app_id: "123456"
slug: example-project-app
repositories: [example/workspace, example/component]
wiki_repository: example/workspace
```

The publisher reads the current `github-app.yaml` when it runs. Commit edits to record them in Git. The App’s GitHub installation grants, repository allowlist and project delivery rules all apply. [Project settings](PROJECT.md#edit-project-settings)

If you deferred the key, rerun interactive `init` and choose `import`. You can also provision it manually from a local PEM in the project shell. The installer stores imported keys in the same private host directory (mode `0700`) with file mode `0600`.

```sh
install -d -m 0700 "$HERMES_KANBAN_HOME/kanban-workflow/credentials"
install -m 0600 /path/to/app.pem "$HERMES_KANBAN_HOME/kanban-workflow/credentials/github-app.pem"
```

From the project shell, check the installation on each PR publication target.

```sh
"$HERMES_HOME/workflow-venv/bin/python" "$HERMES_HOME/kanban-workflow/github_app.py" check example/workspace
"$HERMES_HOME/workflow-venv/bin/python" "$HERMES_HOME/kanban-workflow/github_app.py" check example/component
```

The check requests a short-lived installation token with Contents and Pull requests write access scoped to one repository. Publication uses the configured App and stops if App authentication fails.

## Draft pull requests

When the developer hands off a tested commit, the Coordinator checks the target repository and base against the approved project manifest. Publication requires the same clean checkout and tested head, with the verified base unchanged on GitHub. It pushes the exact commit to `kanban/CARD_ID` and verifies that the App-authored draft has the expected base, head repository, and head commit.

If a push succeeds but the draft is missing, the Coordinator can retry the same handoff to open or recover the draft. An already verified draft can also be reused on retry. A conflicting branch, a pull request from another author, or a pull request already marked ready blocks draft publication and leaves it for reconciliation.

## Architect reports

The Architect runner saves reports locally before attempting publication. With a wiki destination the App publishes the page and updates the Architect-Reports index. With a manifest report destination the App creates the report in the workspace repository at the configured `report_path` on its approved `base_branch` and verifies the exact bytes on GitHub. Retrying identical bytes at the same path returns a verified, commit-specific GitHub link. A different file at that path is preserved. [GitHub repository contents API](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents)
