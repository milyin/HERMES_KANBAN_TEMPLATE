# Copyright (c) 2026

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


sys.path.insert(0, str(ROOT / "scripts"))
from template_guard import protect_if_deployed


class TemplateUpdateTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.area = Path(area.name).resolve()
        self.source = self.area / "upstream"
        self.source.mkdir()
        self.template = self.area / "template checkout"
        self.receipt = self.area / "installer-receipt"
        self.git(self.source, "init", "-b", "release")
        (self.source / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts" / "project.py", self.source / "scripts" / "project.py")
        shutil.copy2(ROOT / "scripts/template_guard.py", self.source / "scripts/template_guard.py")
        shutil.copy2(ROOT / "update.sh", self.source / "update.sh")
        (self.source / ".gitignore").write_text("/.hermes-local/\n/ignored-settings\n")
        self.install_version("original installer")
        self.commit("First release")
        self.git(self.area, "clone", "--", str(self.source), str(self.template))
        self.old = self.git(self.template, "rev-parse", "HEAD")

    def git(self, directory, *args):
        return subprocess.check_output(
            ["git", "-C", str(directory), "-c", "user.name=Update Test",
             "-c", "user.email=update@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "core.hooksPath=/dev/null", *args],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()

    def commit(self, title):
        self.git(self.source, "add", "-A")
        self.git(self.source, "commit", "-m", title)
        return self.git(self.source, "rev-parse", "HEAD")

    def install_version(self, version):
        (self.source / "install.sh").write_text(
            "#!/usr/bin/env bash\nset -eu\n"
            f"printf '%s\\n' '{version}' \"$@\" > \"$UPDATE_TEST_RECEIPT\"\n"
            "exit ${UPDATE_TEST_INSTALL_STATUS:-0}\n"
        )

    def next_release(self):
        self.install_version("updated installer")
        return self.commit("Refresh the installer")

    def runtime(self, root):
        path = root / ".hermes-local"
        path.mkdir()
        (path / "memory").write_bytes(b"preserve local memory")
        return path

    def run_update(self, *args, install_status=None):
        env = dict(os.environ, UPDATE_TEST_RECEIPT=str(self.receipt))
        if install_status is not None:
            env["UPDATE_TEST_INSTALL_STATUS"] = str(install_status)
        return subprocess.run(
            [str(self.template / "update.sh"), *map(str, args)], cwd=self.area,
            env=env, capture_output=True, text=True,
        )

    def test_help_requires_no_deployment_and_does_not_fetch(self):
        self.next_release()
        result = self.run_update("--help")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Usage: update.sh", result.stdout)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "@{upstream}"))
        self.assertFalse(self.receipt.exists())

    def test_project_policy_reviews_installed_settings_without_updating_template(self):
        runtime = self.runtime(self.template)
        directory = runtime / "kanban-workflow"
        directory.mkdir()
        (directory / "project_policy.py").write_text("import sys\nprint(' '.join(sys.argv[1:]))\n")
        self.next_release()
        result = self.run_update("--project-policy")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(f"--home {runtime} review", result.stdout.strip())
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "@{upstream}"))
        self.assertFalse(self.receipt.exists())

    def test_standalone_update_follows_current_tracking_branch_and_runs_new_installer(self):
        runtime = self.runtime(self.template)
        self.git(self.template, "switch", "-c", "my-template", "--track", "origin/release")
        head = self.next_release()
        result = self.run_update()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("my-template", self.git(self.template, "branch", "--show-current"))
        self.assertEqual(head, self.git(self.template, "rev-parse", "HEAD"))
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "release"))
        self.assertEqual(["updated installer", "update", str(self.template)], self.receipt.read_text().splitlines())
        self.assertEqual(b"preserve local memory", (runtime / "memory").read_bytes())

    def test_named_root_selects_its_bound_workspace_instead_of_local_template_runtime(self):
        self.runtime(self.template)
        root = self.area / "dedicated project"
        workspace = root / "Project Workspace"
        workspace.mkdir(parents=True)
        (workspace / "local-work").write_text("preserved")
        runtime = self.runtime(root)
        marker = runtime / "kanban-workflow" / "workspace-root"
        marker.parent.mkdir()
        marker.write_text(str(workspace) + "\n")
        self.next_release()
        result = self.run_update("--deployment-root", root)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["updated installer", "update", str(workspace)], self.receipt.read_text().splitlines())
        self.assertEqual(b"preserve local memory", (runtime / "memory").read_bytes())
        self.assertEqual("preserved", (workspace / "local-work").read_text())

    def test_deployed_sources_stay_read_only_across_operator_updates(self):
        workspace = self.area / "workspace"
        workspace.mkdir()
        runtime = self.runtime(self.area)
        marker = runtime / "kanban-workflow/workspace-root"
        marker.parent.mkdir()
        marker.write_text(str(workspace) + "\n")
        # TemporaryDirectory must be able to remove the locked checkout.
        def allow_cleanup():
            for directory, _, _ in os.walk(self.template):
                Path(directory).chmod(0o700)
        self.addCleanup(allow_cleanup)
        protect_if_deployed(self.template, workspace, runtime)
        (self.source / "scripts/new-helper").write_text("new helper")
        self.git(self.source, "add", "scripts/new-helper")
        self.next_release()
        result = self.run_update("--deployment-root", self.area)
        self.assertEqual(0, result.returncode, result.stderr)
        for path in [self.template, self.template / "scripts", self.template / "install.sh",
                     self.template / "scripts/new-helper"]:
            self.assertEqual(0, path.stat().st_mode & 0o222)
        self.assertTrue(workspace.stat().st_mode & 0o200)

    def test_unbound_root_does_not_fall_back_to_standalone(self):
        self.runtime(self.template)
        root = self.area / "unbound"
        root.mkdir()
        self.runtime(root)
        self.next_release()
        result = self.run_update("--deployment-root", root)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("There is no project workspace bound", result.stderr)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "@{upstream}"))
        self.assertFalse(self.receipt.exists())

    def test_refuses_a_dirty_template(self):
        self.runtime(self.template)
        self.next_release()
        (self.template / "local-work").write_text("preserved")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has local changes", result.stderr)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "@{upstream}"))
        self.assertEqual("preserved", (self.template / "local-work").read_text())
        self.assertFalse(self.receipt.exists())

    def test_refuses_dirty_template_before_running_its_project_helper(self):
        helper = self.template / "scripts" / "project.py"
        helper.write_text("raise RuntimeError('uncommitted helper executed')\n")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has local changes", result.stderr)
        self.assertNotIn("uncommitted helper executed", result.stderr)

    def test_refuses_divergent_template_commits(self):
        self.runtime(self.template)
        self.git(self.template, "commit", "--allow-empty", "-m", "Local development")
        local = self.git(self.template, "rev-parse", "HEAD")
        self.next_release()
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has local commits absent from its upstream", result.stderr)
        self.assertEqual(local, self.git(self.template, "rev-parse", "HEAD"))
        self.assertFalse(self.receipt.exists())

    def test_fast_forward_does_not_overwrite_an_ignored_file(self):
        self.runtime(self.template)
        (self.template / "ignored-settings").write_text("local settings")
        (self.source / "ignored-settings").write_text("published settings")
        self.git(self.source, "add", "-f", "ignored-settings")
        self.commit("Track the file formerly ignored")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("could not fast-forward the template while preserving local files", result.stderr)
        self.assertEqual("local settings", (self.template / "ignored-settings").read_text())
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "HEAD"))
        self.assertFalse(self.receipt.exists())

    def test_failed_install_can_be_retried_after_template_fast_forward(self):
        runtime = self.runtime(self.template)
        head = self.next_release()
        failed = self.run_update(install_status=23)
        self.assertEqual(23, failed.returncode, failed.stderr)
        self.assertEqual(head, self.git(self.template, "rev-parse", "HEAD"))
        self.assertEqual("updated installer", self.receipt.read_text().splitlines()[0])
        retried = self.run_update()
        self.assertEqual(0, retried.returncode, retried.stderr)
        self.assertEqual(head, self.git(self.template, "rev-parse", "HEAD"))
        self.assertEqual(["updated installer", "update", str(self.template)], self.receipt.read_text().splitlines())
        self.assertEqual(b"preserve local memory", (runtime / "memory").read_bytes())


if __name__ == "__main__":
    unittest.main()
