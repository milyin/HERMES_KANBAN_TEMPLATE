# Copyright (c) 2026

from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

WORKFLOW = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WORKFLOW / "code"), str(WORKFLOW), str(WORKFLOW.parent / "scripts")]

import proxy_cron


class ProxyCronTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.system = WORKFLOW / "code"
        self.state = root / "state.json"

    def test_partial_overrides_append_replace_remove_and_add_arbitrary_jobs(self):
        (self.project / "extra.md").write_text("Project-specific instruction.\n")
        (self.project / "cron.yaml").write_text('''modes:
  card-authoring: [hermes_kanban_role]
  review-notes: [hermes_project_memory, toolset:session_search]
  coordinate: [hermes_workprompt]
  plan: null
jobs:
  strategic: null
  tactical:
    elements:
      cards:
        mode: card-authoring
        append_prompts: [extra.md]
  operational:
    schedule: "*/20 * * * *"
    elements:
      keep-flowing:
        prompts: [extra.md]
  housekeeping:
    schedule: "0 4 * * *"
    elements:
      review:
        profile: reviewer
        mode: review-notes
        prompts: [extra.md]
''')
        jobs = proxy_cron.effective_jobs(self.system, self.project)
        self.assertEqual({"tactical", "operational", "housekeeping"}, set(jobs))
        cards = jobs["tactical"]["elements"]["cards"]
        self.assertEqual("architect", cards["profile"])
        self.assertEqual("hermes_kanban_role", cards["toolsets"])
        self.assertTrue(cards["project_context"])
        self.assertIn("Translate actionable priorities", cards["prompt"])
        self.assertTrue(cards["prompt"].endswith("Project-specific instruction."))
        flow = jobs["operational"]["elements"]["keep-flowing"]
        self.assertEqual("Project-specific instruction.", flow["prompt"])
        self.assertEqual("hermes_workprompt", flow["toolsets"])
        self.assertTrue(flow["check_quota"])
        self.assertEqual("*/20 * * * *", jobs["operational"]["schedule"])
        self.assertEqual("hermes_kanban_memory,session_search", jobs["housekeeping"]["elements"]["review"]["toolsets"])

    def test_tick_deduplicates_and_runs_later_elements_after_failure(self):
        jobs = proxy_cron.effective_jobs(self.system, self.project)
        first = datetime(2026, 12, 4, 3, 5, tzinfo=timezone.utc).timestamp()
        launches = []

        def run(element):
            launches.append((element["profile"], element["mode"]))
            if element["profile"] == "coordinator" and element["mode"] == "memory":
                raise proxy_cron.WorkflowError("model unavailable")
            return "done"

        with redirect_stdout(StringIO()) as output:
            self.assertEqual(1, proxy_cron.run_due(jobs, self.state, first, timezone.utc, run))
            self.assertEqual(0, proxy_cron.run_due(jobs, self.state, first + 1, timezone.utc, run))
            self.assertEqual(0, proxy_cron.run_due(jobs, self.state, first + 600, timezone.utc, run))
        self.assertEqual([("architect", "plan"), ("architect", "memory"), ("coordinator", "memory"),
                          ("developer", "memory"), ("reviewer", "memory"), ("coordinator", "coordinate")], launches)
        self.assertIn("model unavailable", output.getvalue())

    def test_explicit_empty_mappings_clear_inherited_entries(self):
        config = self.project / "cron.yaml"
        config.write_text('''jobs:
  strategic:
    elements: {}
  tactical: {}
  operational:
    elements:
      keep-flowing: {}
''')
        jobs = proxy_cron.effective_jobs(self.system, self.project)
        self.assertEqual({"strategic", "operational"}, set(jobs))
        self.assertTrue(all(not job["elements"] for job in jobs.values()))
        with patch.object(proxy_cron, "run_element") as run:
            self.assertEqual(0, proxy_cron.run_due(jobs, self.state, 1796353500, timezone.utc, run))
        run.assert_not_called()
        self.assertFalse(self.state.exists())
        config.write_text("jobs: {}\n")
        self.assertEqual({}, proxy_cron.effective_jobs(self.system, self.project))

    def test_new_mode_can_use_project_context_and_builtin_name_can_choose_tools_only(self):
        config = self.project / "cron.yaml"
        config.write_text('''modes:
  roadmap: [hermes_kanban_plan]
  plan: [hermes_project_memory]
jobs:
  strategic:
    elements:
      plan:
        mode: roadmap
      coordinator-memory:
        mode: plan
''')
        elements = proxy_cron.effective_jobs(self.system, self.project)["strategic"]["elements"]
        plan = elements["plan"]
        notes = elements["coordinator-memory"]
        with patch.object(proxy_cron, "scheduled_run",
                          return_value={"status": "reconciled", "summary": "Planned work"}) as run, \
                patch.object(proxy_cron, "private_role_directory", return_value=TemporaryDirectory()), \
                patch.object(proxy_cron, "fresh_role_chat", return_value="Reviewed notes") as chat:
            self.assertEqual("Planned work", proxy_cron.run_element(plan, None, None, {}))
            self.assertEqual("Reviewed notes", proxy_cron.run_element(notes, None, None, {}))
        run.assert_called_once_with("architect", plan["prompt"], toolsets="hermes_kanban_planning",
                                    check_quota=False)
        self.assertEqual("coordinator", chat.call_args.args[0])
        self.assertEqual("hermes_kanban_memory", chat.call_args.kwargs["toolsets"])

    def test_clear_modes_and_choose_empty_tools_or_profile_defaults(self):
        config = self.project / "cron.yaml"
        config.write_text("modes: {}\n")
        with self.assertRaisesRegex(ValueError, "undefined mode: plan"):
            proxy_cron.effective_jobs(self.system, self.project)
        config.write_text('''modes: {}
jobs:
  strategic: {}
  tactical:
    enabled: false
  operational:
    elements:
      keep-flowing:
        mode: null
''')
        flow = proxy_cron.effective_jobs(self.system, self.project)["operational"]["elements"]["keep-flowing"]
        self.assertIsNone(flow["toolsets"])
        config.write_text("modes: {coordinate: []}\n")
        flow = proxy_cron.effective_jobs(self.system, self.project)["operational"]["elements"]["keep-flowing"]
        self.assertEqual("", flow["toolsets"])
        config.write_text("modes: {coordinate: [hermes_kanban_role, 'toolset:file,terminal']}\n")
        with self.assertRaisesRegex(ValueError, "unknown tool"):
            proxy_cron.effective_jobs(self.system, self.project)
