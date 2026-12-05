# Copyright (c) 2026

from contextlib import closing, redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_project import checkout, git, install, project


class ProjectMigrationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve() / "local-workspace"
        checkout(self.workspace, "example/workspace")
        self.working_revision = git(self.workspace, "rev-parse", "HEAD")
        self.ref = "refs/remotes/origin/governing-policy"
        self.doc = "RULES.md"
        self.manifest = {
            "version": 1, "name": "Managed Project", "slug": "remote-registration", "board": "default",
            "workspace": {"url": "example/workspace", "base_branch": "main"},
            "authoritative_docs": [self.doc], "operator": "maintainer", "quota_policy": "paced",
            "repositories": [{"path": "component", "url": "example/component", "base_branch": "develop"}],
        }
        self.approve()
        git(self.workspace, "checkout", "main")
        exclude = self.workspace / ".git/info/exclude"
        with exclude.open("a") as output:
            output.write("\n/.worktrees/\n/component/\n")
        checkout(self.workspace / "component", "example/component")
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
        self.home = home
        self.settings = {"name": "Local Workspace", "slug": "local-workspace", "board": "default"}
        self.project_id = "p_existing"
        self.registered = {"id": self.project_id, "archived": 0, "board_slug": "default",
                           "primary_path": str(self.workspace), "profile": "operator-configured"}
        self.folders = {str(self.workspace)}
        self.board = {"archived": False, "project_id": self.project_id, "default_workdir": str(self.workspace)}
        project.write_runtime_json(home / project.PLAIN_REPOSITORY_FILE, self.settings)

    def approve(self):
        git(self.workspace, "checkout", "-B", "policy")
        (self.workspace / self.doc).write_text("Approved rules.\n")
        (self.workspace / project.MANIFEST_FILE).write_text(json.dumps(self.manifest))
        git(self.workspace, "add", ".")
        git(self.workspace, "commit", "-m", "Approve governing project definition")
        self.policy_revision = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "update-ref", self.ref, self.policy_revision)

    def mock_registration(self):
        for target, options in [("registry", {"side_effect": self.registry}),
                                ("read_board", {"return_value": self.board})]:
            mocked = patch.object(project, target, **options)
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.object(project, "hermes", side_effect=self.hermes)
        command = mocked.start()
        self.addCleanup(mocked.stop)
        return command

    def registry(self, workspace, slug, *, project_id=None):
        self.assertEqual(self.workspace, workspace)
        return (self.registered, self.folders) if slug == self.settings["slug"] else (None, set())

    def hermes(self, workspace, *args, **kwargs):
        self.assertEqual(self.workspace, workspace)
        if args == ("config", "get", "kanban.dispatch_in_gateway", "--json"):
            return "false\n"
        self.assertEqual(("project", "add-folder", self.settings["slug"], self.workspace / "component"), args)
        self.assertEqual(self.registered["profile"], kwargs["profile"])
        self.folders.add(str(args[-1]))

    def test_adopts_separate_trusted_policy_and_preserves_local_identity(self):
        command = self.mock_registration()
        evidence = self.home / "project-state" / self.settings["slug"] / "notes" / "existing.md"
        evidence.parent.mkdir(parents=True)
        evidence.write_bytes(b"Current notes\n")
        status = git(self.workspace, "status", "--porcelain=v1")
        self.assertEqual(self.project_id, project.migrate_workspace(self.workspace, self.ref))
        self.assertIsNone(project.plain_workspace(self.workspace))
        policy, revision = project.approved_manifest(self.workspace)
        self.assertEqual({**self.manifest, "slug": self.settings["slug"]}, policy)
        self.assertEqual(self.policy_revision, revision)
        self.assertEqual(self.working_revision, git(self.workspace, "rev-parse", "HEAD"))
        self.assertEqual(status, git(self.workspace, "status", "--porcelain=v1"))
        self.assertEqual("default", project.configured_board(self.workspace))
        self.assertEqual(b"Current notes\n", evidence.read_bytes())
        self.assertEqual(self.settings, project.project_adoption(self.home)["previous_settings"])
        self.assertEqual(self.project_id, project.migrate_workspace(self.workspace, self.ref))
        self.assertEqual(1, len([item for item in command.call_args_list if item.args[1] == "project"]))
        self.registered["id"] = "p_replacement"
        with self.assertRaisesRegex(ValueError, "adopted Hermes registration"):
            project.approved_manifest(self.workspace)

    def test_interruption_after_pin_keeps_plain_mode_and_resumes(self):
        command = self.mock_registration()
        marker = self.home / project.PLAIN_REPOSITORY_FILE
        unlink = Path.unlink

        def interrupted(path, *args, **kwargs):
            if path == marker:
                raise OSError("simulated interruption")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupted), self.assertRaisesRegex(OSError, "simulated"):
            project.migrate_workspace(self.workspace, self.ref)
        self.assertEqual(self.settings, project.plain_workspace(self.workspace))
        self.assertEqual(self.project_id, project.migrate_workspace(self.workspace, self.ref))
        self.assertIsNone(project.plain_workspace(self.workspace))
        self.assertEqual(1, len([item for item in command.call_args_list if item.args[1] == "project"]))

    def test_ref_for_other_board_is_rejected_before_registration_changes(self):
        command = self.mock_registration()
        self.manifest["board"] = "other"
        self.approve()
        git(self.workspace, "checkout", "main")
        with self.assertRaisesRegex(ValueError, "existing board 'default'"):
            project.migrate_workspace(self.workspace, self.ref)
        command.assert_not_called()
        self.assertIsNone(project.project_adoption(self.home))

    def test_migration_waits_for_active_cron_and_card_claims(self):
        command = self.mock_registration()
        directory = self.home / "kanban-workflow"
        with (directory / "proxy-cron.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "proxy-cron operation"):
                project.migrate_workspace(self.workspace, self.ref)
        db_path = self.home / "kanban.db"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE tasks (status TEXT, claim_lock TEXT)")
            db.execute("INSERT INTO tasks VALUES ('running', 'lease')")
        before = db_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Running cards and work claims"):
            project.migrate_workspace(self.workspace, self.ref)
        self.assertEqual(before, db_path.read_bytes())
        self.assertTrue(all(item.args[1] == "config" for item in command.call_args_list))
        self.assertIsNone(project.project_adoption(self.home))

    def test_migration_requires_disabled_gateway_dispatch(self):
        command = self.mock_registration()
        command.side_effect = None
        command.return_value = "true\n"
        with self.assertRaisesRegex(ValueError, "Disable gateway Kanban dispatch"):
            project.migrate_workspace(self.workspace, self.ref)
        self.assertEqual(self.settings, project.plain_workspace(self.workspace))
        command.assert_called_once_with(self.workspace, "config", "get", "kanban.dispatch_in_gateway", "--json",
                                        capture=True)

    def test_installer_migrate_uses_existing_runtime(self):
        command = self.mock_registration()
        argv = ["migrate", str(self.workspace), "--project-ref", self.ref]
        runtime_module = self.home / "kanban-workflow" / "project.py"
        with patch.object(install, "check_managed_runtime") as check:
            error = StringIO()
            with redirect_stderr(error):
                self.assertEqual(1, install.main(argv))
            self.assertIn("Update the installed workflow", error.getvalue())
            runtime_module.write_bytes(Path(project.__file__).read_bytes())
            with redirect_stdout(StringIO()):
                self.assertEqual(0, install.main(argv))
        self.assertEqual(2, check.call_count)
        check.assert_called_with(self.workspace, manifest=None)
        self.assertEqual(1, len([item for item in command.call_args_list if item.args[1] == "project"]))
        self.assertIsNone(project.plain_workspace(self.workspace))

    @unittest.skipUnless(os.environ.get("TEST_HERMES_PROJECT_CLI") == "1", "requires installed Hermes CLI")
    def test_native_migration_preserves_existing_card_and_worktree(self):
        profile = self.home / "profiles" / "legacy-project-owner"
        profile.mkdir(parents=True)
        for directory in (self.home, profile):
            (directory / "config.yaml").write_text("security:\n  allow_lazy_installs: false\n")
        with patch.dict(os.environ, {"HERMES_DISABLE_LAZY_INSTALLS": "1"}):
            project.hermes(self.workspace, "config", "set", "kanban.dispatch_in_gateway", "false", capture=True)
            project.hermes(self.workspace, "project", "create", self.settings["name"], self.workspace,
                           "--slug", self.settings["slug"], profile=profile.name, capture=True)
            project_id = project.register_workspace(self.workspace)
            self.assertEqual(profile.name, project.project_profile(self.workspace, "default"))
            card = json.loads(project.hermes(self.workspace, "kanban", "--board", "default", "create", "--json",
                                            "--triage", "--project", project_id, "Existing card",
                                            profile=profile.name, capture=True))
            worktree = Path(card["workspace_path"])
            git(self.workspace, "worktree", "add", "-b", card["branch_name"] or f"wt/{card['id']}", str(worktree))
            note = worktree / "local-evidence.txt"
            note.write_text("Preserve candidate evidence.\n")

            def snapshot():
                return json.loads(project.hermes(self.workspace, "kanban", "--board", "default", "show", "--json",
                                                 card["id"], capture=True))
            before = snapshot()
            self.assertEqual(project_id, project.migrate_workspace(self.workspace, self.ref))
            self.assertEqual(before, snapshot())
            self.assertEqual("Preserve candidate evidence.\n", note.read_text())
            policy = project.load_manifest(self.workspace)
            self.assertEqual(project_id, project.verify_registration(self.workspace, policy))
            self.assertEqual(self.settings["slug"], policy["slug"])
