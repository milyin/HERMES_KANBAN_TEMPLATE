"""Exercise project worker settings at the native app-server boundary."""
# Copyright (c) 2026

from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import kanban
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

    def test_worker_rereads_settings_without_a_commit_and_defaults_when_absent(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            home = root / ".hermes-local"
            with patch.object(kanban, "hermes_home", return_value=home):
                self.assertIsNone(kanban.worker_sandbox_policy())
                checkout = workprompts.initialize(root / ".hermes-kanban-project-workflow")
                workprompts.register(home, checkout)
                self.assertEqual(DEFAULT_POLICY, kanban.worker_sandbox_policy())

                path = checkout / "codex-sandbox.json"
                custom = {**DEFAULT_POLICY, "filesystem": "read-only"}
                path.write_text(json.dumps(custom))
                self.assertEqual(custom, kanban.worker_sandbox_policy())
                path.write_text(json.dumps({**custom, "filesystem": "unsupported"}))
                with self.assertRaisesRegex(ValueError, "codex-sandbox.json"):
                    kanban.worker_sandbox_policy()
                path.unlink()
                self.assertEqual(DEFAULT_POLICY, kanban.worker_sandbox_policy())

    def test_unbound_runtime_with_app_key_uses_explicit_safe_default(self):
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            key = home / "kanban-workflow/credentials/github-app.pem"
            key.parent.mkdir(parents=True)
            key.write_bytes(b"non-secret fixture")
            with patch.object(kanban, "hermes_home", return_value=home):
                self.assertEqual(DEFAULT_POLICY, kanban.worker_sandbox_policy())

    def test_worker_refuses_different_effective_profile_before_starting_a_turn(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"GH_TOKEN": "fixture"}):
            home = Path(folder).resolve()
            workspace = home / "card"
            expected, overrides = launch_configuration(DEFAULT_POLICY, home, workspace)
            lease = Mock()
            client = Mock(permission_profile="previous-profile")
            with patch.object(kanban, "hermes_home", return_value=home), \
                    patch.object(kanban, "app_server", return_value=nullcontext((client, None))) as server, \
                    patch.object(kanban, "resume_or_start", return_value="thread"):
                with self.assertRaisesRegex(WorkflowError, "configured sandbox profile"):
                    kanban.run_codex(home, 1, {"cwd": str(workspace)}, "instruction", "model", home / "log", lease,
                                    sandbox=DEFAULT_POLICY)
                self.assertEqual(overrides, server.call_args.kwargs["config_overrides"])
                self.assertNotIn("GH_TOKEN", server.call_args.args[1])
                self.assertNotEqual(expected, client.permission_profile)
                client.start_turn.assert_not_called()

    def test_native_pending_domain_reports_the_live_policy_path(self):
        denied = '{"status":"blocked","host":"example.org","reason":"not_allowed","decision":"deny"}'
        with TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            with patch.object(kanban, "workprompt_repository", return_value=repo):
                block = kanban.allowlist_block(repo / "app.log", denied, sandbox=DEFAULT_POLICY)
            self.assertEqual(["example.org"], block["allowlist_hosts"])
            self.assertIn(str(repo / "codex-sandbox.json"), block["reason"])
            self.assertIn("commit the change", block["reason"])
