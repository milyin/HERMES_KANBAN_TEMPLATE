"""Exercise approved worker permissions at the native app-server boundary."""
# Copyright (c) 2026

from contextlib import nullcontext
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import kanban
import project_policy
import workprompts
from codex_session import WorkflowError, server_command
from worker_sandbox import DEFAULT_POLICY, launch_configuration, validate_policy


class WorkerSandboxTest(unittest.TestCase):
    def test_domain_and_mode_changes_render_only_validated_permissions(self):
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            workspace = home / "card"
            policy = {**DEFAULT_POLICY, "filesystem": "read-only", "network": {
                "enabled": True, "mode": "full", "allow_local_binding": True,
                "domains": {"Github.com": "allow", "*.blocked.example": "deny"},
            }}
            baseline, _ = launch_configuration(DEFAULT_POLICY, home, workspace)
            profile, overrides = launch_configuration(policy, home, workspace)
            text = "\n".join(overrides)
            self.assertNotEqual(baseline, profile)
            self.assertIn('"extends" = ":read-only"', text)
            self.assertIn('"github.com" = "allow"', text)
            self.assertIn('"*.blocked.example" = "deny"', text)
            self.assertIn('"allow_upstream_proxy" = false', text)
            self.assertIn(f'"{home / "kanban-workflow"}" = "deny"', text)
            self.assertIn('"trust_level" = "untrusted"', text)
            self.assertIn("features.network_proxy=true", overrides)
            self.assertIn("-c", server_command(Path("/private/app.sock"), "inherit", overrides))

    def test_rejects_executable_fields_and_non_hosts(self):
        for policy in ({**DEFAULT_POLICY, "hooks": {}},
                       {**DEFAULT_POLICY, "filesystem": "danger-full-access"},
                       {**DEFAULT_POLICY, "network": {**DEFAULT_POLICY["network"], "proxy_url": "http://host"}},
                       {**DEFAULT_POLICY, "network": {**DEFAULT_POLICY["network"], "domains": {
                           "https://example.com/path": "allow"}}},
                       {**DEFAULT_POLICY, "network": {**DEFAULT_POLICY["network"], "enabled": True}}):
            with self.subTest(policy=policy):
                with self.assertRaises(ValueError):
                    validate_policy(policy)

    def test_fresh_unapproved_checkout_or_app_key_uses_explicit_safe_default(self):
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            with patch.object(kanban, "hermes_home", return_value=home), \
                    patch.object(project_policy, "approved_sandbox", return_value=None), \
                    patch.object(workprompts, "recorded_repository", return_value=None) as binding:
                self.assertIsNone(kanban.approved_worker_sandbox())
                binding.return_value = home.parent / ".hermes-kanban-project-workflow"
                self.assertEqual({"revision": None, "policy": DEFAULT_POLICY}, kanban.approved_worker_sandbox())
                binding.return_value = None
                key = home / "kanban-workflow/credentials/github-app.pem"
                key.parent.mkdir(parents=True)
                key.write_bytes(b"non-secret fixture")
                self.assertEqual(DEFAULT_POLICY, kanban.approved_worker_sandbox()["policy"])

    def test_worker_refuses_different_effective_profile_before_starting_a_turn(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"GH_TOKEN": "fixture"}):
            home = Path(folder).resolve()
            workspace = home / "card"
            expected, overrides = launch_configuration(DEFAULT_POLICY, home, workspace)
            lease = Mock()
            client = Mock(permission_profile="previous-profile")
            approved = {"revision": "a" * 40, "policy": DEFAULT_POLICY}
            with patch.object(kanban, "hermes_home", return_value=home), \
                    patch.object(kanban, "app_server", return_value=nullcontext((client, None))) as server, \
                    patch.object(kanban, "resume_or_start", return_value="thread"):
                with self.assertRaisesRegex(WorkflowError, "approved sandbox profile"):
                    kanban.run_codex(home, 1, {"cwd": str(workspace)}, "instruction", "model", home / "log", lease,
                                    sandbox=approved)
                self.assertEqual(overrides, server.call_args.kwargs["config_overrides"])
                self.assertNotIn("GH_TOKEN", server.call_args.args[1])
                self.assertNotEqual(expected, client.permission_profile)
                client.start_turn.assert_not_called()

    def test_native_pending_domain_reports_the_committed_policy_path(self):
        denied = '{"status":"blocked","host":"example.org","reason":"not_allowed","decision":"deny"}'
        with TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            with patch.object(kanban, "workprompt_repository", return_value=repo):
                block = kanban.allowlist_block(repo / "app.log", denied, approved={"revision": "a" * 40})
            self.assertEqual(["example.org"], block["allowlist_hosts"])
            self.assertIn(str(repo / "codex-sandbox.json"), block["reason"])
            self.assertIn("commit and approve", block["reason"])
