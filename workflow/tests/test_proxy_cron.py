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
        (self.project / "cron.yaml").write_text('''jobs:
  strategic: null
  tactical:
    elements:
      cards:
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
        mode: memory
        prompts: [extra.md]
''')
        jobs = proxy_cron.effective_jobs(self.system, self.project)
        self.assertEqual({"tactical", "operational", "housekeeping"}, set(jobs))
        cards = jobs["tactical"]["elements"]["cards"]
        self.assertEqual("architect", cards["profile"])
        self.assertIn("Translate actionable priorities", cards["prompt"])
        self.assertTrue(cards["prompt"].endswith("Project-specific instruction."))
        flow = jobs["operational"]["elements"]["keep-flowing"]
        self.assertEqual("Project-specific instruction.", flow["prompt"])
        self.assertEqual("*/20 * * * *", jobs["operational"]["schedule"])
        self.assertEqual("memory", jobs["housekeeping"]["elements"]["review"]["mode"])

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

    def test_job_name_does_not_choose_role_behavior(self):
        element = {"profile": "architect", "mode": "cards", "prompt": "Implement the plan."}
        with patch.object(proxy_cron, "scheduled_run", return_value={"status": "reconciled", "summary": "done"}) as run:
            self.assertEqual("done", proxy_cron.run_element(element, None, None, {}))
        run.assert_called_once_with("architect", "Implement the plan.", purpose="cards")
