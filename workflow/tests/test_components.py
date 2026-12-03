import contextlib
import io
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import kanban
import repository


CARD = "t_a123"
PARENT = "t_b123"
RUN = "1"
BOARD = "test-project"


class ProjectHandoffTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.git(self.project, "init", "-b", "main")
        self.home = self.project / ".hermes-local"
        self.workspace = self.home / "kanban" / "workspaces" / CARD
        self.workspace.mkdir(parents=True)
        self.directory = self.home / "kanban-workflow" / "cards" / BOARD / CARD
        self.run_dir = self.directory / "runs" / RUN
        self.run_id = RUN
        self.run_dir.mkdir(parents=True)
        (self.home / "kanban-workflow" / "project-ref").write_text("refs/remotes/origin/main\n")
        (self.home / "kanban-workflow" / kanban.CODEX_MODEL_FILE).write_text("test-model\n")
        self.manifest = {
            "version": 1, "slug": BOARD, "board": BOARD, "name": "Fixture project",
            "workspace": {"url": "example/workspace", "base_branch": "main"},
            "repositories": [
                {"url": "example/client", "path": "repos/client", "base_branch": "main", "final_branch": "release",
                 "source_url": "upstream/client"},
                {"url": "example/server", "path": "repos/server", "base_branch": "main"},
                {"url": "example/shared", "path": "repos/shared"},
            ],
        }
        (self.project / "hermes-project.json").write_text(json.dumps(self.manifest))
        self.git(self.project, "add", "hermes-project.json")
        self.git(self.project, "commit", "-m", "Approved policy")
        self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD")

        self.revisions = {}
        self.remotes = {}
        env = {
            "HERMES_HOME": str(self.home), "HERMES_KANBAN_HOME": str(self.home),
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        for index, name in enumerate(("client", "server", "shared", "upstream")):
            remote = self.root / name
            remote.mkdir()
            self.git(remote, "init", "-b", "main")
            self.git(remote, "commit", "--allow-empty", "-m", name)
            self.revisions[name] = self.git(remote, "rev-parse", "HEAD")
            self.remotes[name] = remote
            repo = "upstream/client" if name == "upstream" else f"example/{name}"
            env[f"GIT_CONFIG_KEY_{index}"] = f"url.{remote}.insteadOf"
            env[f"GIT_CONFIG_VALUE_{index}"] = f"https://github.com/{repo}"
        env["GIT_CONFIG_COUNT"] = "4"
        with_env = patch.dict(os.environ, env)
        self.addCleanup(with_env.stop)
        with_env.start()
        for key in ("HERMES_KANBAN_TASK", "HERMES_DELEGATED_CHILD_CONTEXT"):
            os.environ.pop(key, None)

        self.database = self.home / "kanban" / "board.db"
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(f"""
                CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT, status TEXT, assignee TEXT, current_run_id INTEGER);
                CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER);
                INSERT INTO tasks VALUES ('{CARD}', 'Task text', 'running', 'developer', {RUN});
            """)
        self.published = {}
        self.predecessors = {}
        self.parent_cards = {}
        self.parents = []
        app = patch.object(kanban, "command", side_effect=self.hermes)
        self.addCleanup(app.stop)
        app.start()
        gh = patch.object(repository, "command", side_effect=self.github)
        self.addCleanup(gh.stop)
        gh.start()
        self.git_command = subprocess.run
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))

    def git(self, cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), "-c", "user.name=Test",
                                        "-c", "user.email=test@example.invalid", *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def card(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            body, status = db.execute("SELECT body, status FROM tasks WHERE id = ?", (CARD,)).fetchone()
        return dict(id=CARD, title="Two component changes", body=body, status=status,
                    assignee="developer", current_run_id=int(self.run_id), workspace_kind="scratch",
                    workspace_path=str(self.workspace))

    def hermes(self, args, **kwargs):
        self.assertEqual(args[:4], ["hermes", "kanban", "--board", BOARD])
        if args[4] == "boards":
            return json.dumps([{"slug": BOARD, "db_path": str(self.database)}])
        self.assertEqual(args[4:7], ["show", "--json", "--"])
        if args[7] != CARD:
            return json.dumps(self.parent_cards[args[7]])
        return json.dumps({"task": self.card(), "runs": [], "comments": [], "parents": self.parents})

    def github(self, args, **kwargs):
        if args[:3] == ["gh", "pr", "list"]:
            match = self.published.get(args[4])
            return json.dumps([match] if match else [])
        if args[:3] == ["gh", "pr", "view"]:
            if args[3] in self.predecessors:
                return json.dumps(self.predecessors[args[3]])
            return json.dumps(self.published[args[5]])
        result = self.git_command(args, input=None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, **kwargs)
        if result.returncode:
            raise repository.WorkflowError(result.stderr)
        return result.stdout.strip()

    def invoke(self, subcommand, with_run=True):
        output = io.StringIO()
        args = ["kanban.py", subcommand, CARD, *([self.run_id] if with_run else []), "--board", BOARD]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(output):
            code = kanban.main()
        return code, json.loads(output.getvalue())

    def run_candidate(self, *, write_names=("client", "server"), pins=("shared",), dirty_pin=False,
                      overrides=None, merge_final=False):
        specs = [{"name": name, "repository": f"example/{name}", "mode": "pr", "branch": "main"}
                 for name in write_names]
        for item in specs:
            item.update((overrides or {}).get(item["name"], {}))
        specs += [{"name": name, "repository": f"example/{name}", "mode": "read_only",
                   "revision": self.revisions[name]} for name in pins]
        kanban.save(self.run_dir / "intake.json", dict(
            instruction="Exercise every component", deliverable="pr" if write_names else "other", components=specs,
        ))
        client = MagicMock()
        client.completed = {"turn": {"status": "completed"}}
        client.messages = {}

        def finish_test(cwd, model, instruction):
            self.assertEqual(cwd, self.workspace)
            self.assertIn("The host publishes", instruction)
            for name in write_names:
                checkout = self.workspace / "repos" / name
                self.assertIn(f"repos/{name}", instruction)
                if merge_final:
                    self.git(checkout, "merge", "--no-ff", "refs/remotes/origin/release", "-m", "Integrate final")
                self.git(checkout, "commit", "--allow-empty", "-m", f"Tested {name}")
            if dirty_pin:
                (self.workspace / "repos" / pins[0] / "changed").touch()
            (self.workspace / "tests.log").write_text("test evidence")
            client.messages["turn"] = json.dumps(dict(
                status="ready", summary="Changes ready", verification="Tests run",
                pr_url=None, verification_checkout=None, artifacts=["tests.log"],
                pull_requests=[dict(component=name, pr_url=None, verification_checkout=None)
                               for name in write_names],
            ))
            return "turn"

        client.start_turn.side_effect = finish_test
        with patch.object(kanban, "app_server", return_value=contextlib.nullcontext((client, None))), \
                patch.object(kanban, "resume_or_start", return_value="thread"), \
                patch.object(kanban, "wait_for_handoff", return_value=False):
            code, result = self.invoke("run")
        self.assertEqual(code, 0)
        return result

    def publish(self, candidate, name, number, *, base="main"):
        entry = next(item for item in candidate["metadata"]["components"] if item["name"] == name)
        repo = f"example/{name}"
        self.published[repo] = dict(url=f"https://github.com/{repo}/pull/{number}", state="OPEN",
                                    headRefName=f"kanban/{CARD}", baseRefName=base, isDraft=True,
                                    headRefOid=entry["head_sha"], headRepository={"nameWithOwner": repo},
                                    mergeable="MERGEABLE", statusCheckRollup=[])

    def stack(self, repository="client", *, linked=True):
        remote = self.remotes[repository]
        branch = f"kanban/{PARENT}"
        self.git(remote, "switch", "-c", branch)
        self.git(remote, "commit", "--allow-empty", "-m", "Tested predecessor")
        sha = self.git(remote, "rev-parse", "HEAD")
        self.git(remote, "switch", "main")
        repo = f"example/{repository}"
        url = f"https://github.com/{repo}/pull/7"
        self.predecessors[url] = dict(url=url, state="OPEN", headRefName=branch, headRefOid=sha,
                                      headRepository={"nameWithOwner": repo}, baseRefName="release")
        self.parent_cards[PARENT] = {
            "task": {"id": PARENT, "status": "done", "body": f"## References\n\n- <{url}>\n"},
            "events": [{"kind": "completed", "run_id": 12}],
            "runs": [
                {"id": 11, "profile": "developer", "outcome": "review_requested",
                 "metadata": {"pr_url": url, "head_sha": sha}},
                {"id": 12, "profile": "reviewer", "outcome": "completed", "metadata": {"approved_prs": {url: sha}}},
            ],
        }
        self.parents = [PARENT] if linked else []
        return self.predecessors[url]

    def next_run(self):
        self.run_id = str(int(self.run_id) + 1)
        self.run_dir = self.directory / "runs" / self.run_id
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE tasks SET current_run_id = ?", (int(self.run_id),))

    def run_stack(self):
        return self.run_candidate(write_names=("client",), pins=(),
                                  overrides={"client": {"stack_parent": PARENT, "branch": f"kanban/{PARENT}"}})

    def retargeted_intake(self, *, valid_merge):
        predecessor = self.stack()
        candidate = self.run_stack()
        self.assertEqual(candidate["status"], "awaiting_publication")
        self.publish(candidate, "client", 11, base=f"kanban/{PARENT}")
        self.assertEqual(self.invoke("handoff")[1]["status"], "ready")
        remote = self.remotes["client"]
        self.git(remote, "switch", "-c", "release")
        self.git(remote, "merge", "--no-ff", f"kanban/{PARENT}", "-m", "Merged predecessor")
        merge = self.git(remote, "rev-parse", "HEAD")
        predecessor.update(state="MERGED", mergeCommit={"oid": merge if valid_merge else "f" * 40})
        self.parent_cards[PARENT]["task"]["status"] = "archived"
        published = self.published["example/client"]
        published["baseRefName"] = "release"
        checkout = self.workspace / "repos/client"
        self.git(remote, "fetch", str(checkout), f"HEAD:refs/heads/kanban/{CARD}")
        self.next_run()
        return candidate, checkout, {"client": {"pr": published["url"], "branch": None}}

    def test_multiple_candidates_publish_independently_and_all_links_are_written_once(self):
        candidate = self.run_candidate()
        self.assertEqual(candidate["status"], "awaiting_publication")
        self.assertEqual(candidate["metadata"]["title"], "Two component changes")
        by_name = {item["name"]: item for item in candidate["metadata"]["components"]}
        self.assertEqual(by_name["client"]["base_sha"], self.revisions["client"])
        self.assertNotEqual(by_name["client"]["base_sha"], self.revisions["upstream"])
        self.assertEqual(by_name["shared"]["head_sha"], self.revisions["shared"])
        self.assertEqual(candidate["artifacts"], [str(self.workspace / "tests.log")])
        self.assertNotIn("References", self.card()["body"])
        self.publish(candidate, "client", 11)
        _, incomplete = self.invoke("handoff")
        self.assertEqual(incomplete["status"], "awaiting_publication")
        self.assertIn("example/server", incomplete["publication_problem"])
        self.assertNotIn("References", self.card()["body"])
        self.publish(candidate, "server", 12)
        _, ready = self.invoke("handoff")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["references_writeback"]["status"], "verified")
        self.assertEqual(len(ready["metadata"]["pull_requests"]), 2)
        self.assertNotIn("pr_url", ready["metadata"])
        self.assertEqual(ready["artifacts"], candidate["artifacts"])
        body = self.card()["body"]
        self.assertIn("<https://github.com/example/client/pull/11>", body)
        self.assertIn("<https://github.com/example/server/pull/12>", body)
        _, retried = self.invoke("handoff")
        self.assertEqual(retried, ready)
        self.assertEqual(self.card()["body"], body)
        _, inspected = self.invoke("inspect", with_run=False)
        self.assertEqual(inspected["pull_requests"], ready["metadata"]["pull_requests"])

    def test_single_candidate_in_an_unrelated_workspace_keeps_legacy_metadata(self):
        candidate = self.run_candidate(write_names=("client",), pins=())
        self.assertEqual(candidate["status"], "awaiting_publication")
        self.publish(candidate, "client", 11)
        _, ready = self.invoke("handoff")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["metadata"]["pr_url"], "https://github.com/example/client/pull/11")
        self.assertEqual(ready["metadata"]["verification_checkout"], str(self.workspace / "repos/client"))

    def test_read_only_investigation_and_modified_pin(self):
        ready = self.run_candidate(write_names=())
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["metadata"]["pull_requests"], [])
        self.assertEqual(ready["metadata"]["components"][0]["head_sha"], self.revisions["shared"])
        (self.run_dir / "result.json").unlink()
        blocked = self.run_candidate(write_names=(), dirty_pin=True)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("Read-only component shared", blocked["reason"])
        self.assertNotIn("References", self.card()["body"])

    def test_stack_uses_same_repo_exact_direct_parent_approval(self):
        predecessor = self.stack()
        result = self.run_stack()
        self.assertEqual(result["status"], "awaiting_publication")
        component = result["metadata"]["components"][0]
        self.assertEqual(component["base_sha"], predecessor["headRefOid"])
        self.assertEqual(component["stack_parent"], PARENT)
        self.assertEqual(component["stack_base"]["head_sha"], predecessor["headRefOid"])
        self.publish(result, "client", 11, base=f"kanban/{PARENT}")
        predecessor["headRefOid"] = "d" * 40
        handoff = self.invoke("handoff")[1]
        self.assertEqual(handoff["status"], "awaiting_publication")
        self.assertIn("approved head", handoff["publication_problem"])

    def test_stack_refuses_a_non_parent(self):
        self.stack(linked=False)
        result = self.run_stack()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("not a direct parent", result["reason"])
        self.assertFalse((self.workspace / "repos/client").exists())

    def test_stack_refuses_foreign_repo_approval_and_pr_head(self):
        self.stack("server")
        result = self.run_stack()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("no unique internally approved PR for example/client", result["reason"])
        (self.run_dir / "result.json").unlink()
        predecessor = self.stack()
        predecessor["headRepository"]["nameWithOwner"] = "other/client"
        result = self.run_stack()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("approved head", result["reason"])

    def test_retarget_retains_thread_and_checkout_and_uses_actual_final_tip(self):
        first, checkout, overrides = self.retargeted_intake(valid_merge=True)
        original_thread = kanban.load(self.directory / "thread.json")
        retargeted = self.run_candidate(write_names=("client",), pins=(), overrides=overrides, merge_final=True)
        self.assertEqual(retargeted["status"], "awaiting_publication")
        evidence = retargeted["metadata"]["components"][0]
        self.assertEqual(evidence["checkout"], str(checkout))
        self.assertTrue(evidence["stack_retargeted"])
        self.assertEqual(evidence["base_branch"], "release")
        self.assertEqual(evidence["base_sha"], self.git(self.remotes["client"], "rev-parse", "release"))
        self.assertNotEqual(evidence["head_sha"], first["metadata"]["components"][0]["head_sha"])
        self.assertEqual(kanban.load(self.directory / "thread.json"), original_thread)
        self.publish(retargeted, "client", 11, base="release")
        self.assertEqual(self.invoke("handoff")[1]["status"], "ready")

    def test_retarget_rejects_a_merged_predecessor_absent_from_final(self):
        first, checkout, overrides = self.retargeted_intake(valid_merge=False)
        result = self.run_candidate(write_names=("client",), pins=(), overrides=overrides, merge_final=True)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("absent from release", result["reason"])
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), first["metadata"]["components"][0]["head_sha"])


if __name__ == "__main__":
    unittest.main()
