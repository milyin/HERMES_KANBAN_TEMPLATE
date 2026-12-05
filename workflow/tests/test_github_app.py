# Copyright (c) 2026

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

import github_app
import workprompts
from worker_github import developer_environment


REPO = "example/component"
CONFIG = {"app_id": "123", "slug": "example-app", "repositories": [REPO]}


class GitHubAppTest(unittest.TestCase):
    def set_up_bound_project(self, root):
        root = Path(root).resolve()
        home = root / ".hermes-local"
        checkout = workprompts.initialize(root / ".hermes-kanban-project-workflow")
        workprompts.register(home, checkout)
        settings = checkout / "github-app.yaml"
        settings.write_text(json.dumps(CONFIG))
        return home, settings

    def test_explicit_legacy_config_remains_available_to_unbound_install(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"HERMES_KANBAN_HOME": temporary}):
            path = Path(temporary) / "explicit-config.json"
            legacy = {**CONFIG, "private_key": str(path.with_suffix(".pem"))}
            path.touch(mode=0o600)
            path.write_text(json.dumps(legacy))
            self.assertEqual(legacy, github_app.load_config(path))

    def test_bound_install_does_not_fall_back_to_legacy_configs(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, settings = self.set_up_bound_project(temporary)
            settings.unlink()
            legacy = {**CONFIG, "private_key": str(home / "legacy.pem")}
            deployed = home / "kanban-workflow/github-app.yaml"
            explicit = home / "explicit-config.json"
            for path in (deployed, explicit):
                path.touch(mode=0o600)
                path.write_text(json.dumps(legacy))
            with patch.dict(os.environ, {"HERMES_KANBAN_HOME": str(home)}):
                with self.assertRaisesRegex(ValueError, "has no github-app.yaml"):
                    github_app.load_config(deployed)
                with self.assertRaisesRegex(ValueError, "bound project workflow checkout"):
                    github_app.load_config(explicit)

    def test_bound_config_requires_private_credentials_outside_git(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, settings = self.set_up_bound_project(temporary)
            path = home / "kanban-workflow/github-app.yaml"
            key = home / github_app.PROJECT_KEY
            with self.assertRaisesRegex(ValueError, "host-only file"):
                github_app.load_config(path)
            key.parent.mkdir(mode=0o700)
            key.touch()
            key.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode 0600"):
                github_app.load_config(path)
            key.unlink()
            repository_key = settings.with_suffix(".pem")
            repository_key.touch(mode=0o600)
            key.symlink_to(repository_key)
            with self.assertRaisesRegex(ValueError, "regular file"):
                github_app.load_config(path)
            key.unlink()
            os.link(repository_key, key)
            with self.assertRaisesRegex(ValueError, "without hard links"):
                github_app.load_config(path)
            key.unlink()
            key.touch(mode=0o600)
            key.parent.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "mode 0700"):
                github_app.load_config(path)
            key.parent.chmod(0o700)
            self.assertEqual(str(key), github_app.load_config(path)["private_key"])
            subprocess.run(["git", "init", "--quiet", "--template=", str(home.parent)], check=True)
            with self.assertRaisesRegex(ValueError, "outside Git"):
                github_app.load_config(path)

    def test_requests_only_selected_repository_and_permissions(self):
        with patch.object(github_app, "sign", return_value="jwt"), patch.object(github_app, "api", side_effect=[
            {"slug": "example-app"},
            {"app_slug": "example-app", "id": 8},
            {"token": "app-token", "permissions": {"contents": "write"}},
        ]) as api:
            token = github_app.installation_token(CONFIG, REPO, required_permissions=("contents",))
        self.assertEqual("app-token", token)
        api.assert_called_with("/app/installations/8/access_tokens", "jwt", {
            "repositories": ["component"], "permissions": {"contents": "write"},
        })

    def test_disallowed_repo_stops_before_signing(self):
        with patch.object(github_app, "sign") as sign, self.assertRaisesRegex(ValueError, "allowlist"):
            github_app.installation_token(CONFIG, "other/repo")
        sign.assert_not_called()

    def test_developer_auth_groups_only_card_repositories_by_installation(self):
        repositories = [REPO, "example/server", "second/library"]
        permissions = {"contents": "write", "pull_requests": "write"}
        with patch.object(github_app, "sign", return_value="jwt"), patch.object(github_app, "api", side_effect=[
            {"slug": "example-app"},
            {"app_slug": "example-app", "id": 8},
            {"app_slug": "example-app", "id": 8},
            {"app_slug": "example-app", "id": 9, "permissions": {"workflows": "write"}},
            {"token": "app-eight", "permissions": permissions},
            {"token": "app-nine", "permissions": {**permissions, "workflows": "write"}},
        ]) as api:
            tokens = github_app.developer_tokens({**CONFIG, "repositories": repositories + ["example/unrelated"]},
                                                repositories)
        self.assertEqual({REPO: "app-eight", "example/server": "app-eight", "second/library": "app-nine"}, tokens)
        self.assertEqual(api.call_args_list[-2:], [
            call("/app/installations/8/access_tokens", "jwt", {"repositories": ["component", "server"],
                                                              "permissions": permissions}),
            call("/app/installations/9/access_tokens", "jwt", {"repositories": ["library"],
                                                              "permissions": {**permissions, "workflows": "write"}}),
        ])

    def test_developer_commands_receive_app_auth_and_git_does_not_send_it_to_other_repositories(self):
        with patch.object(github_app, "load_config", return_value=CONFIG), \
                patch.object(github_app, "developer_tokens", return_value={REPO: "fixture-token"}), \
                developer_environment({"PATH": os.environ["PATH"]}, [REPO]) as env:
            self.assertEqual("fixture-token", env["GH_TOKEN"])
            config = Path(env["GH_CONFIG_DIR"])
            self.assertTrue(config.is_dir())
            git = ["git", "config", "--get-urlmatch", "http.extraHeader"]
            scoped = subprocess.run([*git, f"https://github.com/{REPO}.git"], env=env, text=True, capture_output=True)
            unrelated = subprocess.run([*git, f"https://github.com/{REPO}-another.git"], env=env, capture_output=True)
            self.assertEqual(0, scoped.returncode)
            self.assertIn("Authorization: Basic ", scoped.stdout)
            self.assertEqual(1, unrelated.returncode)
        self.assertFalse(config.exists())

    def test_ordinary_gh_dispatches_to_the_matching_app_installation(self):
        with tempfile.TemporaryDirectory() as path:
            binary = Path(path) / "gh"
            binary.write_text('#!/bin/sh\nprintf "%s\\n" "$GH_TOKEN" "$@"\n')
            binary.chmod(0o700)
            tokens = {REPO: "first-token", "second/library": "second-token"}
            with patch.object(github_app, "load_config", return_value=CONFIG), \
                    patch.object(github_app, "developer_tokens", return_value=tokens), \
                    developer_environment({"PATH": path + os.pathsep + os.environ["PATH"]}, list(tokens)) as env:
                for args in (["pr", "edit", "7", "--repo", "second/library"],
                             ["pr", "view", "https://github.com/second/library/pull/7"],
                             ["api", "repos/second/library/pulls/7"]):
                    output = subprocess.check_output(["gh", *args], env=env, text=True).splitlines()
                    self.assertEqual(["second-token", *args], output)

    def test_worker_stops_before_opening_credentials(self):
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_123"}):
            with self.assertRaisesRegex(ValueError, "outside the worker"):
                github_app.load_config("/nonexistent/config")

    def test_publication_callback_accepts_the_developer_terminal_environment(self):
        with patch.dict(os.environ, {"HERMES_DELEGATED_CHILD_CONTEXT": "/project/.hermes-local"}):
            with github_app.app_callback():
                github_app.host_only()
            with self.assertRaisesRegex(ValueError, "outside the worker"):
                github_app.host_only()

    def test_github_cli_receives_only_app_authentication(self):
        personal = {
            "GH_TOKEN": "personal", "GITHUB_TOKEN": "personal2", "GH_CONFIG_DIR": "/personal",
            "GH_ENTERPRISE_TOKEN": "personal3", "GH_DEBUG": "api", "HTTPS_PROXY": "http://proxy.test",
        }
        with patch.dict(os.environ, personal), patch.object(github_app, "installation_token", return_value="app-token"), \
                patch.object(github_app, "run", return_value="") as run:
            github_app.gh(CONFIG, REPO, ["pr", "ready", "8"])
        args = run.call_args.args[0]
        env = run.call_args.kwargs["env"]
        self.assertEqual(["gh", "pr", "ready", "8", "--repo", REPO], args)
        self.assertEqual("app-token", env["GH_TOKEN"])
        self.assertNotEqual("/personal", env["GH_CONFIG_DIR"])
        for key in personal.keys() - {"GH_TOKEN", "GH_CONFIG_DIR"}:
            self.assertNotIn(key, env)
        self.assertNotIn("app-token", args)

    def test_merge_requires_exact_head_and_known_method(self):
        invalid = [
            ["pr", "merge", "8", "--squash"],
            ["pr", "merge", "8", "--admin", "--match-head-commit", "a" * 40],
            ["pr", "ready", "https://github.com/elsewhere/project/pull/8"],
        ]
        for args in invalid:
            with self.subTest(args=args), patch.object(github_app, "installation_token") as token:
                with self.assertRaises(ValueError):
                    github_app.gh(CONFIG, REPO, args)
                token.assert_not_called()

    def test_legacy_issue_close_uses_scoped_app_authentication(self):
        args = ["issue", "close", "8", "--reason", "completed"]
        with patch.object(github_app, "installation_token", return_value="app-token") as token, \
                patch.object(github_app, "run", return_value="") as run:
            github_app.gh(CONFIG, REPO, args)
        token.assert_called_once_with(CONFIG, REPO, required_permissions=("issues",))
        self.assertEqual(["gh", *args, "--repo", REPO], run.call_args.args[0])

    def test_legacy_push_checks_checkout_rewrites_before_authentication(self):
        with patch.object(github_app, "run", return_value="git@example.test:example/component"), \
                patch.object(github_app, "installation_token") as token:
            with self.assertRaisesRegex(ValueError, "rewrites"):
                github_app.push(CONFIG, REPO, "a" * 40, "kanban/t_a")
        token.assert_not_called()

    def test_legacy_run_captures_output_for_existing_host_tools(self):
        with patch.object(github_app.subprocess, "run", return_value=github_app.subprocess.CompletedProcess(
                ["git"], 0, stdout="sample\n", stderr="")):
            self.assertEqual("sample", github_app.run(["git"], env={}, capture=True))
            self.assertIsNone(github_app.run(["git"], env={}))

    def test_push_is_exact_nonforced_and_isolated_from_candidate_config(self):
        candidate = "a" * 40
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp)
            common = checkout / ".git"
            (common / "objects").mkdir(parents=True)
            with patch.dict(os.environ, {"GIT_TRACE_CURL": "1", "GIT_CONFIG_COUNT": "2",
                                         "HTTPS_PROXY": "http://proxy.test", "GH_TOKEN": "personal"}), \
                    patch.object(github_app, "run", side_effect=[str(common), "", ""]) as run:
                github_app.push_candidate(checkout, REPO, candidate, "kanban/t_a", "app-token")
            args = run.call_args.args[0]
            env = run.call_args.kwargs["env"]
            self.assertEqual(["--", f"https://github.com/{REPO}.git", f"{candidate}:refs/heads/kanban/t_a"], args[-3:])
            self.assertTrue(all("force" not in arg and "app-token" not in arg for arg in args))
            self.assertNotEqual(str(checkout), args[2])
            self.assertEqual(str(common / "objects"), env["GIT_ALTERNATE_OBJECT_DIRECTORIES"])
            self.assertTrue(env["HERMES_APP_GIT_HEADER"].startswith("Authorization: Basic "))
            for key in ("GIT_TRACE_CURL", "GIT_CONFIG_COUNT", "HTTPS_PROXY", "GH_TOKEN"):
                self.assertNotIn(key, env)
