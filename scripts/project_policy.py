"""Read settings from the bound project workflow checkout."""
# Copyright (c) 2026

import os
import stat

from workprompts import recorded_repository


def read_yaml(path):
    import yaml

    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(f"Could not open {path} as a regular YAML file") from error
    with os.fdopen(descriptor, encoding="utf-8") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError(f"{path} must be a regular YAML file")
        try:
            settings = yaml.safe_load(file)
        except (UnicodeError, yaml.YAMLError) as error:
            raise ValueError(f"{path} must contain valid YAML") from error
    if not isinstance(settings, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return settings


def read_project_setting(home, filename):
    repository = recorded_repository(home)
    if repository is None:
        return None
    if not repository.is_dir():
        raise ValueError(f"The project workflow checkout is unavailable at {repository}")
    return read_yaml(repository / filename)
