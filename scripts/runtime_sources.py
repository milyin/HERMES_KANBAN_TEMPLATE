"""Capture edits to installed workflow sources without changing the template checkout."""
# Copyright (c) 2026

from contextlib import ExitStack
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile


WORKFLOW_FILES = (
    "codex_session.py", "repository.py", "kanban.py", "github_app.py", "roles.py", "role_evidence.py",
    "publication.py", "wiki_reports.py", "references.py", "components.py", "worker_sandbox.py",
)
PROJECT_FILES = ("project.py", "project_policy.py", "workprompts.py")
PROFILES = {
    "developer": "Runs Codex for Kanban development tasks.",
    "reviewer": "Independently reviews Kanban deliverables.",
    "coordinator": "Coordinates the existing project backlog and releases.",
    "architect": "Sets technical direction and reports to the operator.",
}
SCHEDULED = ("coordinator", "architect")
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _git(template, *args, data=None, index=None):
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "Hermes", "GIT_AUTHOR_EMAIL": "hermes@localhost",
           "GIT_COMMITTER_NAME": "Hermes", "GIT_COMMITTER_EMAIL": "hermes@localhost"}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(template), "-c", "core.fsmonitor=false",
                             "-c", f"core.hooksPath={os.devnull}", *args], env=env, capture_output=True, **stdin)
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed while capturing installed workflow edits in {template}")
    return result.stdout


def _runtime_file(root, name):
    """Read one allowlisted regular file without following links inside the runtime."""
    path = Path(name)
    try:
        with ExitStack() as stack:
            parent = root
            for directory in path.parts[:-1]:
                parent = os.open(directory, DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(descriptor, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f"Expected a regular managed runtime file at {name}")
                return file.read()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(f"Could not safely read the managed runtime file {name}") from error


def _sources(configured_workprompts):
    for folder, filenames in (("workflow", WORKFLOW_FILES), ("scripts", PROJECT_FILES)):
        for name in filenames:
            yield f"{folder}/{name}", (f"kanban-workflow/{name}",)
    for profile in PROFILES:
        yield f"workflow/{profile}.md", (f"kanban-workflow/profiles/{profile}/SOUL.md", f"profiles/{profile}/SOUL.md")
        yield f"workflow/skills/{profile}/SKILL.md", (f"profiles/{profile}/skills/hermes-kanban-{profile}/SKILL.md",)
    plugin_dirs = [f"profiles/{role}/plugins/hermes-kanban-role" for role in PROFILES
                   if role in SCHEDULED or configured_workprompts]
    yield "workflow/role-plugin.yaml", tuple(f"{directory}/plugin.yaml" for directory in plugin_dirs)
    yield "workflow/role_plugin.py", tuple(f"{directory}/__init__.py" for directory in plugin_dirs)


def _check_generated(root, home):
    for profile, description in PROFILES.items():
        name = f"kanban-workflow/profiles/{profile}/distribution.yaml"
        wanted = (f"name: {profile}\nversion: 1.0.0\ndescription: {description}\n"
                  "distribution_owned:\n  - SOUL.md\n")
        if _runtime_file(root, name) != wanted.encode():
            raise ValueError(f"Generated runtime file {name} has changed or is missing. "
                             "Save any local edits separately and restore the installed version before updating.")
    for profile in SCHEDULED:
        name = f"scripts/hermes-kanban-{profile}.sh"
        launcher = shlex.join([str(home / "workflow-venv/bin/python"), str(home / "kanban-workflow/roles.py"),
                               "run", profile])
        if _runtime_file(root, name) != f"#!/usr/bin/env bash\nset -euo pipefail\nexec {launcher}\n".encode():
            raise ValueError(f"Generated runtime file {name} has changed or is missing. "
                             "Save any local edits separately and restore the installed version before updating.")


def _source_entries(template, revision):
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Provide the full commit ID of the template installation")
    if _git(template, "rev-parse", "--verify", f"{revision}^{{commit}}").strip().decode("ascii") != revision:
        raise ValueError("The template installation revision must identify a commit")
    entries = {}
    for entry in _git(template, "ls-tree", "-r", "-z", revision).split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            entries[os.fsdecode(name)] = metadata.decode("ascii").split()
    return entries


def _source_bytes(template, name, entry):
    mode, kind, oid = entry
    if kind != "blob" or mode not in {"100644", "100755"}:
        raise ValueError(f"Expected a regular template source at {name}")
    original = _git(template, "cat-file", "blob", oid)
    if name not in {"scripts/project.py", "scripts/project_policy.py"}:
        original = original.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return original


def _capture_changes(template, home, baseline, *, also_installed=None):
    entries = _source_entries(template, baseline)
    other_entries = _source_entries(template, also_installed) if also_installed and also_installed != baseline else {}
    launcher = shlex.join([str(home / "workflow-venv/bin/python"), str(home / "kanban-workflow/kanban.py")]).encode()
    changes = {}
    try:
        root = os.open(home, DIRECTORY)
    except OSError as error:
        raise ValueError(f"Could not safely open the workflow runtime directory {home}") from error
    try:
        if "workflow/kanban.py" in entries:
            _check_generated(root, home)
        configured = _runtime_file(root, "kanban-workflow/workprompts-root") is not None
        for name, installed in _sources(configured):
            if name not in entries:
                continue
            expected = {_source_bytes(template, name, entries[name])}
            if name in other_entries and other_entries[name] != entries[name]:
                expected.add(_source_bytes(template, name, other_entries[name]))
            edited = {}
            for deployed in installed:
                content = _runtime_file(root, deployed)
                if content is None:
                    raise ValueError(f"Managed runtime file {deployed} is missing. Restore or reconcile it before updating.")
                if deployed.endswith("/SOUL.md"):
                    content = content.replace(launcher, b"@LAUNCHER@")
                if content not in expected:
                    edited.setdefault(content, []).append(deployed)
            if len(edited) > 1:
                copies = ", ".join(path for paths in edited.values() for path in paths)
                raise ValueError(f"Installed copies of {name} differ: {copies}. Reconcile them before updating.")
            if edited:
                changes[name] = (entries[name][0], next(iter(edited)))
    finally:
        os.close(root)
    return changes


def capture_runtime(template, home, baseline, *, also_installed=None):
    """Return the baseline or a child commit containing only mapped runtime edits."""
    template = Path(template)
    home = Path(home).absolute()
    changes = _capture_changes(template, home, baseline, also_installed=also_installed)
    if not changes:
        return baseline
    with tempfile.TemporaryDirectory(prefix="hermes-runtime-capture-") as temporary:
        index = Path(temporary) / "index"
        _git(template, "read-tree", baseline, index=index)
        for name, (mode, content) in changes.items():
            oid = _git(template, "hash-object", "-w", "--stdin", data=content).strip().decode("ascii")
            _git(template, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{name}", index=index)
        tree = _git(template, "write-tree", index=index).strip().decode("ascii")
    return _git(template, "commit-tree", "--no-gpg-sign", tree, "-p", baseline,
                "-m", "Capture installed Hermes Kanban workflow edits").strip().decode("ascii")
