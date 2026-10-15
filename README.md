# ZENOH workspace

This repository preserves the shared development environment for the
eclipse-zenoh projects in this workspace. The component projects are
deliberately separate Git checkouts; this repository contains no submodules.

To clone or update the standard development set (`zenoh`, `zenoh-c`,
`zenoh-pico`, `zenoh-cpp`, and `zenoh-python`), run:

```sh
./download_repositories.sh
```

The script uses SSH remotes, leaves existing Git repositories intact, and
updates each checkout's `main` branch. Pass `--force` to replace clean
checkouts, or `--skip NAME` to exclude a repository.

## Workspace layout

```text
ZENOH_WORKSPACE/
├── zenoh/
├── zenoh-c/
├── zenoh-pico/
├── zenoh-cpp/
└── zenoh-python/
```

All component directories, build products, and machine-specific AI settings
are ignored so this repository remains a small, portable coordination layer.
