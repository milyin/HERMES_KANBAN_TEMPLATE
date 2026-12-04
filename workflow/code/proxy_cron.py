"""Run due project jobs from the system and project cron configuration."""
# Copyright (c) 2026

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from croniter import croniter
from dateutil.tz import tzlocal

from project import environment
from project_policy import read_yaml
from roles import (WORKFLOW_TOOLSETS, WorkflowError, command, fresh_role_chat, hermes_home, load, lock,
                   private_role_directory, save, scheduled_run, workspace, workprompt_repository)
from workprompts import PROFILES


CONFIG = "cron.yaml"
POLL_SECONDS = 300
JOB_FIELDS = {"schedule", "enabled", "elements"}
RUN_FLAGS = ("project_context", "save_report", "check_quota")
ELEMENT_FIELDS = {"profile", "mode", "enabled", "prompts", "append_prompts", *RUN_FLAGS}


def mapping(value, where, fields=None):
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{where} must be a mapping with string keys")
    if fields is not None and value.keys() - fields:
        raise ValueError(f"Unexpected fields in {where}: {', '.join(sorted(value.keys() - fields))}")
    return value


def prompt_paths(root, value, where):
    if not isinstance(value, list) or any(not isinstance(name, str) or not name.strip() for name in value):
        raise ValueError(f"{where} must be a list of relative prompt filenames")
    paths = []
    for name in value:
        path = Path(name)
        candidate = root / path
        if (path.is_absolute() or {"..", ".git"}.intersection(path.parts)
                or not candidate.resolve().is_relative_to(root) or candidate.is_symlink() or not candidate.is_file()):
            raise ValueError(f"{where} must refer to a regular prompt file inside {root}: {name}")
        paths.append(candidate)
    return paths


def boolean(value, where):
    if type(value) is not bool:
        raise ValueError(f"{where} must be true or false")
    return value


def mode_toolsets(tools, where):
    if not isinstance(tools, list):
        raise ValueError(f"{where} must be a list of tools")
    toolsets = []
    for tool in tools:
        if isinstance(tool, str) and tool in WORKFLOW_TOOLSETS:
            toolsets.append(WORKFLOW_TOOLSETS[tool])
        elif isinstance(tool, str) and re.fullmatch(r"toolset:[a-zA-Z0-9_][a-zA-Z0-9_.-]*", tool):
            toolsets.append(tool.removeprefix("toolset:"))
        else:
            raise ValueError(f"{where} has an unknown tool {tool!r}. Use a workflow tool or toolset:NAME")
    return ",".join(dict.fromkeys(toolsets))


def effective_jobs(system, project):
    modes = {}
    jobs = {}
    for root in (system, project):
        data = read_yaml(root / CONFIG)
        if data is None:
            if root == system:
                raise ValueError(f"Missing system schedule: {root / CONFIG}")
            continue
        mapping(data, str(root / CONFIG), {"jobs", "modes"})
        if "modes" in data:
            mode_overrides = mapping(data["modes"], f"{root / CONFIG}.modes")
            if not mode_overrides:
                modes.clear()
            for name, tools in mode_overrides.items():
                if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
                    raise ValueError(f"Invalid cron mode name: {name}")
                if tools is None or tools == {}:
                    modes.pop(name, None)
                else:
                    modes[name] = mode_toolsets(tools, f"{root / CONFIG}.modes.{name}")
        if "jobs" not in data:
            continue
        job_overrides = mapping(data["jobs"], f"{root / CONFIG}.jobs")
        if not job_overrides:
            jobs.clear()
        for job_name, raw_job in job_overrides.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", job_name):
                raise ValueError(f"Invalid cron job name: {job_name}")
            if raw_job is None or raw_job == {}:
                jobs.pop(job_name, None)
                continue
            job = jobs.setdefault(job_name, {"enabled": True, "elements": {}})
            location = f"{root / CONFIG}: {job_name}"
            overrides = mapping(raw_job, location, JOB_FIELDS)
            job.update({key: overrides[key] for key in ("schedule", "enabled") if key in overrides})
            if "elements" not in overrides:
                continue
            elements = mapping(overrides["elements"], f"{location}.elements")
            if not elements:
                job["elements"].clear()
            for name, raw_element in elements.items():
                where = f"{location}.{name}"
                if raw_element is None or raw_element == {}:
                    job["elements"].pop(name, None)
                    continue
                change = mapping(raw_element, where, ELEMENT_FIELDS)
                element = job["elements"].setdefault(name, {
                    "mode": None, "enabled": True, "prompts": [], **dict.fromkeys(RUN_FLAGS, False),
                })
                element.update({key: value for key, value in change.items() if key not in {"prompts", "append_prompts"}})
                if "prompts" in change:
                    element["prompts"] = prompt_paths(root, change["prompts"], f"{where}.prompts")
                if "append_prompts" in change:
                    element["prompts"].extend(prompt_paths(root, change["append_prompts"], f"{where}.append_prompts"))

    for name, job in jobs.items():
        expression = job.get("schedule")
        if not isinstance(expression, str) or len(expression.split()) != 5 or not croniter.is_valid(expression):
            raise ValueError(f"{name}.schedule must be a five-field cron expression")
        boolean(job["enabled"], f"{name}.enabled")
        for key, element in job["elements"].items():
            where = f"{name}.{key}"
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", key):
                raise ValueError(f"Invalid cron element name: {where}")
            profile, mode = element.get("profile"), element["mode"]
            if profile not in PROFILES:
                raise ValueError(f"{where}.profile must name a workflow profile")
            if mode is not None and not isinstance(mode, str):
                raise ValueError(f"{where}.mode must be a name or null")
            for flag in RUN_FLAGS:
                boolean(element[flag], f"{where}.{flag}")
            if element["save_report"] and profile != "architect":
                raise ValueError(f"{where}.save_report requires the architect profile")
            if boolean(element["enabled"], f"{where}.enabled") and job["enabled"]:
                if mode is not None and mode not in modes:
                    raise ValueError(f"{where}.mode refers to an undefined mode: {mode}")
                element["toolsets"] = modes.get(mode)
                element["prompt"] = "\n\n".join(path.read_text(encoding="utf-8").strip() for path in element["prompts"])
                if not element["prompt"].strip():
                    raise ValueError(f"{where} must have a nonempty prompt")
    return jobs


