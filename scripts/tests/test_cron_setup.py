# Copyright (c) 2026

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cron_setup
import project


CREATED = {job: "created" for job, _, _ in cron_setup.DEFAULT_JOBS}
REUSED = dict.fromkeys(CREATED, "reused")
SCHEDULES = ["*/15 * * * *", "0 9 * * *", "0 3 * * *"]


class CronSetupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "work checkout"
        self.workspace.mkdir()
        with project.installation_lock(self.workspace, external=True) as self.home:
            project.bind_workspace(self.workspace, self.home)
        self.jobs = self.home / "cron" / "jobs.json"
        self.scripts = self.home / "scripts"
        self.scripts.mkdir()
        self.jobs.parent.mkdir()
        for role, _, _ in cron_setup.DEFAULT_JOBS:
            (self.scripts / f"hermes-kanban-{role}.sh").write_text("#!/usr/bin/env bash\nexit 0\n")

    def record(self, rows):
        self.jobs.write_text(json.dumps({"jobs": rows}) + "\n")

    def create_job(self, workspace, *args, profile):
        self.assertEqual(self.workspace, workspace)
        self.assertEqual("default", profile)
        self.assertEqual(("cron", "create"), args[:2])
        self.assertIn("--no-agent", args)
        self.assertNotIn("--timezone", args)
        self.assertEqual("local", args[args.index("--deliver") + 1])
        self.assertEqual(self.root, args[args.index("--workdir") + 1])
        current = cron_setup._scheduled_jobs(self.home)
        current.append({
            "name": args[args.index("--name") + 1], "schedule": args[2], "no_agent": True,
            "script": args[args.index("--script") + 1],
        })
        self.record(current)

    def test_creates_defaults_once_and_uses_native_timezone(self):
        with patch.object(cron_setup, "hermes", side_effect=self.create_job) as hermes:
            self.assertEqual(CREATED, cron_setup.ensure_default_jobs(self.workspace))
            self.assertEqual(REUSED, cron_setup.ensure_default_jobs(self.workspace))
            self.assertEqual(3, hermes.call_count)
        jobs = cron_setup._scheduled_jobs(self.home)
        self.assertEqual(SCHEDULES, [job["schedule"] for job in jobs])
        self.assertEqual("Kanban Memory Refresh", jobs[2]["name"])

    def test_custom_paused_renamed_jobs_are_preserved_by_script_identity(self):
        self.record([
            {"name": "Custom paused job", "script": "./hermes-kanban-coordinator.sh",
             "schedule": "0 7 * * 1", "enabled": False, "state": "paused"},
            {"name": "Old Architect name", "script": str(self.scripts / "hermes-kanban-architect.sh"),
             "schedule": "0 16 * * *", "timezone": "Europe/Paris"},
            {"name": "Weekly housekeeping", "script": "hermes-kanban-memory-refresh.sh",
             "schedule": "0 5 * * 1", "enabled": False, "state": "paused"},
        ])
        before = self.jobs.read_bytes()
        with patch.object(cron_setup, "hermes") as hermes:
            self.assertEqual(REUSED, cron_setup.ensure_default_jobs(self.workspace))
            hermes.assert_not_called()
        self.assertEqual(before, self.jobs.read_bytes())

    def test_upgrade_adds_memory_review_without_touching_existing_schedules(self):
        architect = {"name": "Operator morning report", "script": "hermes-kanban-architect.sh", "schedule": "0 11 * * *"}
        coordinator = {"name": "Quota check", "script": "hermes-kanban-coordinator.sh", "schedule": "*/10 * * * *"}
        other = {"name": "Same basename outside Hermes", "script": str(self.root / "hermes-kanban-memory-refresh.sh")}
        self.record([architect, coordinator, other])
        with patch.object(cron_setup, "hermes", side_effect=self.create_job) as hermes:
            self.assertEqual({**REUSED, "memory-refresh": "created"}, cron_setup.ensure_default_jobs(self.workspace))
            self.assertEqual(REUSED, cron_setup.ensure_default_jobs(self.workspace))
            hermes.assert_called_once()
        self.assertEqual([architect, coordinator, other], cron_setup._scheduled_jobs(self.home)[:3])

    def test_one_shot_and_exhausted_jobs_remain_when_default_is_missing(self):
        coordinator = "hermes-kanban-coordinator.sh"
        architect = "hermes-kanban-architect.sh"
        existing = [
            {"script": coordinator, "schedule": {"kind": "once"}, "state": "scheduled"},
            {"script": coordinator, "schedule": {"kind": "cron"}, "state": "completed"},
            {"script": architect, "schedule": {"kind": "interval"}, "repeat": {"times": 5, "completed": 5}},
            {"script": architect, "schedule": {"kind": "cron"}, "repeat": {"times": 1, "completed": 0}},
        ]
        self.record(existing)
        with patch.object(cron_setup, "hermes", side_effect=self.create_job) as hermes:
            self.assertEqual(CREATED, cron_setup.ensure_default_jobs(self.workspace))
            self.assertEqual(REUSED, cron_setup.ensure_default_jobs(self.workspace))
            self.assertEqual(3, hermes.call_count)
        self.assertEqual(existing, cron_setup._scheduled_jobs(self.home)[:len(existing)])

    def test_native_success_without_recurring_readback_is_an_error(self):
        def write_once(*args, **kwargs):
            self.record([{"script": "hermes-kanban-coordinator.sh", "schedule": {"kind": "once"}}])

        with patch.object(cron_setup, "hermes", side_effect=write_once) as hermes:
            with self.assertRaisesRegex(ValueError, "did not register the cron job"):
                cron_setup.ensure_default_jobs(self.workspace)
            hermes.assert_called_once()

    def test_corrupt_storage_blocks_schedule_creation(self):
        self.jobs.write_text('{"jobs":null}')
        with patch.object(cron_setup, "hermes") as hermes:
            with self.assertRaisesRegex(ValueError, "Unexpected Hermes cron schedule records"):
                cron_setup.ensure_default_jobs(self.workspace)
            hermes.assert_not_called()

    def test_native_failure_is_retried_without_duplicate_first_job(self):
        def create_first(workspace, *args, **kwargs):
            if args[args.index("--script") + 1] == "hermes-kanban-architect.sh":
                raise RuntimeError("native failure")
            self.create_job(workspace, *args, **kwargs)

        with patch.object(cron_setup, "hermes", side_effect=create_first):
            with self.assertRaisesRegex(RuntimeError, "native failure"):
                cron_setup.ensure_default_jobs(self.workspace)
        with patch.object(cron_setup, "hermes", side_effect=self.create_job):
            self.assertEqual({**CREATED, "coordinator": "reused"}, cron_setup.ensure_default_jobs(self.workspace))

    @unittest.skipUnless(os.environ.get("TEST_HERMES_PROJECT_CLI") == "1", "requires native Hermes CLI")
    def test_native_schedules_and_operator_edits_are_preserved(self):
        (self.home / "config.yaml").write_text("security:\n  allow_lazy_installs: false\ntimezone: Europe/Paris\n")
        self.assertEqual(CREATED, cron_setup.ensure_default_jobs(self.workspace))
        jobs = cron_setup._scheduled_jobs(self.home)
        self.assertTrue(all(job["no_agent"] for job in jobs))
        self.assertEqual(SCHEDULES, [job["schedule"]["expr"] for job in jobs])
        self.assertTrue(all(not job.get("timezone") for job in jobs))
        self.assertIn("T09:00:00", jobs[1]["next_run_at"])
        self.assertIn("T03:00:00", jobs[2]["next_run_at"])
        project.hermes(self.workspace, "cron", "edit", jobs[0]["id"], "--name", "My coordinator", "--schedule", "0 7 * * 1")
        project.hermes(self.workspace, "cron", "pause", jobs[0]["id"])
        before = self.jobs.read_bytes()
        self.assertEqual(REUSED, cron_setup.ensure_default_jobs(self.workspace))
        self.assertEqual(before, self.jobs.read_bytes())
