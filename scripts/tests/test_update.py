# Copyright (c) 2026

import json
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


CAPTURE_FIXTURE = """import os
import subprocess
import tempfile
from pathlib import Path


def capture_runtime(template, home, baseline, *, also_installed=None):
    changes = {}
    for name in ('managed-source', 'managed-extra'):
        runtime_file = home / name
        if not runtime_file.exists():
            continue
        content = runtime_file.read_bytes()
        revisions = [baseline] if also_installed is None else [baseline, also_installed]
        if all(subprocess.check_output(['git', '-C', template, 'show', revision + ':' + name]) != content
               for revision in revisions):
            changes[name] = content
    if not changes:
        return baseline
    with tempfile.TemporaryDirectory() as temporary:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temporary) / 'index'))
        def git(*args, data=None):
            return subprocess.check_output(['git', '-C', template, '-c', 'user.name=Update Test',
                                            '-c', 'user.email=update@example.invalid', *args], input=data, env=env)
        git('read-tree', baseline)
        for name, content in changes.items():
            blob = git('hash-object', '-w', '--stdin', data=content).decode().strip()
            git('update-index', '--add', '--cacheinfo', '100644,' + blob + ',' + name)
        tree = git('write-tree').decode().strip()
        return git('commit-tree', tree, '-p', baseline, '-m', 'Capture fixture runtime source').decode().strip()
"""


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
        shutil.copy2(ROOT / "scripts/template_update.py", self.source / "scripts/template_update.py")
        (self.source / "scripts/runtime_sources.py").write_text(CAPTURE_FIXTURE)
        (self.source / "managed-source").write_text("upstream baseline\n")
        (self.source / "managed-extra").write_text("extra baseline\n")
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
            "printf '%s\\n' \"${HERMES_TEMPLATE_UPDATE_COMMIT:-}\" > \"$UPDATE_TEST_RECEIPT.commit\"\n"
            "if [[ ${UPDATE_TEST_PARTIAL_COPY:-} ]]; then \n"
            "    printf 'partially refreshed runtime\\n' > \"$2/.hermes-local/managed-source\"\n"
            "fi\n"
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

    def run_update(self, *args, install_status=None, partial_copy=False, extra_env=None):
        env = dict(os.environ, UPDATE_TEST_RECEIPT=str(self.receipt))
        if extra_env:
            env.update(extra_env)
        if install_status is not None:
            env["UPDATE_TEST_INSTALL_STATUS"] = str(install_status)
        if partial_copy:
            env["UPDATE_TEST_PARTIAL_COPY"] = "1"
        return subprocess.run(
            [str(self.template / "update.sh"), *map(str, args)], cwd=self.area,
            env=env, capture_output=True, text=True,
        )

    def fake_github(self):
        commands = self.area / "fake github bin"
        commands.mkdir()
        state = self.area / "github-requests.jsonl"
        git = commands / "git"
        git.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "${4-}" == remote && "${5-}" == get-url ]]; then\n'
            "    printf '%s\\n' 'https://github.com/example/workflow.git'\n"
            "    exit 0\n"
            "fi\n"
            'exec "$UPDATE_TEST_REAL_GIT" "$@"\n'
        )
        gh = commands / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

log = Path(os.environ["UPDATE_TEST_GITHUB_REQUESTS"])
args = sys.argv[1:]
previous = log.read_text().splitlines() if log.exists() else []
with log.open("a") as out:
    print(json.dumps(args), file=out)
url = "https://github.com/example/workflow/pull/42"
if args[:2] == ["pr", "list"]:
    created = any(json.loads(line)[:2] == ["pr", "create"] for line in previous)
    print(json.dumps([{"url": url, "baseRefName": "release", "headRefName": "hermes-local/template-checkout",
                       "isCrossRepository": False}] if created else []))
elif args[:2] == ["pr", "create"]:
    if not sys.stdin.read().strip():
        sys.exit("Missing pull request body")
    print(url)
else:
    sys.exit("Unexpected GitHub command")
