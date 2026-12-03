# Copyright (c) 2026

import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_sources import capture_runtime


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), "-c", "user.name=Tester", "-c", "user.email=test@example.test",
                             "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class RuntimeSourcesTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.template = self.root / "template"
        self.template.mkdir()
        self.home = self.root / "deployment with spaces" / ".hermes-local"
        self.launcher = shlex.join([str(self.home / "workflow-venv/bin/python"), str(self.home / "kanban-workflow/kanban.py")])
        self.runtime_roles = "kanban-workflow/roles.py"
        self.staged_soul = "kanban-workflow/profiles/developer/SOUL.md"
        self.live_soul = "profiles/developer/SOUL.md"
        git(self.template, "init", "--template=", "--initial-branch=main")
        sources = {
            "workflow/roles.py": "old roles\n", "scripts/project.py": "project\n",
            "scripts/project_policy.py": "policy\n", "scripts/workprompts.py": "workprompts\n",
            "workflow/developer.md": "Run `@LAUNCHER@ prepare`.\n", "workflow/role_plugin.py": "plugin\n",
            "workflow/skills/developer/SKILL.md": "operator guidance\n", "README.md": "original README\n",
        }
        for name, content in sources.items():
            write(self.template, name, content)
        git(self.template, "add", ".")
        git(self.template, "commit", "-m", "Baseline")
        self.baseline = git(self.template, "rev-parse", "HEAD")
        for name in ("roles.py", "project.py", "project_policy.py", "workprompts.py"):
            source = "workflow" if name == "roles.py" else "scripts"
            write(self.home, f"kanban-workflow/{name}", sources[f"{source}/{name}"])
        for name in (self.staged_soul, self.live_soul):
            write(self.home, name, sources["workflow/developer.md"].replace("@LAUNCHER@", self.launcher))
        write(self.home, "profiles/developer/skills/hermes-kanban-developer/SKILL.md",
              sources["workflow/skills/developer/SKILL.md"])
        for profile in ("coordinator", "architect"):
            write(self.home, f"profiles/{profile}/plugins/hermes-kanban-role/__init__.py", "plugin\n")

    def capture(self):
        return capture_runtime(self.template, self.home, self.baseline)

    def test_unchanged_sources_and_host_state_return_baseline(self):
        for name in ("kanban-workflow/credentials/github-app.pem", "profiles/developer/memory.md",
                     "kanban/kanban.db", "kanban-workflow/default-codex-model", "obsolete.py"):
            write(self.home, name, "host state")
        self.assertEqual(self.baseline, self.capture())

    def test_capture_is_allowlisted_and_does_not_change_refs_worktree_or_index(self):
        write(self.home, self.runtime_roles, "local scheduled role edit\n")
        write(self.home, "kanban-workflow/project_policy.py", "local policy helper edit\n")
        write(self.home, "kanban-workflow/credentials/github-app.pem", "private\n")
        write(self.template, "README.md", "user staged\n")
        git(self.template, "add", "README.md")
        write(self.template, "README.md", "user unstaged\n")
        write(self.template, "workflow/roles.py", "template worktree edit\n")
        index = (self.template / ".git/index").read_bytes()
        refs = git(self.template, "for-each-ref")
        revision = self.capture()
        self.assertEqual(self.baseline, git(self.template, "rev-parse", f"{revision}^"))
        self.assertEqual(self.baseline, git(self.template, "rev-parse", "HEAD"))
        self.assertEqual(index, (self.template / ".git/index").read_bytes())
        self.assertEqual(refs, git(self.template, "for-each-ref"))
        self.assertEqual("user unstaged\n", (self.template / "README.md").read_text())
        self.assertEqual("template worktree edit\n", (self.template / "workflow/roles.py").read_text())
        names = git(self.template, "diff-tree", "--no-commit-id", "--name-only", "-r", revision).splitlines()
        self.assertEqual(["scripts/project_policy.py", "workflow/roles.py"], names)
        self.assertEqual("local scheduled role edit", git(self.template, "show", f"{revision}:workflow/roles.py"))

    def test_soul_skill_and_plugin_backmap_and_remove_host_launcher(self):
        write(self.home, self.live_soul, f"Edit. Run `{self.launcher} connect`.\n")
        write(self.home, "profiles/developer/skills/hermes-kanban-developer/SKILL.md", "new guidance\n")
        write(self.home, "profiles/architect/plugins/hermes-kanban-role/__init__.py", "new plugin\n")
        revision = self.capture()
        self.assertEqual("Edit. Run `@LAUNCHER@ connect`.", git(self.template, "show", f"{revision}:workflow/developer.md"))
        self.assertEqual("new guidance", git(self.template, "show", f"{revision}:workflow/skills/developer/SKILL.md"))
        self.assertEqual("new plugin", git(self.template, "show", f"{revision}:workflow/role_plugin.py"))
        write(self.home, self.staged_soul, f"Another edit. `{self.launcher}`\n")
        with self.assertRaisesRegex(ValueError, "copies of workflow/developer.md differ"):
            self.capture()

    def test_missing_and_linked_managed_files_require_reconciliation(self):
        path = self.home / self.runtime_roles
        path.unlink()
        with self.assertRaisesRegex(ValueError, "roles.py is missing"):
            self.capture()
        target = write(self.root, "elsewhere", "unrelated private data\n")
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Could not safely read.*roles.py"):
            self.capture()
        path.unlink()
        os.link(target, path)
        with self.assertRaisesRegex(ValueError, "regular managed runtime file"):
            self.capture()

    def test_partial_refresh_recognizes_both_template_revisions_and_retains_operator_edits(self):
        write(self.template, "workflow/roles.py", "updated roles\n")
        write(self.template, "workflow/developer.md", "Updated `@LAUNCHER@ prepare`.\n")
        git(self.template, "add", "workflow")
        git(self.template, "commit", "-m", "Attempted refresh")
        attempted = git(self.template, "rev-parse", "HEAD")
        write(self.home, self.runtime_roles, "updated roles\n")
        write(self.home, self.staged_soul, f"Updated `{self.launcher} prepare`.\n")
        self.assertEqual(self.baseline, capture_runtime(self.template, self.home, self.baseline, also_installed=attempted))
        write(self.home, self.live_soul, f"Local `{self.launcher} prepare`.\n")
        revision = capture_runtime(self.template, self.home, self.baseline, also_installed=attempted)
        self.assertEqual(self.baseline, git(self.template, "rev-parse", f"{revision}^"))
        self.assertEqual("workflow/developer.md", git(self.template, "diff-tree", "--no-commit-id", "--name-only", "-r", revision))

    def test_generated_drift_does_not_become_a_source_edit(self):
        write(self.template, "workflow/kanban.py", "installer\n")
        git(self.template, "add", "workflow/kanban.py")
        git(self.template, "commit", "-m", "Baseline includes installer")
        self.baseline = git(self.template, "rev-parse", "HEAD")
        write(self.home, "kanban-workflow/profiles/developer/distribution.yaml", "operator edits\n")
        with self.assertRaisesRegex(ValueError, "Generated runtime file .*distribution.yaml has changed"):
            self.capture()
