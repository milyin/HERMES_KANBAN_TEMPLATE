import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

WORKFLOW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKFLOW.parent / "scripts"))
sys.path.insert(0, str(WORKFLOW))
import codex_runner
import kanban
from codex_session import WorkflowError


class ActiveCardRunTest(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(card="t_a1", board="project", run_id=42)
        self.show = {
            "task": {"id": self.args.card, "status": "running", "assignee": "builder", "workspace_path": "/workspace"},
            "runs": [{"id": self.args.run_id, "status": "running", "profile": "builder"}],
            "events": [{"kind": "claimed", "run_id": self.args.run_id, "payload": {"source_status": "ready"}}],
            "comments": [],
        }
        read_card = patch.object(kanban, "read_card_data", return_value=self.show)
        read_card.start()
        self.addCleanup(read_card.stop)

    def test_run_uses_the_board_assignment_and_active_run(self):
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": self.args.card,
                                    "HERMES_KANBAN_BOARD": self.args.board,
                                    "HERMES_KANBAN_RUN_ID": str(self.args.run_id)}):
            card, _ = kanban.read_running_card(self.args)
        self.assertEqual(card["current_run_id"], self.args.run_id)

    def test_active_run_from_review_lane_cannot_launch_codex(self):
        self.show["events"][0]["payload"]["source_status"] = "review"
        with self.assertRaisesRegex(WorkflowError, "active card run is a review"):
            kanban.read_running_card(self.args)

    def test_worker_cannot_launch_a_run_owned_by_another_card(self):
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_a2",
                                    "HERMES_KANBAN_BOARD": self.args.board,
                                    "HERMES_KANBAN_RUN_ID": str(self.args.run_id)}):
            with self.assertRaisesRegex(WorkflowError, "does not match the dispatched board, card and run"):
                kanban.read_running_card(self.args)


class CodexModelSelectionTest(unittest.TestCase):
    def test_only_project_configured_authors_set_model_from_comments(self):
        comments = [{"author": "release-lead", "body": "model: approved-model"},
                    {"author": "default", "body": "model: unapproved-model"}]
        with tempfile.TemporaryDirectory() as area:
            repository = Path(area)
            (repository / "board.yaml").write_text("model_override_comment_authors: [release-lead]\n")
            with patch.object(codex_runner, "workprompt_repository", return_value=repository):
                self.assertEqual(codex_runner.codex_model({}, comments, "fallback"), "approved-model")
                self.assertEqual(codex_runner.codex_model({"body": "model: card-model"}, comments, "fallback"),
                                 "card-model")


class CompletedHandoffTest(unittest.TestCase):
    def run_completed(self, log_path, finish):
        client = MagicMock()
        client.completed = {"turn": {"status": "completed"}}
        client.start_turn.return_value = "turn"
        client.open_thread.return_value = "thread"
        lease = MagicMock()
        with ExitStack() as stack:
            for name, replacement in (
                ("save", MagicMock()),
                ("app_server", MagicMock(return_value=nullcontext((client, None)))),
                ("wait_for_handoff", MagicMock(return_value=False)),
                ("read_report", MagicMock(return_value={"status": "ready"})),
                ("finish", finish),
            ):
                stack.enter_context(patch.object(codex_runner, name, replacement))
            result = codex_runner.run_codex(
                log_path.parent, 1, {"cwd": str(log_path.parent)},
                "instruction", "model", log_path, lease,
            )
            client.open_thread.assert_called_once_with(log_path.parent, "model", permissions=None)
            return result

    def test_recovered_network_denial_does_not_override_verified_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "app-server.log"
            log.write_text('Network access to "cafe.github.com" was blocked: '
                           'domain is not on the allowlist for the current sandbox mode.')
            finish = MagicMock(return_value={"status": "ready", "metadata": {"head_sha": "verified"}})
            result = self.run_completed(log, finish)
        self.assertEqual(result["status"], "ready")
        finish.assert_called_once()

    def test_recovered_denial_does_not_hide_failed_checkout_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "app-server.log"
            log.write_text('Network access to "cafe.github.com" was blocked: '
                           'domain is not on the allowlist for the current sandbox mode.')
            with self.assertRaisesRegex(WorkflowError, "Uncommitted files"):
                self.run_completed(log, MagicMock(side_effect=WorkflowError("Uncommitted files remain")))


if __name__ == "__main__":
    unittest.main()