""")
        git.chmod(0o700)
        gh.chmod(0o700)
        return state, {"PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
                       "UPDATE_TEST_REAL_GIT": shutil.which("git"),
                       "UPDATE_TEST_GITHUB_REQUESTS": str(state)}

    def test_create_pr_publishes_and_reuses_the_installation_branch(self):
        runtime = self.runtime(self.template)
        (runtime / "managed-source").write_text("first local edit\n")
        log, env = self.fake_github()
        branch = "hermes-local/template-checkout"
        url = "https://github.com/example/workflow/pull/42"

        created = self.run_update("--create-pr", extra_env=env)
        self.assertEqual(0, created.returncode, created.stderr)
        self.assertIn(f"Workflow pull request: {url}", created.stdout)
        self.assertLess(created.stdout.index("Installed template revision"), created.stdout.index(url))
        self.assertEqual(self.git(self.template, "rev-parse", "HEAD"), self.git(self.source, "rev-parse", branch))

        (runtime / "managed-source").write_text("second local edit\n")
        reused = self.run_update("--create-pr", extra_env=env)
        self.assertEqual(0, reused.returncode, reused.stderr)
        self.assertIn(f"Workflow pull request: {url}", reused.stdout)
        self.assertEqual("second local edit", self.git(self.source, "show", f"{branch}:managed-source"))

        args = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([["pr", "list"], ["pr", "create"], ["pr", "list"]], [call[:2] for call in args])
        for command in args:
            self.assertEqual(["--repo", "github.com/example/workflow", "--head", branch, "--base", "release"], command[-6:])

    def test_create_pr_skips_an_empty_diff(self):
        self.runtime(self.template)
        log, env = self.fake_github()
        result = self.run_update("--create-pr", extra_env=env)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("No local workflow changes to publish.", result.stdout)
        self.assertFalse(log.exists())
        self.assertEqual("", self.git(self.source, "for-each-ref", "refs/heads/hermes-local"))

    def test_create_pr_skips_publication_after_failed_refresh(self):
        runtime = self.runtime(self.template)
        (runtime / "managed-source").write_text("local edit\n")
        log, env = self.fake_github()
        result = self.run_update("--create-pr", install_status=23, extra_env=env)
        self.assertEqual(23, result.returncode, result.stderr)
        self.assertFalse(log.exists())
        self.assertEqual("", self.git(self.source, "for-each-ref", "refs/heads/hermes-local"))

    def test_help_requires_no_deployment_and_does_not_fetch(self):
        self.next_release()
        result = self.run_update("--help")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Usage: update.sh", result.stdout)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "refs/remotes/origin/release"))
        self.assertFalse(self.receipt.exists())

    def test_removed_policy_option_is_rejected_without_fetching(self):
        self.next_release()
        result = self.run_update("--project-policy")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Unknown option: --project-policy", result.stderr)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "refs/remotes/origin/release"))
        self.assertFalse(self.receipt.exists())

    def test_standalone_update_follows_current_tracking_branch_and_runs_new_installer(self):
        runtime = self.runtime(self.template)
        self.git(self.template, "switch", "-c", "my-template", "--track", "origin/release")
        head = self.next_release()
        result = self.run_update()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("hermes-local/template-checkout", self.git(self.template, "branch", "--show-current"))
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
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "refs/remotes/origin/release"))
        self.assertFalse(self.receipt.exists())

    def test_refuses_a_dirty_template(self):
        self.runtime(self.template)
        self.next_release()
        (self.template / "local-work").write_text("preserved")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has local changes", result.stderr)
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "refs/remotes/origin/release"))
        self.assertEqual("preserved", (self.template / "local-work").read_text())
        self.assertFalse(self.receipt.exists())

    def test_refuses_dirty_template_before_running_its_project_helper(self):
        helper = self.template / "scripts" / "project.py"
        helper.write_text("raise RuntimeError('uncommitted helper executed')\n")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has local changes", result.stderr)
        self.assertNotIn("uncommitted helper executed", result.stderr)

    def test_merges_divergent_local_commits_and_preserves_original_upstream_after_push(self):
        self.runtime(self.template)
        (self.template / "local-addition").write_text("keep this local commit\n")
        self.git(self.template, "add", "local-addition")
        self.git(self.template, "commit", "-m", "Local development")
        local = self.git(self.template, "rev-parse", "HEAD")
        upstream = self.next_release()
        result = self.run_update()
        self.assertEqual(0, result.returncode, result.stderr)
        branch = self.git(self.template, "branch", "--show-current")
        self.assertEqual("hermes-local/template-checkout", branch)
        self.assertEqual([local, upstream], self.git(self.template, "show", "-s", "--format=%P", "HEAD").split())
        self.assertEqual("keep this local commit\n", (self.template / "local-addition").read_text())
        self.git(self.template, "push", "-u", "origin", branch)
        self.assertEqual(f"origin/{branch}", self.git(self.template, "rev-parse", "--abbrev-ref", "@{upstream}"))
        self.install_version("third installer")
        upstream = self.commit("Third upstream release")
        rerun = self.run_update()
        self.assertEqual(0, rerun.returncode, rerun.stderr)
        self.assertEqual(upstream, self.git(self.template, "rev-parse", "HEAD^2"))
        saved = json.loads(self.git(self.template, "config", "--local", "--get", "hermes.templateUpstream"))
        self.assertEqual("refs/heads/release", saved["source"])
        self.assertEqual("third installer", self.receipt.read_text().splitlines()[0])

    def test_fast_forward_does_not_overwrite_an_ignored_file(self):
        self.runtime(self.template)
        (self.template / "ignored-settings").write_text("local settings")
        (self.source / "ignored-settings").write_text("published settings")
        self.git(self.source, "add", "-f", "ignored-settings")
        self.commit("Track the file formerly ignored")
        result = self.run_update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("could not merge the template while preserving local files", result.stderr)
        self.assertEqual("local settings", (self.template / "ignored-settings").read_text())
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "HEAD"))
        self.assertFalse(self.receipt.exists())

    def test_failed_refresh_does_not_capture_partial_copies_but_keeps_new_edits(self):
        runtime = self.runtime(self.template)
        (self.source / "managed-source").write_text("partially refreshed runtime\n")
        head = self.next_release()
        failed = self.run_update(install_status=23, partial_copy=True)
        self.assertEqual(23, failed.returncode, failed.stderr)
        self.assertEqual(head, self.git(self.template, "rev-parse", "HEAD"))
        self.assertEqual("updated installer", self.receipt.read_text().splitlines()[0])
        self.assertEqual(head, self.git(self.template, "rev-parse", "refs/hermes/runtime-update-pending"))
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "refs/hermes/runtime-source"))
        self.assertEqual("partially refreshed runtime\n", (runtime / "managed-source").read_text())
        (runtime / "managed-extra").write_text("new operator edit while refresh was pending\n")
        retried = self.run_update()
        self.assertEqual(0, retried.returncode, retried.stderr)
        installed = self.git(self.template, "rev-parse", "HEAD")
        self.assertEqual(head, self.git(self.template, "rev-parse", "HEAD^1"))
        self.assertEqual("managed-extra", self.git(self.template, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD^2"))
        self.assertEqual("new operator edit while refresh was pending\n", (self.template / "managed-extra").read_text())
        self.assertEqual(["updated installer", "update", str(self.template)], self.receipt.read_text().splitlines())
        self.assertEqual(b"preserve local memory", (runtime / "memory").read_bytes())
        self.assertEqual(installed, self.git(self.template, "rev-parse", "refs/hermes/runtime-source"))
        self.assertEqual("", self.git(self.template, "for-each-ref", "refs/hermes/runtime-update-pending"))
        self.assertEqual(installed, self.receipt.with_suffix(".commit").read_text().strip())

    def test_runtime_edits_are_captured_before_upstream_then_merged_and_installed(self):
        runtime = self.runtime(self.template)
        (runtime / "managed-source").write_text("operator runtime adaptation\n")
        upstream = self.next_release()
        result = self.run_update()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("operator runtime adaptation\n", (self.template / "managed-source").read_text())
        self.assertEqual(upstream, self.git(self.template, "rev-parse", "HEAD^2"))
        self.assertEqual(self.old, self.git(self.template, "rev-parse", "HEAD^1^"))
        installed = self.git(self.template, "rev-parse", "HEAD")
        self.assertEqual(installed, self.receipt.with_suffix(".commit").read_text().strip())
        self.assertEqual(installed, self.git(self.template, "rev-parse", "refs/hermes/runtime-source"))
        self.assertEqual("", self.git(self.template, "for-each-ref", "refs/hermes/runtime-update-pending"))

    def test_installer_preflight_refuses_to_refresh_uncaptured_runtime_changes(self):
        runtime = self.runtime(self.template)
        (runtime / "managed-source").write_text("extra local edit\n")
        target = self.next_release()
        self.git(self.template, "fetch", "origin")
        self.git(self.template, "update-ref", "refs/hermes/runtime-source", self.old)
        self.git(self.template, "update-ref", "refs/hermes/runtime-update-pending", target)

        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
             "from template_update import verify_runtime_capture; verify_runtime_capture(*map(Path, sys.argv[2:]))",
             str(self.template / "scripts"), str(self.template), str(runtime)],
            capture_output=True, text=True,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("uncaptured changes", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertEqual("extra local edit\n", (runtime / "managed-source").read_text())

    def test_legacy_fast_forward_capture_uses_original_head_as_its_parent(self):
        runtime = self.runtime(self.template)
        (runtime / "managed-source").write_text("old-runtime operator edit\n")
        self.git(self.source, "rm", "scripts/template_update.py")
        previous = self.commit("Previous installer used the old updater")
        self.git(self.template, "fetch", "origin")
        self.git(self.template, "merge", "--ff-only", "origin/release")
        shutil.copy2(ROOT / "scripts/template_update.py", self.source / "scripts/template_update.py")
        (self.source / "managed-source").write_text("new upstream managed source\n")
        upstream = self.next_release()
        self.git(self.template, "fetch", "origin")
        self.git(self.template, "merge", "--ff-only", "origin/release")
        self.assertEqual(previous, self.git(self.template, "rev-parse", "ORIG_HEAD"))
        result = subprocess.run(
            [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
             "from template_update import update; raise SystemExit(update(*sys.argv[2:], legacy_entry=True))",
             str(self.template / "scripts"), str(self.template), str(self.template)],
            env={**os.environ, "UPDATE_TEST_RECEIPT": str(self.receipt)}, capture_output=True, text=True,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Resolve the conflicts", result.stderr)
        self.assertEqual(previous, self.git(self.template, "rev-parse", "refs/hermes/runtime-source^"))
        self.assertEqual(upstream, self.git(self.template, "rev-parse", "release"))
        self.assertEqual(upstream, self.git(self.template, "rev-parse", "MERGE_HEAD"))
        self.assertEqual("old-runtime operator edit", self.git(self.template, "show", "HEAD:managed-source"))
        self.assertFalse(self.receipt.exists())

    def test_runtime_conflict_leaves_checkout_editable_and_resumes_after_abort_or_resolution(self):
        workspace = self.area / "workspace"
        workspace.mkdir()
        runtime = self.runtime(self.area)
        marker = runtime / "kanban-workflow/workspace-root"
        marker.parent.mkdir()
        marker.write_text(str(workspace) + "\n")
        (runtime / "managed-source").write_text("operator runtime adaptation\n")

        def allow_cleanup():
            for directory, _, _ in os.walk(self.template):
                Path(directory).chmod(0o700)

        self.addCleanup(allow_cleanup)
        protect_if_deployed(self.template, workspace, runtime)
        (self.source / "managed-source").write_text("changed upstream\n")
        self.commit("Change the same managed source upstream")
        result = self.run_update("--deployment-root", self.area)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Resolve the conflicts", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertIn("<<<<<<<", (self.template / "managed-source").read_text())
        self.assertTrue((self.template / "managed-source").stat().st_mode & 0o200)
        self.assertEqual("operator runtime adaptation\n", (runtime / "managed-source").read_text())
        captured = self.git(self.template, "rev-parse", "refs/hermes/runtime-source")
        self.assertEqual("", self.git(self.template, "for-each-ref", "refs/hermes/runtime-update-pending"))
        self.git(self.template, "merge", "--abort")
        conflict = self.run_update("--deployment-root", self.area)
        self.assertNotEqual(0, conflict.returncode)
        self.assertEqual(captured, self.git(self.template, "rev-parse", "refs/hermes/runtime-source"))
        (self.template / "managed-source").write_text("resolved source\n")
        self.git(self.template, "add", "managed-source")
        self.git(self.template, "commit", "-m", "Resolve the local adaptation")
        resolved = self.git(self.template, "rev-parse", "HEAD")
        resumed = self.run_update("--deployment-root", self.area)
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(resolved, self.git(self.template, "rev-parse", "HEAD"))
        self.assertEqual(resolved, self.git(self.template, "rev-parse", "refs/hermes/runtime-source"))
        self.assertEqual("resolved source\n", (self.template / "managed-source").read_text())
        self.assertEqual(0, self.template.stat().st_mode & 0o222)


if __name__ == "__main__":
    unittest.main()
