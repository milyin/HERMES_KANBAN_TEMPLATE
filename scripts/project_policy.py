"""Review and approve permissions from a committed project workflow checkout."""
# Copyright (c) 2026

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


RECEIPT = Path("kanban-workflow/approved-project-policy.json")
FILES = {"github_app": "github-app.json", "sandbox": "codex-sandbox.json"}
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _host_only():
    if any(os.environ.get(key) for key in ("HERMES_KANBAN_TASK", "HERMES_DELEGATED_CHILD_CONTEXT")):
        raise ValueError("Approve project policy from the project host outside the worker")


def _runtime_directory(home):
    home = Path(home).expanduser().resolve()
    directory = home / RECEIPT.parent
    if not directory.is_dir() or directory.resolve() != directory:
        raise ValueError("Use the installed Hermes runtime's kanban-workflow directory")
    return home


def _private_receipt(path):
    info = path.lstat()
    if (path.parent.resolve() != path.parent or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("The approved policy receipt must be an owner-only file in the Hermes runtime")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("The approved project policy receipt is invalid") from None


def _validate_sections(settings):
    if settings["github_app"] is not None:
        from github_app import validate_project_config

        settings["github_app"] = validate_project_config(settings["github_app"])
    if settings["sandbox"] is not None:
        from worker_sandbox import validate_policy

        settings["sandbox"] = validate_policy(settings["sandbox"])
    return settings


def _read_receipt(home):
    home = Path(home).expanduser().resolve()
    path = home / RECEIPT
    if not path.exists() and not path.is_symlink():
        return None
    value = _private_receipt(path)
    if (not isinstance(value, dict) or set(value) != {"version", "repository", "revision", *FILES}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["repository"], str)
            or not isinstance(value["revision"], str) or not REVISION.fullmatch(value["revision"])):
        raise ValueError("The approved project policy receipt is invalid")
    return _validate_sections(value)


def approved_policy(home):
    from workprompts import recorded_repository

    value = _read_receipt(home)
    if value is not None and value["repository"] != str(recorded_repository(home)):
        raise ValueError("The project workflow checkout changed. Review and apply its project policy")
    return value


def approved_sandbox(home):
    value = approved_policy(home)
    if value is None or value["sandbox"] is None:
        return None
    return {"revision": value["revision"], "policy": value["sandbox"]}


def _git(repository, *args):
    from github_app import git_env

    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", *args],
            env=git_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Could not read the committed project workflow policy") from None
    if result.returncode:
        raise ValueError("Could not read the committed project workflow policy")
    return result.stdout


def _read_file(repository, revision, filename):
    result = _git(repository, "ls-tree", "-z", revision, "--", filename)
    if not result:
        return None
    metadata, _, path = result.partition(b"\t")
    mode, kind, oid = metadata.split()
    if path != filename.encode() + b"\0" or mode not in (b"100644", b"100755") or kind != b"blob":
        raise ValueError(f"Commit {filename} as a regular JSON file in the project workflow repository")
    try:
        value = json.loads(_git(repository, "cat-file", "blob", oid.decode("ascii")))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError(f"Commit a valid JSON object in {filename}") from None
    if not isinstance(value, dict):
        raise ValueError(f"Commit a valid JSON object in {filename}")
    return value


def preview(home, *, revision=None):
    from workprompts import prompt_commit, registered_repository

    _host_only()
    home = _runtime_directory(home)
    repository = registered_repository(home)
    if repository is None:
        raise ValueError("Register a project workflow checkout before reviewing policy")
    current = prompt_commit(repository)
    if revision is not None and (not isinstance(revision, str) or not REVISION.fullmatch(revision) or revision != current):
        raise ValueError("Use the exact reviewed project workflow HEAD revision")
    settings = {key: _read_file(repository, current, filename) for key, filename in FILES.items()}
    return _validate_sections({"version": 1, "repository": str(repository), "revision": current, **settings})


def apply(home, revision):
    _host_only()
    home = _runtime_directory(home)
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Review the pending policy first, then supply its full Git commit ID")
    path = home / RECEIPT
    lock_path = path.with_suffix(".lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() or path.is_symlink():
            _private_receipt(path)
        settings = preview(home, revision=revision)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            staged = Path(out.name)
            try:
                json.dump(settings, out, indent=2)
                out.write("\n")
                out.close()
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    return settings


def offer(home, *, interactive):
    proposed = preview(home)
    current = _read_receipt(home)
    if proposed["github_app"] is None:
        print("Project App publication is optional. See doc/GITHUB_APP.md for the project workflow settings.")
    if current is None and all(proposed[key] is None for key in FILES):
        return
    if (current is not None and current["repository"] == proposed["repository"]
            and all(current[key] == proposed[key] for key in FILES)):
        print(f"Project policy is approved at {current['revision']}.")
        return
    if interactive:
        print(json.dumps({key: value for key, value in proposed.items() if key != "repository"}, indent=2))
        try:
            approved = input("Apply these project permissions (yes/no) [no]: ").strip().casefold() == "yes"
        except EOFError:
            approved = False
        if approved:
            apply(home, proposed["revision"])
            print(f"Approved project policy at {proposed['revision']}.")
            return
    print("Project policy changes await approval. Run project_policy.py preview and apply --revision FULL_SHA in the project runtime.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=os.environ.get("HERMES_KANBAN_HOME") or os.environ.get("HERMES_HOME"))
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("preview", help="show policy committed at the project workflow HEAD")
    commands.add_parser("apply", help="approve the reviewed project workflow revision").add_argument("--revision", required=True)
    commands.add_parser("review", help="review and optionally approve the current committed policy")
    commands.add_parser("offer", help=argparse.SUPPRESS).add_argument("--non-interactive", action="store_true")
    args = parser.parse_args(argv)
    if args.home is None:
        parser.error("Open the project shell or provide the Hermes runtime with --home")
    try:
        _host_only()
        if args.operation == "offer":
            try:
                offer(args.home, interactive=not args.non_interactive)
            except (OSError, ValueError) as error:
                print(f"Project policy needs operator review. {error}", file=sys.stderr)
        elif args.operation == "review":
            offer(args.home, interactive=True)
        elif args.operation == "preview":
            print(json.dumps(preview(args.home), indent=2))
        else:
            result = apply(args.home, args.revision)
            print(f"Approved project policy at {result['revision']}.")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
