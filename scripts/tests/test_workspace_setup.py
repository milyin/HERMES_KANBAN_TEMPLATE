# Copyright (c) 2026

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_project import checkout, git, install, project


import workspace_setup
import workprompts


REPO = "Example/Project_Workspace"
URL = f"https://github.com/{REPO}.git"
FEATURE = "refs/remotes/origin/project/definition"


class WorkspaceSetupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.parent = self.root / "deployment"
        self.template = self.parent / "template"
        self.template.mkdir(parents=True)
        self.bare = self.root / "remote.git"
        self.bare.mkdir()
        git(self.bare, "init", "--bare", "-b", "main")
        self.env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.bare.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": URL,
            "GIT_AUTHOR_NAME": "Hermes test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Hermes test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "HERMES_INSTALL_PARENT": str(self.parent),
        }

    def run_wizard(self, answers, *, status=0, gh=None, managed=True):
        out = StringIO()
        err = StringIO()
        with ExitStack() as stack:
            env = self.env if managed else {**self.env, "HERMES_INSTALL_PARENT": ""}
            stack.enter_context(patch.dict(os.environ, env))
            stack.enter_context(patch.object(install, "TEMPLATE", self.template))
            stack.enter_context(patch.object(sys.stdin, "isatty", return_value=True))
            prompts = stack.enter_context(patch("builtins.input", side_effect=answers))
            install_call = stack.enter_context(patch.object(install, "install"))
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            if gh is not None:
                stack.enter_context(patch.object(workspace_setup.shutil, "which", return_value="gh"))
                stack.enter_context(patch.object(workspace_setup.subprocess, "run", side_effect=gh))
            self.assertEqual(status, install.main([]), err.getvalue())
        return prompts, install_call, out.getvalue(), err.getvalue()

    def run_download(self, answers):
        out = StringIO()
        err = StringIO()
        with patch.dict(os.environ, self.env), patch("builtins.input", side_effect=answers) as prompts:
            with redirect_stdout(out), redirect_stderr(err):
                destination = workspace_setup.clone_workspace(
                    self.parent, URL, install.select_download_ref,
                )
        return prompts, destination, out.getvalue(), err.getvalue()

    def push_origin(self, *, feature=False):
        source = self.root / "source"
        checkout(source, URL)
        git(source, "push", str(self.bare), "main")
        if feature:
            git(source, "checkout", "-b", "project/definition")
            (source / "AGENTS.md").write_text("Guidance on this branch.\n")
            git(source, "add", "AGENTS.md")
            git(source, "commit", "-m", "Add ordinary workspace guidance")
            git(source, "push", str(self.bare), "project/definition")
        return source

    def test_clones_workspace_and_checks_out_the_confirmed_feature_branch(self):
        self.push_origin(feature=True)
        prompts, install_call, _, _ = self.run_wizard((REPO, "project/definition"), managed=False)
        workspace = self.parent / project.WORKSPACE_NAME
        self.assertEqual(2, prompts.call_count)
        self.assertIn("Git branch to check out [main]", prompts.call_args_list[-1].args[0])
        self.assertEqual("project/definition", git(workspace, "branch", "--show-current"))
        self.assertEqual(FEATURE, git(workspace, "rev-parse", "--symbolic-full-name", "@{upstream}"))
        self.assertTrue((workspace / "AGENTS.md").is_file())
        install_call.assert_called_once_with(workspace, None, "init", False, False, None, workprompts=None)
        self.assertFalse((self.parent / project.HOME_NAME).exists())

    def test_clones_plain_default_branch_without_scaffolding(self):
        self.push_origin()
        prompts, install_call, _, _ = self.run_wizard(("clone", URL, ""))
        self.assertIn("Git branch to check out [main]", prompts.call_args_list[-1].args[0])
        workspace = self.parent / project.WORKSPACE_NAME
        self.assertEqual("main", git(workspace, "branch", "--show-current"))
        self.assertEqual("", git(workspace, "ls-files"))
        install_call.assert_called_once_with(workspace, None, "init", False, False, None, workprompts=None)

    def test_clones_empty_repository_without_branch_prompt(self):
        prompts, install_call, output, _ = self.run_wizard((REPO,))
        workspace = self.parent / project.WORKSPACE_NAME
        self.assertEqual(1, prompts.call_count)
        self.assertIn("has no branches yet", output)
        self.assertTrue((workspace / ".git").is_dir())
        install_call.assert_called_once_with(workspace, None, "init", False, False, None, workprompts=None)

    def test_fixed_workspace_reuses_empty_directory_and_allows_feature_choice(self):
        self.push_origin(feature=True)
        workspace = self.parent / project.WORKSPACE_NAME
        workspace.mkdir(mode=0o700)

        prompts, install_call, _, _ = self.run_wizard((REPO, "project/definition"))

        self.assertIn("Git branch to check out [main]", prompts.call_args_list[-1].args[0])
        self.assertEqual("project/definition", git(workspace, "branch", "--show-current"))
        self.assertEqual(0o700, workspace.stat().st_mode & 0o777)
        install_call.assert_called_once_with(workspace, None, "init", False, False, None, workprompts=None)

    def test_matching_download_reuses_dirty_single_branch_checkout_and_fetches_new_default(self):
        source = self.push_origin(feature=True)
        workspace = self.parent / project.WORKSPACE_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--single-branch", "--branch", "main", URL, str(workspace))
        (workspace / "unfinished.txt").write_text("unfinished local work\n")
        original_head = git(workspace, "rev-parse", "HEAD")
        original_status = git(workspace, "status", "--porcelain")
        git(source, "switch", "main")
        git(source, "cherry-pick", "project/definition")
        git(source, "push", str(self.bare), "main")
        git(self.bare, "symbolic-ref", "HEAD", "refs/heads/project/definition")

        prompts, destination, output, _ = self.run_download(("",))

        self.assertEqual(workspace, destination)
        self.assertIn(f"Fetching origin branches in the existing checkout at {workspace}", output)
        self.assertIn("the checkout has local changes", output)
        self.assertIn("[project/definition]", prompts.call_args_list[-1].args[0])
        self.assertEqual("main", git(workspace, "branch", "--show-current"))
        self.assertEqual(original_head, git(workspace, "rev-parse", "HEAD"))
        self.assertEqual(original_status, git(workspace, "status", "--porcelain"))
        self.assertEqual("unfinished local work\n", (workspace / "unfinished.txt").read_text())

    def test_clean_matching_checkout_can_switch_to_a_feature_without_ignore_rules(self):
        source = self.push_origin(feature=True)
        workspace = self.parent / project.WORKSPACE_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--single-branch", "--branch", "main", URL, str(workspace))
        git(workspace, "update-ref", "refs/remotes/origin/obsolete", "HEAD")
        git(workspace, "config", "fetch.pruneTags", "true")
        git(workspace, "tag", "keep-local-tag")
        main_head = git(workspace, "rev-parse", "HEAD")
        self.assertFalse((workspace / ".gitignore").exists())

        _, destination, output, _ = self.run_download(("project/definition",))

        self.assertEqual(workspace, destination)
        self.assertEqual("project/definition", git(workspace, "branch", "--show-current"), output)
        self.assertEqual(git(source, "rev-parse", "HEAD"), git(workspace, "rev-parse", "HEAD"))
        self.assertEqual(main_head, git(workspace, "rev-parse", "main"))
        self.assertEqual("", git(workspace, "for-each-ref", "refs/remotes/origin/obsolete"))
        self.assertEqual(main_head, git(workspace, "rev-parse", "keep-local-tag"))
        self.assertFalse((workspace / ".gitignore").exists())

    def test_existing_feature_is_fast_forwarded_without_discarding_divergent_work(self):
        source = self.push_origin(feature=True)
        workspace = self.parent / project.WORKSPACE_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--single-branch", "--branch", "main", URL, str(workspace))
        git(workspace, "switch", "-c", "project/definition")
        _, destination, _, _ = self.run_download(("project/definition",))
        self.assertEqual(workspace, destination)
        self.assertEqual(git(source, "rev-parse", "HEAD"), git(workspace, "rev-parse", "HEAD"))

        # Make the local branch diverge independently from the remote.
        (workspace / "AGENTS.md").unlink()
        git(workspace, "add", "-u")
        git(workspace, "-c", "user.name=Test", "-c", "user.email=test@example.com",
            "commit", "-m", "Local development")
        original_head = git(workspace, "rev-parse", "HEAD")
        (source / "AGENTS.md").write_text("New remote guidance.\n")
        git(source, "commit", "-am", "Advance the remote feature")
        git(source, "push", str(self.bare), "project/definition")

        _, destination, output, _ = self.run_download(("project/definition",))
        self.assertEqual(workspace, destination)

        self.assertIn("has commits outside its fetched origin branch", output)
        self.assertEqual(original_head, git(workspace, "rev-parse", "HEAD"))

    def test_feature_switch_does_not_overwrite_ignored_local_files(self):
        source = self.push_origin(feature=True)
        git(source, "switch", "main")
        (source / ".gitignore").write_text("/local-settings\n")
        git(source, "add", ".gitignore")
        git(source, "commit", "-m", "Ignore a local settings file")
        git(source, "push", str(self.bare), "main")
        git(source, "switch", "project/definition")
        (source / "local-settings").write_text("feature settings")
        git(source, "add", "local-settings")
        git(source, "commit", "-m", "Track settings in the feature branch")
        git(source, "push", str(self.bare), "project/definition")
        workspace = self.parent / project.WORKSPACE_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--single-branch", "--branch", "main", URL, str(workspace))
        (workspace / "local-settings").write_text("user settings")
        self.assertEqual("", git(workspace, "status", "--porcelain"))

        _, destination, output, _ = self.run_download(("project/definition",))
        self.assertEqual(workspace, destination)

        self.assertIn("would be overwritten", output)
        self.assertEqual("main", git(workspace, "branch", "--show-current"))
        self.assertEqual("user settings", (workspace / "local-settings").read_text())

    def test_occupied_fixed_workspace_is_never_overwritten(self):
        self.push_origin(feature=True)
        workspace = self.parent / project.WORKSPACE_NAME
        for mode in ("files", "other Git repository"):
            with self.subTest(mode=mode):
                if mode == "files":
                    workspace.mkdir()
                    (workspace / "keep").write_text("preserved")
                else:
                    (workspace / "keep").unlink()
                    checkout(workspace, "https://github.com/Other/Project_Workspace.git")
                with self.assertRaisesRegex(ValueError, "occupied by a different checkout or files"):
                    self.run_download(())
                if mode == "files":
                    self.assertEqual("preserved", (workspace / "keep").read_text())
                else:
                    self.assertEqual("https://github.com/Other/Project_Workspace.git",
                                     git(workspace, "config", "remote.origin.url"))
                self.assertEqual([workspace], list(self.parent.glob(f"{project.WORKSPACE_NAME}*")))

    def test_declined_matching_checkout_is_excluded_before_download_inspects_it(self):
        self.push_origin(feature=True)
        declined = self.parent / "Unbound Project Checkout"
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--branch", "project/definition", URL, str(declined))
        (declined / "AGENTS.md").write_text("operator's unfinished text")
        original_refs = git(declined, "for-each-ref")
        self.assertFalse((declined / ".git" / "FETCH_HEAD").exists())

        with patch.object(workspace_setup, "validate_download_checkout",
                          wraps=workspace_setup.validate_download_checkout) as inspect:
            prompts, install_call, _, error = self.run_wizard(("no", REPO, ""))

        self.assertTrue(all(call.args[0] != declined for call in inspect.call_args_list))
        self.assertEqual("", error)
        self.assertIn("Git branch to check out", prompts.call_args_list[2].args[0])
        self.assertEqual(original_refs, git(declined, "for-each-ref"))
        self.assertFalse((declined / ".git" / "FETCH_HEAD").exists())
        self.assertEqual("operator's unfinished text", (declined / "AGENTS.md").read_text())
        self.assertEqual(self.parent / project.WORKSPACE_NAME, install_call.call_args.args[0])

    def test_linked_source_import_has_its_own_git_directory_and_preserves_branch(self):
        source = self.push_origin(feature=True)
        linked = self.root / "linked checkout"
        git(source, "worktree", "add", "-b", "local-feature", str(linked), "HEAD")
        original = git(linked, "rev-parse", "HEAD")
        (linked / "AGENTS.md").write_text("Uncommitted work in the linked checkout.\n")
        with redirect_stdout(StringIO()):
            destination = workspace_setup.import_workspace(self.parent, linked)
        self.assertEqual(self.parent / project.WORKSPACE_NAME, destination)
        self.assertEqual("local-feature", git(destination, "branch", "--show-current"))
        self.assertEqual(original, git(destination, "rev-parse", "HEAD"))
        self.assertEqual("Guidance on this branch.\n", (destination / "AGENTS.md").read_text())
        self.assertEqual("Uncommitted work in the linked checkout.\n", (linked / "AGENTS.md").read_text())
        self.assertEqual(str(destination / ".git"),
                         git(destination, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.assertEqual(str(source / ".git"),
                         git(linked, "rev-parse", "--path-format=absolute", "--git-common-dir"))

    def test_fixed_destination_cannot_reuse_an_attached_worktree(self):
        source = self.push_origin()
        destination = self.parent / project.WORKSPACE_NAME
        git(source, "worktree", "add", "--detach", str(destination), "HEAD")
        original = (destination / ".git").read_bytes()
        _, install_call, _, error = self.run_wizard(("yes",), status=1)
        self.assertIn("independent Git checkout", error)
        install_call.assert_not_called()
        self.assertEqual(original, (destination / ".git").read_bytes())

    def test_declined_fixed_workspace_is_not_refetched_or_replaced(self):
        self.push_origin()
        workspace = self.parent / project.WORKSPACE_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", URL, str(workspace))
        original = git(workspace, "rev-parse", "HEAD")
        _, install_call, _, error = self.run_wizard(("no", REPO), status=1)
        self.assertIn("already contains a checkout", error)
        self.assertFalse((workspace / ".git/FETCH_HEAD").exists())
        self.assertEqual(original, git(workspace, "rev-parse", "HEAD"))
        install_call.assert_not_called()

    def test_missing_trusted_ref_is_fetched_without_switching_workspace_checkout(self):
        self.push_origin(feature=True)
        workspace = self.parent / "workspace"
        ref = "refs/remotes/origin/project/definition"
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--single-branch", "--branch", "main", "--", URL, str(workspace))
            original = git(workspace, "rev-parse", "HEAD")
            self.assertEqual("", git(workspace, "for-each-ref", ref))
            install.ensure_project_ref(workspace, ref)
        self.assertEqual("main", git(workspace, "branch", "--show-current"))
        self.assertEqual(original, git(workspace, "rev-parse", "HEAD"))
        self.assertTrue(git(workspace, "for-each-ref", ref))

    def test_interactive_prompts_lookup_accepts_owner_repo_and_preserves_relative_paths(self):
        self.assertEqual(URL, workspace_setup.workprompts_request(REPO, github_shorthand=True))
        for value in ("./prompts", "../prompts"):
            with self.subTest(value=value):
                self.assertEqual(Path(value).absolute(), workspace_setup.workprompts_request(value, github_shorthand=True))
        self.assertEqual(Path("Prompts"), workspace_setup.workprompts_request("Prompts", github_shorthand=True))
        self.assertEqual(Path(REPO), workspace_setup.workprompts_request(REPO))

    def test_downloads_workflow_prompts_to_the_fixed_path_and_selected_branch(self):
        source = self.push_origin(feature=True)
        workprompts.initialize(source)
        git(source, "push", str(self.bare), "project/definition")
        workspace = self.parent / "Source Project"
        checkout(workspace, "https://github.com/example/workspace.git")
        home = self.parent / project.HOME_NAME
        destination = self.parent / install.WORKPROMPTS_NAME
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, self.env))
            stack.enter_context(patch.object(install, "TEMPLATE", self.template))
            prompt = stack.enter_context(patch("builtins.input", side_effect=(URL, "project/definition")))
            stack.enter_context(redirect_stdout(StringIO()))
            self.assertEqual(destination, install.configure_workprompts(workspace, home, None, interactive=True))
        self.assertIn(f"Project workflow prompts source (optional) [{destination}]", prompt.call_args_list[0].args[0])
        self.assertIn("Git branch for the project workflow prompts [main]", prompt.call_args_list[1].args[0])
        self.assertEqual(destination, workprompts.registered_repository(home))
        self.assertEqual("project/definition", git(destination, "branch", "--show-current"))
        self.assertEqual(git(source, "rev-parse", "HEAD"), git(destination, "rev-parse", "HEAD"))

    def test_noninteractive_prompts_ssh_clone_uses_remote_head(self):
        source = self.push_origin(feature=True)
        workprompts.initialize(source)
        git(source, "push", str(self.bare), "project/definition")
        git(self.bare, "symbolic-ref", "HEAD", "refs/heads/project/definition")
        workspace = self.parent / "Example"
        checkout(workspace, "https://github.com/example/workspace.git")
        home = self.parent / project.HOME_NAME
        url = f"git@github.com:{REPO}.git"
        destination = self.parent / install.WORKPROMPTS_NAME
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {**self.env, "GIT_CONFIG_VALUE_0": url}))
            stack.enter_context(patch.object(install, "TEMPLATE", self.template))
            prompt = stack.enter_context(patch("builtins.input"))
            stack.enter_context(redirect_stdout(StringIO()))
            self.assertEqual(destination, install.configure_workprompts(workspace, home, url, interactive=False))
        prompt.assert_not_called()
        self.assertEqual("project/definition", git(destination, "branch", "--show-current"))
        self.assertEqual(url, git(destination, "config", "--local", "--get", "remote.origin.url"))

    def test_reuses_matching_prompts_checkout_without_fetching_or_switching(self):
        source = self.push_origin(feature=True)
        workprompts.initialize(source)
        git(source, "push", str(self.bare), "project/definition")
        workspace = self.parent / "Example"
        checkout(workspace, "https://github.com/example/workspace.git")
        home = self.parent / project.HOME_NAME
        destination = self.parent / install.WORKPROMPTS_NAME
        with patch.dict(os.environ, self.env):
            git(self.parent, "clone", "--branch", "project/definition", URL, str(destination))
        (destination / "architect.md").write_text("In-progress prompt edits\n")
        (destination / "private-notes").write_text("Operator's untracked notes\n")
        before_status = git(destination, "status", "--porcelain")
        before_head = git(destination, "rev-parse", "HEAD")
        with patch.object(install, "TEMPLATE", self.template), patch("builtins.input", return_value="") as prompt:
            with redirect_stdout(StringIO()):
                self.assertEqual(destination, install.configure_workprompts(workspace, home, URL, interactive=True))
        prompt.assert_not_called()
        self.assertFalse((destination / ".git" / "FETCH_HEAD").exists())
        self.assertEqual("project/definition", git(destination, "branch", "--show-current"))
        self.assertEqual(before_status, git(destination, "status", "--porcelain"))
        self.assertEqual(before_head, git(destination, "rev-parse", "HEAD"))
        self.assertEqual("In-progress prompt edits\n", (destination / "architect.md").read_text())
        self.assertEqual("Operator's untracked notes\n", (destination / "private-notes").read_text())

    def test_creates_private_repository_after_confirmation_and_pushes_empty_commit(self):
        run = subprocess.run
        git_calls = []

        def gh(command, *args, **kwargs):
            if command[0] != "gh":
                return run(command, *args, **kwargs)
            git_calls.append(command)
            workspace = Path(command[command.index("--source") + 1])
            git(workspace, "remote", "add", "origin", URL)
            git(workspace, "push", "-u", "origin", "main")
            return subprocess.CompletedProcess(command, 0)

        prompts, install_call, output, _ = self.run_wizard(("create", REPO, "", "yes"), gh=gh)
        self.assertIn("The initial empty commit gives Git a starting point", output)
        workspace = self.parent / project.WORKSPACE_NAME
        self.assertIn(f"Create private GitHub repository {REPO}", prompts.call_args_list[-1].args[0])
        self.assertEqual([[
            "gh", "repo", "create", REPO, "--private", "--source", str(workspace), "--remote", "origin", "--push",
        ]], git_calls)
        self.assertEqual("", git(self.bare, "ls-tree", "--name-only", "refs/heads/main"))
        self.assertEqual("Initialize repository", git(self.bare, "log", "-1", "--format=%s", "refs/heads/main"))
        install_call.assert_called_once_with(workspace, None, "init", False, False, None, workprompts=None)

    def test_bound_parent_refuses_creation_before_checkout_or_gh(self):
        existing = self.parent / "Existing"
        existing.mkdir()
        with project.installation_lock(existing, external=True) as home:
            project.bind_workspace(existing, home)

        def gh(command, *args, **kwargs):
            self.fail(f"Unexpected command: {command}")

        _, install_call, _, error = self.run_wizard(("create", REPO, "", "yes"), status=1, gh=gh)
        self.assertIn(f"already bound to {existing}", error)
        self.assertFalse((self.parent / project.WORKSPACE_NAME).exists())
        self.assertEqual("", git(self.bare, "for-each-ref"))
        install_call.assert_not_called()

    def test_declined_creation_leaves_parent_and_remote_untouched(self):
        prompts, install_call, _, error = self.run_wizard(("create", REPO, "", ""), status=1)
        self.assertIn("[no]", prompts.call_args_list[-1].args[0])
        self.assertIn("Installation cancelled", error)
        self.assertEqual([self.template], list(self.parent.iterdir()))
        self.assertEqual("", git(self.bare, "for-each-ref"))
        install_call.assert_not_called()
