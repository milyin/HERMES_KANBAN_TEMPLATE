import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_runner
from codex_session import WorkflowError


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
