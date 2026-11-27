"""Start the workspace's loopback-only dashboard and print its SSH tunnel."""

import getpass
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys


def main():
    port = 9119
    workspace = Path(__file__).resolve().parents[1]
    cache = Path(os.environ["HERMES_HOME"]) / "cache"
    log = cache / "dashboard.log"

    if not all(shutil.which(command) for command in ("hermes", "flock")):
        print("Hermes dashboard not started: hermes and flock are required.", file=sys.stderr)
        return

    try:
        cache.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as output:
            # Close direnv's export pipe so the shell doesn't wait for the dashboard.
            subprocess.Popen(
                ["flock", "-n", "-o", str(cache / "dashboard.lock"),
                 "hermes", "dashboard", "--host", "127.0.0.1", "--port", str(port), "--no-open"],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                cwd=workspace,
                env={**os.environ, "HERMES_DASHBOARD_FILES_ROOT": str(workspace)},
                close_fds=True,
                start_new_session=True,
            )
    except OSError as error:
        print(f"Hermes dashboard not started: {error}", file=sys.stderr)
        return

    connection = os.environ.get("SSH_CONNECTION", "").split()
    server, ssh_port = connection[2:] if len(connection) == 4 else (socket.getfqdn(), "22")
    server = os.environ.get("HERMES_DASHBOARD_SSH_HOST") or server
    ssh_port = os.environ.get("HERMES_DASHBOARD_SSH_PORT") or ssh_port
    tunnel = shlex.join([
        "ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-p", ssh_port,
        "-L", f"127.0.0.1:{port}:127.0.0.1:{port}", f"{getpass.getuser()}@{server}",
    ])
    print(f"Hermes dashboard from home (keep SSH running):\n  {tunnel}", file=sys.stderr)
    print(f"  Open http://127.0.0.1:{port} (server log: {log})", file=sys.stderr)


if __name__ == "__main__":
    main()
