"""Start the workspace's loopback-only dashboard and print its SSH tunnel."""

import errno
import getpass
import http.client
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys


HOST = "127.0.0.1"
DEFAULT_PORT = 9120
LOCK_BUSY = 75


def dashboard_home(port):
    connection = http.client.HTTPConnection(HOST, port, timeout=0.5)
    try:
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        if response.status == 200:
            status = json.loads(response.read(65536))
            if isinstance(status, dict):
                return status.get("hermes_home")
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        connection.close()


def start_dashboard(workspace, home, port, log):
    try:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((HOST, port))
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        if dashboard_home(port) == str(home):
            return
        raise RuntimeError(f"{HOST}:{port} is in use. "
                           f"Set HERMES_DASHBOARD_PORT in {home / 'dashboard.env'}.") from error

    log.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as output:
        # Keep direnv's export pipe out of the child and give this home its own backend.
        launch = subprocess.Popen(
            ["flock", "-n", "-E", str(LOCK_BUSY), "-o", str(log.parent / "dashboard.lock"),
             "hermes", "dashboard", "--isolated", "--host", HOST, "--port", str(port), "--no-open"],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=workspace,
            env={**os.environ, "HERMES_DASHBOARD_FILES_ROOT": str(workspace)},
            close_fds=True,
            start_new_session=True,
        )
    try:
        code = launch.wait(timeout=0.2)
    except subprocess.TimeoutExpired:
        return
    if code == LOCK_BUSY:
        raise RuntimeError(f"A dashboard for this checkout is running or starting. See {log}.")
    raise RuntimeError(f"Hermes exited with status {code}. See {log}.")


def main():
    try:
        port = int(os.environ.get("HERMES_DASHBOARD_PORT") or DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        print("HERMES_DASHBOARD_PORT must be an integer from 1 to 65535.", file=sys.stderr)
        return 1

    workspace = Path(__file__).resolve().parents[1]
    home = Path(os.environ["HERMES_HOME"]).resolve()
    log = home / "cache" / "dashboard.log"

    if not all(shutil.which(command) for command in ("hermes", "flock")):
        print("Hermes dashboard not started: hermes and flock are required.", file=sys.stderr)
        return 1

    try:
        start_dashboard(workspace, home, port, log)
    except (OSError, RuntimeError) as error:
        print(f"Hermes dashboard not started: {error}", file=sys.stderr)
        return 1

    connection = os.environ.get("SSH_CONNECTION", "").split()
    server, ssh_port = connection[2:] if len(connection) == 4 else (socket.getfqdn(), "22")
    server = os.environ.get("HERMES_DASHBOARD_SSH_HOST") or server
    ssh_port = os.environ.get("HERMES_DASHBOARD_SSH_PORT") or ssh_port
    tunnel = shlex.join([
        "ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-p", ssh_port,
        "-L", f"{HOST}:{port}:{HOST}:{port}", f"{getpass.getuser()}@{server}",
    ])
    print(f"Hermes dashboard URL http://{HOST}:{port} (server log: {log})", file=sys.stderr)
    print(f"For remote access, run this on your client and keep SSH running:\n  {tunnel}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
