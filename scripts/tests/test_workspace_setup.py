# Copyright (c) 2026

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_project import checkout, git, install, project


import workspace_setup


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

    def push_origin(self, *, feature=False):
        source = self.root / "source"
        checkout(source, URL)
        git(source, "push", str(self.bare), "main")
        if feature:
            git(source, "checkout", "-b", "project/definition")
            manifest = {
                "version": 1,
                "slug": "example",
                "name": "Example project",
                "board": "default",
                "workspace": {"url": REPO},
                "authoritative_docs": ["HERMES.md"],
            }
            (source / project.MANIFEST_FILE).write_text(json.dumps(manifest))
            (source / "HERMES.md").write_text("Project policy on the governing feature branch.\n")
            (source / ".gitignore").write_text("/.worktrees/\n")
            git(source, "add", ".")
            git(source, "commit", "-m", "Define project on the feature branch")
            git(source, "push", str(self.bare), "project/definition")
        return source

    def test_clones_workspace_and_checks_out_the_confirmed_feature_branch(self):
        self.push_origin(feature=True)
        prompts, install_call, _, _ = self.run_wizard((REPO, ""), managed=False)
        workspace = self.parent / "Project_Workspace"
        self.assertIn(FEATURE, prompts.call_args_list[-1].args[0])
        self.assertEqual("project/definition", git(workspace, "branch", "--show-current"))
        self.assertEqual(FEATURE, git(workspace, "rev-parse", "--symbolic-full-name", "@{upstream}"))
        self.assertTrue((workspace / "HERMES.md").is_file())
        manifest, _ = project.approved_manifest(workspace, ref=FEATURE)
        install_call.assert_called_once_with(workspace, manifest, "init", False, False, FEATURE)
        self.assertFalse((self.parent / project.HOME_NAME).exists())

    def test_clone_without_manifest_explains_how_to_prepare_repository(self):
        self.push_origin()
        _, install_call, _, error = self.run_wizard(("clone", URL), status=1)
        self.assertIn("contains a committed hermes-project.json", error)
        self.assertIn("push it", error)
        self.assertEqual([self.template], list(self.parent.iterdir()))
        install_call.assert_not_called()

    def test_creates_private_repository_after_confirmation_and_pushes_seed(self):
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

        prompts, install_call, output, _ = self.run_wizard(("create", REPO, "", "", "yes"), gh=gh)
        self.assertIn("The new workspace will trust its fetched origin/main branch", output)
        workspace = self.parent / "Project_Workspace"
        self.assertIn(f"Create private GitHub repository {REPO}", prompts.call_args_list[-1].args[0])
        self.assertEqual([[
            "gh", "repo", "create", REPO, "--private", "--source", str(workspace), "--remote", "origin", "--push",
        ]], git_calls)
        manifest = json.loads(git(self.bare, "show", "refs/heads/main:hermes-project.json"))
        self.assertEqual("project_workspace", manifest["slug"])
        for path in (".gitignore", "AGENTS.md", "HERMES.md", "README.md"):
            self.assertTrue(git(self.bare, "show", f"refs/heads/main:{path}"))
        install_call.assert_called_once_with(workspace, manifest, "init", False, False, "refs/remotes/origin/main")

    def test_bound_parent_refuses_creation_before_checkout_or_gh(self):
        existing = self.parent / "Existing"
        existing.mkdir()
        with project.installation_lock(existing, external=True) as home:
            project.bind_workspace(existing, home)

        def gh(command, *args, **kwargs):
            self.fail(f"Unexpected command: {command}")

        _, install_call, _, error = self.run_wizard(("create", REPO, "", "", "yes"), status=1, gh=gh)
        self.assertIn(f"already bound to {existing}", error)
        self.assertFalse((self.parent / "Project_Workspace").exists())
        self.assertEqual("", git(self.bare, "for-each-ref"))
        install_call.assert_not_called()

    def test_declined_creation_leaves_parent_and_remote_untouched(self):
        prompts, install_call, _, error = self.run_wizard(("create", REPO, "", "", ""), status=1)
        self.assertIn("[no]", prompts.call_args_list[-1].args[0])
        self.assertIn("Installation cancelled", error)
        self.assertEqual([self.template], list(self.parent.iterdir()))
        self.assertEqual("", git(self.bare, "for-each-ref"))
        install_call.assert_not_called()
