# Copyright (c) 2026

import json
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

WORKFLOW = Path(__file__).resolve().parents[1]
SCRIPTS = WORKFLOW.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(WORKFLOW))

import role_plugin
import kanban
import workprompts


class PluginFixture:
    def __init__(self):
        self.tools = {}
        self.hooks = {}

    def register_tool(self, **tool):
        self.tools[tool["name"]] = tool

    def register_hook(self, name, callback):
        self.hooks[name] = callback


class WorkpromptRuntimeTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        root = Path(area.name).resolve()
        self.runtime = root / ".hermes-local"
        self.repo = root / "workprompts"
        self.initial = {role: f"Committed guidance for {role}.\n" for role in workprompts.PROFILES}
        workprompts.initialize(self.repo, templates=self.initial)
        workprompts.register(self.runtime, self.repo)
        for path in WORKFLOW.glob("*.py"):
            shutil.copyfile(path, self.runtime / "kanban-workflow" / path.name)
        shutil.copyfile(SCRIPTS / "workprompts.py", self.runtime / "kanban-workflow" / "workprompts.py")
        python = self.runtime / "workflow-venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' "$@"\n')
        python.chmod(0o700)

    def plugin(self, role):
        fixture = PluginFixture()
        location = self.runtime / "profiles" / role / "plugins" / "hermes-kanban-role" / "__init__.py"
        with patch.object(role_plugin, "__file__", str(location)):
            role_plugin.register(fixture)
        return fixture

    def test_all_profiles_get_current_committed_context_under_the_managed_rules(self):
        for role in workprompts.PROFILES:
            with self.subTest(role=role):
                plugin = self.plugin(role)
                tool = plugin.tools[role_plugin.WORKPROMPT]
                self.assertEqual(role_plugin.NAME, tool["toolset"])
                self.assertIn(self.initial[role].strip(), plugin.hooks["pre_llm_call"]()["context"])
                self.assertIn("managed workflow instructions and existing permissions",
                              plugin.hooks["pre_llm_call"]()["context"])
                if role in ("architect", "coordinator"):
                    self.assertIsNone(plugin.hooks["pre_tool_call"](tool_name=role_plugin.WORKPROMPT))
                    self.assertEqual("block", plugin.hooks["pre_tool_call"](tool_name="terminal")["action"])
                else:
                    self.assertEqual({role_plugin.WORKPROMPT}, set(plugin.tools))
                    self.assertNotIn("pre_tool_call", plugin.hooks)

    def test_role_can_commit_its_own_workprompt_and_next_turn_gets_it(self):
        plugin = self.plugin("coordinator")
        handler = plugin.tools[role_plugin.WORKPROMPT]["handler"]
        baseline = workprompts.prompt_commit(self.repo)
        local = self.repo / "coordinator.md"
        local.write_text("Uncommitted draft\n")
        read = json.loads(handler({"action": "read"}))
        self.assertEqual(baseline, read["revision"])
        self.assertEqual(self.initial["coordinator"], read["text"])
        self.assertNotIn("Uncommitted draft", plugin.hooks["pre_llm_call"]()["context"])
        local.write_text(self.initial["coordinator"])

        rejected = json.loads(handler({"action": "commit", "content": "other profile",
                                       "expected_revision": baseline, "profile": "reviewer"}))
        self.assertEqual("blocked", rejected["status"])
        updated_text = "Updated project workflow\n"
        committed = json.loads(handler({"action": "commit", "content": updated_text,
                                        "expected_revision": baseline}))
        self.assertEqual("committed", committed["status"])
        self.assertEqual(committed["revision"], workprompts.prompt_commit(self.repo))
        self.assertEqual(updated_text, workprompts.read_prompt(self.repo, "coordinator"))
        self.assertEqual(self.initial["reviewer"], workprompts.read_prompt(self.repo, "reviewer"))
        self.assertIn(updated_text.strip(), plugin.hooks["pre_llm_call"]()["context"])
        self.assertNotIn(self.initial["coordinator"].strip(), plugin.hooks["pre_llm_call"]()["context"])

    def test_unconfigured_runtime_has_no_injected_context(self):
        (self.runtime / workprompts.WORKPROMPTS_ROOT_FILE).unlink()
        plugin = self.plugin("developer")
        self.assertIsNone(plugin.hooks["pre_llm_call"]())
        tool = plugin.tools[role_plugin.WORKPROMPT]["handler"]
        self.assertEqual("unconfigured", json.loads(tool({"action": "read"}))["status"])

    def test_managed_refresh_enables_worker_plugin_without_replacing_worker_toolsets(self):
        safeguards = {}
        for role in workprompts.PROFILES:
            profile = self.runtime / "profiles" / role
            profile.mkdir(parents=True)
            settings = profile / "config.yaml"
            settings.write_text("model:\n  default: operator-selected\nplatform_toolsets:\n  cli: [terminal, file]\n")
            safeguards[settings] = settings.read_bytes()
        args = SimpleNamespace(refresh=True, provider=None, codex_model=None, developer_model=None, reviewer_model=None,
                               reviewer_provider=None, coordinator_model=None, architect_model=None)
        with patch.object(kanban, "hermes_home", return_value=self.runtime), \
                patch.object(kanban.shutil, "which", return_value="/test/bin/tool"), \
                patch.object(kanban, "managed_skill_locked", return_value=True), \
                patch.object(kanban, "command") as command, patch("builtins.print"):
            kanban.cmd_install(args)
        commands = [call.args[0] for call in command.call_args_list]
        for role in ("developer", "reviewer"):
            with self.subTest(role=role):
                plugin = self.runtime / "profiles" / role / "plugins" / "hermes-kanban-role"
                self.assertIn("pre_llm_call", (plugin / "plugin.yaml").read_text())
                self.assertIn(["hermes", "-p", role, "plugins", "enable", "hermes-kanban-role"], commands)
                self.assertFalse(any(args[:4] == ["hermes", "-p", role, "config"] for args in commands))
        for config, original in safeguards.items():
            self.assertEqual(original, config.read_bytes())

    def test_existing_role_actions_keep_list_results(self):
        with patch.object(role_plugin.subprocess, "run", return_value=SimpleNamespace(stdout='[{"id":"t_a"}]')):
            plugin = self.plugin("coordinator")
            handler = plugin.tools[role_plugin.NAME]["handler"]
            self.assertEqual([{"id": "t_a"}], json.loads(handler({"action": "list"})))


if __name__ == "__main__":
    unittest.main()
