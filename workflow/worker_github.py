"""Configure ordinary gh and Git commands for a Developer run."""
# Copyright (c) 2026

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile


@contextmanager
def developer_environment(environment, repositories):
    if not repositories:
        yield environment
        return

    from github_app import app_callback, developer_tokens, load_config

    with app_callback():
        tokens = developer_tokens(load_config(), repositories)
    with tempfile.TemporaryDirectory(prefix="hermes-developer-github-") as temporary:
        env = {**environment, "GH_CONFIG_DIR": temporary, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1",
               "GH_NO_UPDATE_NOTIFIER": "1", "GIT_ASKPASS": "/usr/bin/false"}
        for key in ("GH_DEBUG", "GH_REPO", "GIT_CURL_VERBOSE"):
            env.pop(key, None)
        for key in list(env):
            if key.startswith(("GIT_TRACE", "GCM_TRACE")):
                del env[key]

        index = int(env.get("GIT_CONFIG_COUNT", "0"))
        for repository, token in tokens.items():
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            url = f"https://github.com/{repository}"
            # Match both forms exactly at a path boundary, avoiding host-wide Git credentials.
            for remote in (url, f"{url}.git"):
                for setting, value in (("credential.helper", ""), ("http.extraHeader", ""),
                                       ("http.extraHeader", f"Authorization: Basic {basic}"),
                                       ("http.followRedirects", "false")):
                    section, key = setting.split(".")
                    env[f"GIT_CONFIG_KEY_{index}"] = f"{section}.{remote}.{key}"
                    env[f"GIT_CONFIG_VALUE_{index}"] = value
                    index += 1
            for source in (f"git@github.com:{repository}", f"ssh://git@github.com/{repository}"):
                env[f"GIT_CONFIG_KEY_{index}"] = f"url.{url}.insteadOf"
                env[f"GIT_CONFIG_VALUE_{index}"] = source
                index += 1
        env["GIT_CONFIG_COUNT"] = str(index)

        if len(set(tokens.values())) == 1:
            env["GH_TOKEN"] = next(iter(tokens.values()))
        else:
            # gh accepts one GitHub.com token per command, even when a card spans installations.
            gh = shutil.which("gh", path=env.get("PATH"))
            if not gh:
                raise ValueError("Install gh on the Hermes host")
            wrapper = Path(temporary) / "gh"
            wrapper.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))}.py \"$@\"\n")
            wrapper.chmod(0o700)
            shutil.copyfile(__file__, wrapper.with_suffix(".py"))
            env.update(HERMES_GH_BINARY=gh, HERMES_GH_TOKENS=json.dumps(tokens),
                       PATH=temporary + os.pathsep + env.get("PATH", os.defpath))
        yield env


def repo_name(value):
    match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:|github\.com/)?"
                         r"([a-z0-9_.-]+/[a-z0-9_.-]+?)(?:\.git|/.*)?", value, re.IGNORECASE)
    return match[1].casefold() if match else None


def selected_repository(args):
    for index, arg in enumerate(args):
        if arg == "--":
            break
        if arg in {"-R", "--repo"} and index + 1 < len(args):
            return repo_name(args[index + 1])
        if arg.startswith(("-R=", "--repo=")):
            return repo_name(arg.partition("=")[2])
        if arg.startswith("-R") and len(arg) > 2:
            return repo_name(arg[2:])
    for arg in args:
        if arg.startswith(("https://github.com/", "repos/", "/repos/")):
            return repo_name(arg.removeprefix("/").removeprefix("repos/"))
    if repository := os.environ.get("GH_REPO"):
        return repo_name(repository)
    remote = subprocess.run(["git", "config", "--get", "remote.origin.url"], capture_output=True, text=True)
    return repo_name(remote.stdout.strip()) if remote.returncode == 0 else None


def main():
    binary = os.environ.pop("HERMES_GH_BINARY")
    tokens = json.loads(os.environ.pop("HERMES_GH_TOKENS"))
    repo = selected_repository(sys.argv[1:])
    os.environ["GH_TOKEN"] = tokens.get(repo, next(iter(tokens.values())))
    os.execv(binary, [binary, *sys.argv[1:]])


if __name__ == "__main__":
    main()
