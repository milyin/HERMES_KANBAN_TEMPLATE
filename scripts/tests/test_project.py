# Copyright (c) 2026

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import project


MANIFEST = {
    "version": 1,
    "slug": "example",
    "name": "Example project",
    "board": "example",
    "workspace": {"url": "example/workspace"},
    "repositories": [
        {"path": "component", "url": "example/component-fork", "source_url": "upstream/component"},
    ],
    "authoritative_docs": ["AGENTS.md"],
}


def git(workspace, *args):
    return subprocess.run(
        ["git", "-C", str(workspace), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def checkout(path, remote):
    path.mkdir(exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Hermes test")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "core.hooksPath", "/dev/null")
    git(path, "commit", "--allow-empty", "-m", "Create repository")
    git(path, "remote", "add", "origin", remote)


class ProjectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        checkout(self.workspace, "git@github.com:example/workspace.git")
        (self.workspace / ".gitignore").write_text("/.hermes-local/\n/.worktrees/\n/component/\n")
        (self.workspace / project.MANIFEST_FILE).write_text(json.dumps(MANIFEST))
        (self.workspace / "AGENTS.md").write_text("Approved project instructions.\n")
        git(self.workspace, "add", ".")
        git(self.workspace, "commit", "-m", "Add approved project policy")
        self.revision = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "update-ref", "refs/remotes/origin/main", self.revision)
        checkout(self.workspace / "component", "https://github.com/upstream/component.git")

    def test_reads_only_the_approved_manifest_and_docs(self):
        git(self.workspace, "checkout", "-b", "feature")
        (self.workspace / project.MANIFEST_FILE).write_text('{"version": 999}')
        git(self.workspace, "add", project.MANIFEST_FILE)
        git(self.workspace, "commit", "-m", "Feature changes manifest")
        (self.workspace / "AGENTS.md").write_text("Dirty local edit")
        manifest, revision = project.approved_manifest(self.workspace)
        self.assertEqual(MANIFEST, manifest)
        self.assertEqual(self.revision, revision)
        self.assertEqual("Approved project instructions.\n", project.approved_file(self.workspace, revision, "AGENTS.md"))

    def test_keeps_component_checkout_origin_separate_from_publication_target(self):
        project.validate_workspace(self.workspace, MANIFEST)
        project.prepare_repositories(self.workspace, MANIFEST)
        git(self.workspace / "component", "remote", "set-url", "origin", "https://github.com/example/component-fork")
        with self.assertRaisesRegex(ValueError, "must have origin upstream/component"):
            project.prepare_repositories(self.workspace, MANIFEST)

    def test_manifest_rejects_nonportable_paths_and_credentials(self):
        for path in ("/tmp/component", "../component", ".hermes-local/inner", "component/../other", "dir//repo"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                project.parse_manifest(json.dumps({**MANIFEST, "repositories": [{"path": path, "url": "a/b"}]}))
        with self.assertRaises(ValueError):
            project.github_repo("https://user:credential@github.com/example/component")

    def test_init_rejects_tracked_paths_that_would_enter_the_deployment(self):
        home = self.workspace / ".hermes-local"
        home.mkdir()
        (home / "file").write_text("local")
        git(self.workspace, "add", "-f", ".hermes-local/file")
        with self.assertRaisesRegex(ValueError, "tracked paths"):
            project.validate_workspace(self.workspace, MANIFEST)

    @unittest.skipUnless(os.environ.get("TEST_HERMES_PROJECT_CLI") == "1", "requires installed Hermes CLI")
    def test_native_binding_and_architect_created_card(self):
        home = project.deployment_home(self.workspace)
        profile = home / "profiles" / "architect"
        profile.mkdir(parents=True)
        (profile / "config.yaml").write_text("{}\n")
        first = project.register(self.workspace, MANIFEST)
        self.assertEqual(first, project.register(self.workspace, MANIFEST))
        self.assertEqual(first, project.verify_registration(self.workspace, MANIFEST))
        card = json.loads(project.hermes(
            self.workspace, "kanban", "--board", MANIFEST["board"], "create",
            "--json", "--triage", "--assignee", "coordinator", "Verify project linkage",
            profile="architect", capture=True,
        ))
        self.assertEqual(first, card["project_id"])
        self.assertEqual("worktree", card["workspace_kind"])
        self.assertEqual(self.workspace / ".worktrees" / card["id"], Path(card["workspace_path"]))
        self.assertTrue(card["branch_name"].startswith(MANIFEST["slug"] + "/"))
        self.assertFalse((home / "projects.db").exists())
