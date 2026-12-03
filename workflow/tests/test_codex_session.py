import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from codex_session import CodexClient, RpcError


class HandoffHistoryTest(unittest.TestCase):
    def setUp(self):
        self.client = CodexClient(None)
        self.client.thread_id = "thread"

    def test_open_thread_starts_fresh_with_the_selected_permissions(self):
        with patch.object(self.client, "request", return_value={"thread": {"id": "new-thread"}}) as request:
            self.assertEqual("new-thread", self.client.open_thread(Path("/work"), "worker-model", permissions="sandbox"))
        request.assert_called_once_with("thread/start", {
            "cwd": "/work", "model": "worker-model", "approvalPolicy": "never", "permissions": "sandbox"})

    def test_handoff_requests_chat_summary_not_tool_output(self):
        initial = {"id": "initial", "items": [{"type": "userMessage", "content": [
            {"type": "text", "text": "internal worker instructions"}]}]}
        operator = {"id": "later", "items": [
            {"type": "userMessage", "content": [{"type": "text", "text": "Operator steer"}]},
            {"type": "agentMessage", "phase": "final_answer", "text": "Worker result"},
        ]}
        with patch.object(self.client, "request", return_value={"data": [operator, initial]}) as request:
            transcript = self.client.conversation("initial")
        request.assert_called_once_with("thread/turns/list", {
            "threadId": "thread", "limit": 12, "itemsView": "summary"})
        self.assertEqual(transcript, "User: Operator steer\nCodex: Worker result")

    def test_unsupported_summary_does_not_fetch_unbounded_history(self):
        failure = RpcError("thread/turns/list", {"code": -32602, "message": "list_turns is not supported"})
        with patch.object(self.client, "request", side_effect=failure) as request:
            transcript = self.client.conversation("initial")
        request.assert_called_once()
        self.assertIn("Inspect the saved Codex session", transcript)


if __name__ == "__main__":
    unittest.main()
