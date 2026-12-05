# Copyright (c) 2026

from contextlib import closing, nullcontext, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_runner
import kanban
import project
import repository
import workprompts


CARD = "t_a192"
NATIVE_BRANCH = f"wt/{CARD}"
WORKER_RUN = 1
PR_URL = "https://github.com/example/repo/pull/42"


class PlainWorktreeTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.git(self.source, "init", "-b", "main")
        (self.source / "AGENTS.md").write_text("Explicit project instructions.\n")
        (self.source / "message.txt").write_text("original\n")
        (self.source / ".gitignore").write_text("/test-results.log\n")
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-m", "Repository instructions and starting state")
        self.start = self.git(self.source, "rev-parse", "HEAD")
        self.workspace = self.source / ".worktrees" / CARD
        self.git(self.source, "worktree", "add", "-b", NATIVE_BRANCH, str(self.workspace), "HEAD")
        self.runtime = self.root / ".hermes-local"
        state = self.runtime / "kanban-workflow"
        state.mkdir(parents=True)
        (self.runtime / project.WORKSPACE_ROOT_FILE).write_text(str(self.source) + "\n")
        kanban.save(self.runtime / project.PLAIN_REPOSITORY_FILE,
                    {"slug": "source", "name": "Source", "board": "default"})
        (state / kanban.CODEX_MODEL_FILE).write_text("test-model\n")
        self.directory = state / "cards" / "default" / CARD
        self.run_dir = self.directory / "runs" / str(WORKER_RUN)
        self.database = self.runtime / "kanban.db"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT, status TEXT, assignee TEXT, current_run_id INTEGER);
                CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER);
                INSERT INTO tasks VALUES ('t_a192', 'Implement issue', 'running', 'developer', 1);
            """)
        worker_env = patch.dict(os.environ, {
            "HERMES_HOME": str(self.runtime), "HERMES_KANBAN_HOME": str(self.runtime),
            "HERMES_KANBAN_TASK": CARD, "HERMES_KANBAN_BOARD": "default",
            "HERMES_KANBAN_RUN_ID": str(WORKER_RUN), "HERMES_KANBAN_DB": str(self.database),
        })
        worker_env.start()
        self.addCleanup(worker_env.stop)
        os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        stub = patch.object(kanban, "command", side_effect=self.hermes)
        stub.start()
        self.addCleanup(stub.stop)
        self.branch = NATIVE_BRANCH

    def git(self, worktree, *args):
        return subprocess.check_output(
            ["git", "-C", str(worktree), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()

    def card_body(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT body FROM tasks").fetchone()[0]

    def hermes(self, args, **kwargs):
        self.assertEqual(args, ["hermes", "kanban", "--board", "default", "show", "--json", "--", CARD])
        return json.dumps({"task": {
            "id": CARD, "title": "Work in the native repository", "body": self.card_body(),
            "status": "running", "assignee": "developer", "current_run_id": WORKER_RUN,
            "workspace_kind": "worktree", "workspace_path": str(self.workspace), "branch_name": self.branch,
        }, "runs": [], "comments": []})

    def invoke(self, subcommand, *options):
        output = StringIO()
        launcher = codex_runner if subcommand in ("run", "session") else kanban
        args = [launcher.__file__, subcommand, CARD]
        if subcommand in ("run", "session"):
            args.append(str(WORKER_RUN))
        args.extend(options)
        with patch.object(sys, "argv", args), redirect_stdout(output):
            code = launcher.main()
        self.assertEqual(0, code, output.getvalue())
        return json.loads(output.getvalue())

    def setup_pr_origin(self):
        self.git(self.source, "remote", "add", "origin", "https://github.com/example/repo.git")
        self.git(self.source, "update-ref", "refs/remotes/origin/main", self.start)
        self.git(self.source, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    def run_developer(self, *, new_pr=False, pr_url=None, verification_checkout=None,
                      excerpt="Implement the test change.", excluded=(), existing_pr=None):
        task_file = self.run_dir / "task excerpts.md"
        task_file.parent.mkdir(parents=True, exist_ok=True)
        task_file.write_bytes(excerpt.encode("utf-8"))
        options = ["--instruction-file", str(task_file)]
        if new_pr:
            options.append("--new-pr")
        if existing_pr is not None:
            options.extend(["--pr", existing_pr])
        client = MagicMock()
        client.completed = {"turn": {"status": "completed"}}
        client.messages = {}
        kanban.save(self.run_dir.parent.parent / "thread.json",
                    {"thread_id": "old-thread", "cwd": "/old/workspace", "started": False})

        def finish_test(cwd, model, instruction):
            self.assertEqual(self.workspace, cwd)
            self.assertIn(self.branch, instruction)
            self.assertIn("AGENTS.md", instruction)
            self.assertTrue(instruction.endswith(excerpt))
            for text in excluded:
                self.assertNotIn(text, instruction)
            self.assertEqual("Explicit project instructions.\n", (cwd / "AGENTS.md").read_text())
            (cwd / "message.txt").write_text("tested change\n")
            self.git(cwd, "commit", "-am", "Implement and test the card")
            (cwd / "test-results.log").write_text("all tests passed\n")
            client.messages["turn"] = json.dumps({
                "status": "ready", "summary": "Changed and committed", "verification": "Tests passed",
                "pr_url": pr_url, "verification_checkout": verification_checkout,
                "pull_requests": [], "artifacts": ["test-results.log"],
            })
            return "turn"

        def open_thread(_cwd, _model, *, permissions=None):
            client.permission_profile = permissions
            return "thread"

        client.start_turn.side_effect = finish_test
        client.open_thread.side_effect = open_thread
        with patch.object(codex_runner, "app_server", return_value=nullcontext((client, None))) as server, \
                patch.object(codex_runner, "wait_for_handoff", return_value=False):
            result = self.invoke("run", *options)
        self.worker_environment = server.call_args.args[1] if server.called else {}
        return result

    def github_pr(self, url, target):
        self.assertEqual(PR_URL, url)
        self.assertEqual("example/repo", target)
        return {
            "url": url, "state": "OPEN", "headRefName": self.branch, "baseRefName": "main",
            "headRefOid": self.git(self.workspace, "rev-parse", "HEAD"),
            "headRepository": {"nameWithOwner": "example/repo"}, "mergeable": "MERGEABLE",
        }

    def test_session_offers_the_managed_root_session_command(self):
        kanban.save(self.run_dir / "result.json", {"status": "ready"})
        kanban.save(self.directory / "thread.json", {"thread_id": "thread", "started": True})
        launcher = self.root / "session.sh"
        launcher.write_text("#!/usr/bin/env bash\n# Local command\n")
        launcher.chmod(0o755)
        self.assertIn(" connect ", self.invoke("session")["operator_command"])
        launcher.write_text(
            "#!/usr/bin/env bash\n# Copyright (c) 2026\n# Generated by the Hermes Kanban installer.\n"
            "# Hermes Kanban session launcher.\n"
        )
        self.assertEqual(f"./session.sh {CARD} --board default", self.invoke("session")["operator_command"])

    def test_native_local_work_and_review_without_remote_or_manifest(self):
        original_body = self.card_body()
        prompts = self.root / "workprompts"
        workprompts.initialize(prompts, templates={
            "developer": "  Run the extra parser checks.\n\nAsk the Coordinator on the card.\n",
        })
        workprompts.edit_memory(prompts, "developer", expected_commit=workprompts.prompt_commit(prompts),
                                facts={"parser-fixtures": "The parser fixtures also exercise UTF-8 paths.\n"},
                                escalations={})
        workprompts.register(self.runtime, prompts)
        (prompts / "developer/prompt.md").write_text("Uncommitted draft\n")
        excerpt = 'Project guidance\r\n\r\n  Run the extra parser checks.\r\n  Test the "${input}" case.\r\n'
        result = self.run_developer(excerpt=excerpt, excluded=("Ask the Coordinator", "parser fixtures", "Uncommitted draft"))
        self.assertEqual("ready", result["status"])
        self.assertEqual(excerpt, kanban.load(self.run_dir / "intake.json")["instruction"])
        self.assertEqual(original_body, self.card_body())
        self.assertEqual(result, kanban.load(self.run_dir / "result.json"))
        self.assertEqual("thread", kanban.load(self.run_dir.parent.parent / "thread.json")["thread_id"])
        evidence = result["metadata"]
        self.assertEqual(NATIVE_BRANCH, evidence["worktree_branch"])
        self.assertEqual(self.start, evidence["starting_head_sha"])
        self.assertNotEqual(self.start, evidence["head_sha"])
        self.assertIsNone(evidence["repository"])
        self.assertIsNone(evidence["unpushed_commits"])
        self.assertEqual([str(self.workspace / "test-results.log")], result["artifacts"])
        self.assertEqual(self.start, self.git(self.source, "rev-parse", "HEAD"))
        self.assertEqual("original\n", (self.source / "message.txt").read_text())
        self.assertFalse((self.workspace / "repository").exists())
        self.assertFalse((self.workspace / "components").exists())
        self.assertEqual(evidence["head_sha"], self.invoke("inspect")["head_sha"])
        self.git(self.workspace, "commit", "--allow-empty", "-m", "Post-handoff change")
        self.assertIn("changed after", self.invoke("inspect")["workspace_problem"])

    def test_verified_pr_uses_native_branch_and_records_exact_base_and_references(self):
        self.setup_pr_origin()
        self.git(self.workspace, "switch", "-c", "card/custom-branch")
        self.branch = "card/custom-branch"
        with patch.object(repository, "read_pr", side_effect=self.github_pr):
            result = self.run_developer(new_pr=True, pr_url=PR_URL)
            reviewer = self.invoke("inspect")
        self.assertEqual("ready", result["status"])
        self.assertEqual("verified", result["references_writeback"]["status"])
        self.assertIn(PR_URL, self.card_body())
        self.assertNotIn("components", result["metadata"])
        for evidence in (result["metadata"], reviewer):
            self.assertEqual("card/custom-branch", evidence["worktree_branch"])
            self.assertEqual("main", evidence["base_branch"])
            self.assertEqual(evidence["head_sha"], evidence["published_head_sha"])
            self.assertEqual(str(self.workspace), evidence["verification_checkout"])

    def test_native_app_worktree_passes_auth_to_codex(self):
        import github_app

        self.setup_pr_origin()
        config = {"slug": "fixture-app"}

        with patch.object(github_app, "read_project_config", return_value=config), \
                patch.object(github_app, "load_config", return_value=config), \
                patch.object(github_app, "developer_tokens", return_value={"example/repo": "fixture-token"}) as tokens, \
                patch.object(repository, "read_pr", side_effect=self.github_pr):
            result = self.run_developer(existing_pr=PR_URL, pr_url=PR_URL)
        self.assertEqual("ready", result["status"])
        self.assertEqual(PR_URL, kanban.load(self.directory / "work.json")["initial_pr"])
        self.assertEqual("fixture-token", self.worker_environment["GH_TOKEN"])
        tokens.assert_called_once_with(config, ["example/repo"])

    def test_single_repository_cards_reject_nested_verification_checkout(self):
        self.setup_pr_origin()
        with patch.object(repository, "read_pr", side_effect=self.github_pr):
            result = self.run_developer(new_pr=True, pr_url=PR_URL, verification_checkout="nested")
        self.assertEqual("blocked", result["status"])
        self.assertIn("native Hermes card worktree", result["reason"])
        self.assertNotIn(PR_URL, self.card_body())
        self.assertEqual([str(self.workspace / "test-results.log")], result["artifacts"])

    def test_wrong_worktree_branch_cannot_launch_codex(self):
        self.branch = "card/wrong-branch"
        result = self.run_developer()
        self.assertEqual("blocked", result["status"])
        self.assertIn("Expected the Hermes branch card/wrong-branch", result["reason"])
        self.assertEqual(self.start, self.git(self.workspace, "rev-parse", "HEAD"))

    def test_independent_checkout_cannot_impersonate_the_hermes_worktree(self):
        separate = self.root / "different clone"
        self.git(self.root, "clone", "--branch", NATIVE_BRANCH, str(self.source), str(separate))
        self.workspace = separate
        result = self.run_developer()
        self.assertEqual("blocked", result["status"])
        self.assertIn("does not belong to this board", result["reason"])
        self.assertEqual(self.start, self.git(separate, "rev-parse", "HEAD"))


if __name__ == "__main__":
    unittest.main()