def run_element(element, home, root, env):
    profile, prompt, toolsets = (element[key] for key in ("profile", "prompt", "toolsets"))
    if any(element[flag] for flag in RUN_FLAGS):
        result = scheduled_run(profile, prompt, toolsets=toolsets, save_report=element["save_report"],
                               check_quota=element["check_quota"])
        if result["status"] == "publication_blocked":
            raise WorkflowError(f"Plan saved at {result['report']}. Publication blocked: {result['reason']}")
        if result["status"] == "published":
            return f"{result['report'].rstrip()}\n\nPublished report: {result['url']}"
        return result.get("summary") or result["report"]
    with private_role_directory(home, root) as folder:
        return fresh_role_chat(profile, Path(folder), prompt, env, toolsets=toolsets, timeout=300)


def run_due(jobs, state_path, now, zone, run):
    state = load(state_path, {})
    if not isinstance(state, dict) or any(type(slot) is not int for slot in state.values()):
        raise ValueError(f"Invalid cron state at {state_path}")
    failed = False
    boundary = datetime.fromtimestamp(int(now) + 1, zone)
    for name, job in jobs.items():
        if not job["enabled"] or not any(item["enabled"] for item in job["elements"].values()):
            continue
        slot = int(croniter(job["schedule"], boundary).get_prev(float))
        previous = state.get(name)
        if previous is not None and slot <= previous:
            continue
        state[name] = slot
        save(state_path, state)
        if previous is None and now - slot >= POLL_SECONDS:
            continue
        for key, element in job["elements"].items():
            if element["enabled"]:
                label = f"{name}/{key} ({element['profile']})"
                try:
                    print(f"{label}\n{run(element).strip()}", flush=True)
                except (WorkflowError, OSError, ValueError) as error:
                    print(f"{label} failed: {error}", flush=True)
                    failed = True
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="show effective schedules without running jobs")
    args = parser.parse_args()
    try:
        home, root = hermes_home(), workspace()
        project = workprompt_repository()
        if project is None:
            raise ValueError("Bind a project workflow checkout before running the proxy cron")
        jobs = effective_jobs(Path(__file__).resolve().parent, project)
        if args.check:
            for name, job in jobs.items():
                elements = ", ".join(f"{key}={item['profile']}" for key, item in job["elements"].items() if item["enabled"])
                if job["enabled"]:
                    print(f"{name}: {job['schedule']} | {elements or 'no enabled elements'}")
                else:
                    print(f"{name}: disabled")
            return 0
        env = {**environment(root, home=home), "HERMES_ENABLE_PROJECT_PLUGINS": "0"}
        for name in ("HERMES_PROFILE", "HERMES_PROFILE_NAME", "HERMES_KANBAN_APPROVED_SHA"):
            env.pop(name, None)
        runtime = home / "kanban-workflow"
        with lock(runtime / "proxy-cron.lock", blocking=False) as lease:
            if lease is None:
                return 0
            timezone = env.get("HERMES_TIMEZONE") or json.loads(
                command(["hermes", "-p", "default", "config", "get", "timezone", "--json"], env=env))
            zone = ZoneInfo(timezone) if timezone else tzlocal()
            return run_due(jobs, runtime / "proxy-cron-state.json", time.time(), zone,
                           lambda element: run_element(element, home, root, env))
    except (OSError, KeyError, ValueError, WorkflowError) as error:
        parser.exit(1, f"Kanban cron: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
