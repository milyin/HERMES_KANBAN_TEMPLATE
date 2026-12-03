"""Install missing default Hermes Kanban schedules through native Hermes cron."""
# Copyright (c) 2026

import json
import re
from pathlib import Path

from project import deployment_home, hermes


DEFAULT_JOBS = (
    ("coordinator", "*/15 * * * *", "Kanban Coordinator"),
    ("architect", "0 9 * * *", "Kanban Architect"),
    ("memory-refresh", "0 3 * * *", "Kanban Memory Refresh"),
)


def _scheduled_jobs(home):
    path = home / "cron" / "jobs.json"
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError(f"The Hermes cron schedule registry must stay inside {home}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not read the existing Hermes cron schedules at {path}") from error
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    # Hermes also accepts the older bare list and ID-keyed job records.
    if isinstance(jobs, dict):
        jobs = list(jobs.values())
    if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
        raise ValueError(f"Unexpected Hermes cron schedule records at {path}")
    return jobs


def _matches_runner(job, runner):
    script = job.get("script")
    if not isinstance(script, str) or not script.strip():
        return False
    try:
        path = Path(script.strip()).expanduser()
        if not path.is_absolute():
            path = runner.parent / path
        return path.resolve() == runner
    except (OSError, RuntimeError, ValueError):
        return False


def _is_recurring(job):
    if job.get("state") in {"completed", "exhausted"}:
        return False
    schedule = job.get("schedule")
    if (isinstance(schedule, dict) and schedule.get("kind") == "once"
            or isinstance(schedule, str) and re.match(r"^\d{4}-\d{2}-\d{2}", schedule.strip())):
        return False
    repeat = job.get("repeat")
    if isinstance(repeat, dict):
        limit, completed = repeat.get("times"), repeat.get("completed", 0)
        if type(limit) is int and limit > 0 and (limit == 1 or type(completed) is int and completed >= limit):
            return False
    return True


def _has_recurring_job(home, runner):
    return any(_matches_runner(job, runner) and _is_recurring(job) for job in _scheduled_jobs(home))


def ensure_default_jobs(workspace):
    """Create missing workflow schedules while the caller holds its deployment lock."""
    workspace = Path(workspace).resolve()
    home = deployment_home(workspace)
    scripts = home / "scripts"
    runners = {role: scripts / f"hermes-kanban-{role}.sh" for role, _, _ in DEFAULT_JOBS}
    for path in runners.values():
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"The Hermes role runner is missing or outside its scripts directory: {path}")

    results = {}
    for role, schedule, name in DEFAULT_JOBS:
        runner = runners[role]
        if _has_recurring_job(home, runner):
            results[role] = "reused"
            continue

        # The default scheduler owns the deployment's scripts directory. The scripts
        # invoke the relevant profiles against the bound project without an outer agent turn.
        # With no --timezone, Hermes uses its configured timezone or the host timezone.
        hermes(workspace, "cron", "create", schedule, "--script", runner.name, "--no-agent",
               "--name", name, "--deliver", "local", "--workdir", home.parent, profile="default")
        if not _has_recurring_job(home, runner):
            raise ValueError(f"Hermes did not register the cron job for {runner.name}")
        results[role] = "created"
    return results
