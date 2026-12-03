"""Save public GitHub App settings and import a private key on the project host."""
# Copyright (c) 2026

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from github_app import (PROJECT_KEY, _project_key, command_env, host_only, project_key_location,
                        read_project_config, validate_project_config)
from workprompts import commit_github_app, prompt_commit, registered_repository


PEM = re.compile(rb"\s*-----BEGIN ((?:RSA )?PRIVATE KEY)-----\r?\n"
                 rb"(?:[A-Za-z0-9+/=]+\r?\n)+-----END \1-----\s*")


def _key_bytes(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Choose a regular GitHub App private key file")
            return source.read()
    except OSError:
        raise ValueError("Could not read the GitHub App private key file") from None


def _read_private_key(path):
    data = _key_bytes(path)
    if not PEM.fullmatch(data):
        raise ValueError("Choose an unencrypted RSA private key in PEM format")
    try:
        result = subprocess.run(["openssl", "rsa", "-check", "-noout", "-passin", "pass:"], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=command_env(), timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Could not validate the GitHub App private key with OpenSSL") from None
    if result.returncode or b"RSA key ok" not in result.stdout:
        raise ValueError("Choose a valid RSA private key in PEM format")
    return data


def validate_private_key(path):
    host_only()
    path = Path(path).expanduser().absolute()
    _read_private_key(path)
    return path


def _keep_key():
    pass


@contextmanager
def _prepare_key(home, data, *, require_new_key=False):
    target = home / PROJECT_KEY
    if target.exists() or target.is_symlink():
        target = _project_key(home)
        unchanged = data is not None and _key_bytes(target) == data
        if require_new_key and (data is None or unchanged):
            raise ValueError("A different or unknown GitHub App ID requires its own PEM. Kept the existing settings and key.")
        if unchanged:
            yield _keep_key
            return
    if data is None:
        yield _keep_key
        return
    target = project_key_location(home, create_directory=True)
    with tempfile.NamedTemporaryFile(prefix=".github-app-", dir=target.parent, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            os.fchmod(temporary.fileno(), 0o600)
            temporary.write(data)
            temporary.close()

            def install_key():
                try:
                    staged.replace(target)
                except OSError:
                    raise ValueError("Could not install the private key in the host credentials directory. "
                                     "The public settings are saved. Retry the private key import.") from None

            yield install_key
        finally:
            staged.unlink(missing_ok=True)


def configure_github_app(home, config, *, key_path=None, key_only=False):
    host_only()
    home = Path(home).expanduser().resolve()
    settings = validate_project_config(config)
    repository = registered_repository(home)
    if repository is None:
        raise ValueError("Bind a project workflow repository before configuring its GitHub App")
    data = None if key_path is None else _read_private_key(Path(key_path).expanduser())
    if key_only:
        if data is None:
            raise ValueError("Choose a GitHub App private key file to import")
        if read_project_config(home) != settings:
            raise ValueError("The GitHub App settings changed. Review them before importing the private key")
        revision = prompt_commit(repository)
        with _prepare_key(home, data) as install_key:
            install_key()
        return revision

    def key_installation(previous):
        require_new_key = previous is None or previous["app_id"] != settings["app_id"]
        return _prepare_key(home, data, require_new_key=require_new_key)

    return commit_github_app(repository, settings, key_installation=key_installation)
