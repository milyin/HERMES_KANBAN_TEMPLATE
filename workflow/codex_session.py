"""Codex app-server lifecycle and JSON-RPC over a private Unix socket."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import unix_connect


class WorkflowError(Exception):
    pass


class Cancelled(WorkflowError):
    pass


class RpcError(WorkflowError):
    def __init__(self, method, error):
        self.message = error.get("message", "Codex error")
        super().__init__(f"{method}: {self.message}")


REPORT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["ready", "blocked"]},
        "summary": {"type": "string"},
        "verification": {"type": "string"},
        "pr_url": {"type": ["string", "null"]},
        "artifacts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "summary", "verification", "pr_url", "artifacts"],
}


class CodexClient:
    def __init__(self, connection):
        self.connection = connection
        self.request_id = 0
        self.thread_id = None
        self.active = set()
        self.completed = {}
        self.messages = {}

    def send(self, message):
        self.connection.send(json.dumps(message))

    def receive(self, timeout):
        message = json.loads(self.connection.recv(timeout=timeout))
        method = message.get("method")
        params = message.get("params") or {}
        if method and "id" in message:
            decisions = {
                "item/commandExecution/requestApproval": {"decision": "decline"},
                "item/fileChange/requestApproval": {"decision": "decline"},
                "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
            }
            reply = {"id": message["id"]}
            if method in decisions:
                reply["result"] = decisions[method]
            else:
                reply["error"] = {"code": -32601, "message": "Request unsupported in this worker"}
            self.send(reply)
        elif params.get("threadId") == self.thread_id:
            if method == "turn/started":
                self.active.add(params["turn"]["id"])
            elif method == "turn/completed":
                turn = params["turn"]
                self.active.discard(turn["id"])
                self.completed[turn["id"]] = turn
            elif method == "item/completed" and params["item"]["type"] == "agentMessage":
                item = params["item"]
                if item.get("phase") in (None, "final_answer"):
                    self.messages[params["turnId"]] = item["text"]
        return message

    def request(self, method, params, timeout=45):
        self.request_id += 1
        request_id = self.request_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WorkflowError(f"Codex did not respond to {method}")
            try:
                message = self.receive(remaining)
            except TimeoutError as exc:
                raise WorkflowError(f"Codex did not respond to {method}") from exc
            if not message.get("method") and message.get("id") == request_id:
                if "error" in message:
                    raise RpcError(method, message["error"])
                return message["result"]

    def open_thread(self, workspace, model, previous_id):
        params = {"cwd": str(workspace), "model": model, "approvalPolicy": "never"}
        if previous_id:
            params.update(threadId=previous_id, excludeTurns=True)
            try:
                response = self.request("thread/resume", params)
            except RpcError as exc:
                if "list_turns is not supported" not in exc.message:
                    raise
                response = self.request("thread/resume", {**params, "excludeTurns": False})
        else:
            response = self.request("thread/start", params)
        thread = response["thread"]
        self.thread_id = thread["id"]
        if thread.get("status", {}).get("type") == "active":
            raise WorkflowError("The saved Codex thread already has an active turn")
        return self.thread_id

    def start_turn(self, workspace, model, instruction):
        turn = self.request("turn/start", {
            "threadId": self.thread_id,
            "model": model,
            "cwd": str(workspace),
            "input": [{"type": "text", "text": instruction}],
            "approvalPolicy": "never",
            "outputSchema": REPORT_SCHEMA,
        })["turn"]
        if turn["id"] not in self.completed:
            self.active.add(turn["id"])
        return turn["id"]

    def idle(self):
        if self.active:
            return False
        thread = self.request("thread/read", {"threadId": self.thread_id})["thread"]
        return not self.active and thread.get("status", {}).get("type") == "idle"

    def conversation(self, initial_turn):
        try:
            recent = self.request("thread/turns/list", {
                "threadId": self.thread_id, "limit": 12, "itemsView": "full",
            })["data"]
            turns = list(reversed(recent))
        except RpcError as exc:
            if "not supported" not in exc.message:
                raise
            response = self.request("thread/read", {"threadId": self.thread_id, "includeTurns": True})
            turns = response["thread"]["turns"][-12:]
        first = next((index for index, turn in enumerate(turns) if turn["id"] == initial_turn), 0)
        exchange = []
        for turn in turns[first:]:
            skip_worker_input = turn["id"] == initial_turn
            for item in turn.get("items", []):
                if item["type"] == "userMessage":
                    if skip_worker_input:
                        skip_worker_input = False
                        continue
                    parts = [part["text"] for part in item["content"] if part["type"] == "text"]
                    if parts:
                        exchange.append("User: " + "\n".join(parts))
                elif item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
                    exchange.append("Codex: " + item["text"])
        return "\n".join(exchange)[-9000:]


def stop_server(server, client, cancel):
    if server.poll() is not None:
        return
    if cancel and client:
        for turn in tuple(client.active):
            try:
                client.request("turn/interrupt", {"threadId": client.thread_id, "turnId": turn}, timeout=4)
            except (WorkflowError, WebSocketException, OSError):
                break
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        # A second signal makes the socket server stop waiting for active turns.
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


@contextmanager
def app_server(workspace, environment, log_path):
    # Codex masks this reserved host directory from its own sandboxed commands.
    socket_root = Path("/tmp").resolve() / f"codex-daemon-{os.geteuid()}"
    socket_root.mkdir(mode=0o700, exist_ok=True)
    info = socket_root.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
        raise WorkflowError("Run the workflow on the Hermes host. Codex's private socket directory is unavailable here")
    with tempfile.TemporaryDirectory(prefix="hermes-kanban-", dir=socket_root) as directory:
        endpoint = Path(directory) / "app.sock"
        with log_path.open("ab") as log:
            server = subprocess.Popen(
                ["codex", "app-server", "--listen", f"unix://{endpoint}"],
                cwd=workspace, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )
            client = None
            completed = False
            try:
                deadline = time.monotonic() + 25
                while True:
                    if server.poll() is not None:
                        raise WorkflowError(f"Codex app server exited during startup. See {log_path}")
                    try:
                        connection = unix_connect(str(endpoint), open_timeout=1, close_timeout=1, proxy=None)
                        break
                    except (OSError, TimeoutError, WebSocketException) as exc:
                        if time.monotonic() >= deadline:
                            raise WorkflowError(f"Codex socket did not become ready. See {log_path}") from exc
                        time.sleep(0.15)
                client = CodexClient(connection)
                client.request("initialize", {
                    "clientInfo": {"name": "hermes-kanban-workflow", "version": "1.0.0"},
                    "capabilities": {"experimentalApi": True},
                })
                client.send({"method": "initialized"})
                yield client, endpoint
                completed = True
            except ConnectionClosed as exc:
                raise WorkflowError(f"The Codex connection closed unexpectedly. See {log_path}") from exc
            finally:
                # A terminal kill may signal the whole process group. Finish reaping the server.
                handlers = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGTERM, signal.SIGINT)}
                try:
                    stop_server(server, client, cancel=not completed)
                finally:
                    if client:
                        client.connection.close()
                    for sig, handler in handlers.items():
                        signal.signal(sig, handler)


def read_report(message):
    try:
        report = json.loads(message)
        if not isinstance(report, dict) or set(report) != set(REPORT_SCHEMA["required"]):
            return None
        if report["status"] not in ("ready", "blocked"):
            return None
        if not isinstance(report["summary"], str) or not report["summary"].strip():
            return None
        if not isinstance(report["verification"], str):
            return None
        if report["pr_url"] is not None and not isinstance(report["pr_url"], str):
            return None
        if not isinstance(report["artifacts"], list) or not all(isinstance(path, str) for path in report["artifacts"]):
            return None
        return report
    except (TypeError, ValueError, KeyError):
        return None
