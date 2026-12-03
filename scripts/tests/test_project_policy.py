# Copyright (c) 2026

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parent / "workflow")]

import github_app
import project_policy
import worker_sandbox
import workprompts


APP = {"app_id": 1234, "slug": "workflow-app", "repositories": ["Example/Project"],
       "wiki_repository": "Example/Project"}


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=Operator", "-c", "user.email=operator@example.test",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


class ProjectPolicyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / ".hermes-local"
        self.checkout = workprompts.initialize(self.root / ".hermes-kanban-project-workflow")
        workprompts.register(self.home, self.checkout)
        self.config_path = self.home / "kanban-workflow/github-app.json"
        self.receipt = self.home / project_policy.RECEIPT

    def commit(self, **files):
        for name, value in files.items():
            (self.checkout / name).write_text(json.dumps(value) + "\n")
        git(self.checkout, "add", "--", *files)
        git(self.checkout, "commit", "-m", "Change project workflow policy")
        return git(self.checkout, "rev-parse", "HEAD")

    def key(self):
        key = self.home / github_app.PROJECT_KEY
        key.parent.mkdir(mode=0o700, exist_ok=True)
        key.write_text("dummy data for path validation only\n")
        key.chmod(0o600)
        return key

    def commit_app(self, app=APP):
        return self.commit(**{"github-app.json": app, "codex-sandbox.json": worker_sandbox.DEFAULT_POLICY})

    def test_preview_and_apply_do_not_consume_uncommitted_or_new_unapproved_changes(self):
        original = self.commit_app()
        proposed = project_policy.preview(self.home)
        self.assertEqual(original, proposed["revision"])
        self.assertEqual(["example/project"], proposed["github_app"]["repositories"])
        self.assertFalse(self.receipt.exists())
        with self.assertRaisesRegex(ValueError, "approved project workflow policy"):
            github_app.load_config(self.config_path)
        (self.checkout / "github-app.json").write_text(json.dumps({**APP, "slug": "uncommitted"}))
        self.assertEqual(proposed, project_policy.preview(self.home))
        self.assertEqual(proposed, project_policy.apply(self.home, original))
        self.assertEqual(0o600, self.receipt.stat().st_mode & 0o777)
        key = self.key()
        self.assertNotIn(str(key), self.receipt.read_text())
        before = github_app.load_config(self.config_path)
        changed = self.commit(**{"github-app.json": {**APP, "slug": "new-app"}})
        self.assertNotEqual(original, changed)
        self.assertEqual(before, github_app.load_config(self.config_path))
        self.assertEqual({"revision": original, "policy": worker_sandbox.DEFAULT_POLICY},
                         project_policy.approved_sandbox(self.home))
        with self.assertRaisesRegex(ValueError, "exact reviewed"):
            project_policy.apply(self.home, original)
        project_policy.apply(self.home, changed)
        self.assertEqual("new-app", github_app.load_config(self.config_path)["slug"])

    def test_app_only_policy_can_be_approved_without_a_custom_sandbox(self):
        revision = self.commit(**{"github-app.json": APP})
        settings = project_policy.apply(self.home, revision)
        self.assertIsNone(settings["sandbox"])
        self.assertIsNone(project_policy.approved_sandbox(self.home))
        self.assertEqual(self.key(), Path(github_app.load_config(self.config_path)["private_key"]))

    def test_invalid_changes_cannot_replace_the_approved_policy(self):
        original = self.commit_app()
        project_policy.apply(self.home, original)
        for settings in ({**APP, "private_key": "/never-copy-this"}, {**APP, "wiki_repository": "outside/target"},
                         {**APP, "repositories": ["Example/Project", "example/project"]}):
            with self.subTest(settings=settings):
                revision = self.commit(**{"github-app.json": settings})
                with self.assertRaises(ValueError):
                    project_policy.apply(self.home, revision)
        self.assertEqual(original, project_policy.approved_policy(self.home)["revision"])

    def test_approval_is_rechecked_against_the_registered_checkout(self):
        revision = self.commit_app()
        self.key()
        project_policy.apply(self.home, revision)
        changed_checkout = workprompts.initialize(self.root / "replacement")
        workprompts.register(self.home, changed_checkout, replace=True)
        with self.assertRaisesRegex(ValueError, "checkout changed"):
            github_app.load_config(self.config_path)
        preview = project_policy.preview(self.home)
        with patch("builtins.input", return_value="yes"), redirect_stdout(StringIO()):
            self.assertEqual(0, project_policy.main(["--home", str(self.home), "review"]))
        self.assertEqual(preview, project_policy.approved_policy(self.home))
        with self.assertRaisesRegex(ValueError, "no GitHub App settings"):
            github_app.load_config(self.config_path)

    def test_review_decline_and_concurrently_changed_revision_preserve_approval(self):
        revision = self.commit_app()
        with patch("builtins.input", return_value="no"), redirect_stdout(StringIO()):
            self.assertEqual(0, project_policy.main(["--home", str(self.home), "review"]))
        self.assertFalse(self.receipt.exists())

        def changed(_prompt):
            self.commit(**{"github-app.json": {**APP, "slug": "new-app"}})
            return "yes"

        with patch("builtins.input", side_effect=changed), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(1, project_policy.main(["--home", str(self.home), "review"]))
        self.assertFalse(self.receipt.exists())
        self.assertNotEqual(revision, project_policy.preview(self.home)["revision"])

    def test_legacy_config_fallback_is_disabled_by_an_explicit_policy_without_app(self):
        key = self.key()
        legacy = {**APP, "private_key": str(key)}
        self.config_path.write_text(json.dumps(legacy))
        self.config_path.chmod(0o600)
        self.assertEqual(legacy, github_app.load_config(self.config_path))
        approved = project_policy.apply(self.home, git(self.checkout, "rev-parse", "HEAD"))
        self.assertIsNone(approved["github_app"])
        with self.assertRaisesRegex(ValueError, "no GitHub App settings"):
            github_app.load_config(self.config_path)

    def test_approved_key_must_be_owner_only_outside_git(self):
        project_policy.apply(self.home, self.commit_app())
        with self.assertRaisesRegex(ValueError, "host-only file"):
            github_app.load_config(self.config_path)
        key = self.key()
        key.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "mode 0600"):
            github_app.load_config(self.config_path)
        key.chmod(0o600)
        repository_key = self.checkout / "key.pem"
        repository_key.write_text("dummy data in the project workflow repository\n")
        repository_key.chmod(0o600)
        key.unlink()
        key.symlink_to(repository_key)
        with self.assertRaisesRegex(ValueError, "regular file"):
            github_app.load_config(self.config_path)
        key.unlink()
        os.link(repository_key, key)
        with self.assertRaisesRegex(ValueError, "without hard links"):
            github_app.load_config(self.config_path)
        key.unlink()
        self.key()
        key.parent.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "mode 0700"):
            github_app.load_config(self.config_path)
        key.parent.chmod(0o700)
        git(self.root, "init", "--initial-branch=main")
        with self.assertRaisesRegex(ValueError, "outside Git"):
            github_app.load_config(self.config_path)

    def test_worker_cannot_approve_policy(self):
        revision = self.commit_app()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_123"}):
            with self.assertRaisesRegex(ValueError, "outside the worker"):
                project_policy.apply(self.home, revision)
        self.assertFalse(self.receipt.exists())
