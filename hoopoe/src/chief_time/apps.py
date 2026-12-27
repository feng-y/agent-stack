"""Bots and Workflow run in one Node process beside this Core (`superagent-host/apps.ts`). No application logic lives here.

The Core keeps the process alive, authenticates the person, says who acted and which Runtimes this machine has, and
passes the rest through. The process ends with the Core and goes on from its own stores at the next start.
"""
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

PATH = re.compile(r"(?:bots|workflow)(?:/[A-Za-z0-9._-]+)*")
OWN = re.compile(r"bot-tasks(?:/(?:made|report|bots?))?")  # only this Core asks these; no page or peer path matches
MAX = 256 * 1024
TURN = 340  # two Bot turns; every other request answers at once
SOCKET = "api.path"  # where the socket is, which a long data path moves elsewhere
PERSON = "Hoopoe 用户"  # the Core has one signed-in person


class Unavailable(Exception):
    pass


class _Connection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("apps", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def runtimes(catalog=None):
    from . import execution_choices as ec
    inventory = ec._host_inventory()
    found = [(kind, agent, ec.executable(kind, inventory=inventory)) for kind, agent in (("claude-code", "claude"), ("codex", "codex"))]
    result = [{"id": "native:" + kind, "agent": agent, "program": program, "models": [m["id"] for m in ec.native_models(kind)]}
            for kind, agent, program in found if program]
    if catalog:
        result.extend(ec.app_providers(Path(catalog), result))
    return result


def _request(sock, method, path, body, catalog=None):
    talks = path.endswith("/chat")
    if method == "POST":
        body = {**body, "by": PERSON, **({"runtimes": runtimes(catalog)} if talks or path.startswith("bots") else {}),
                **({"channels": _channels(catalog)} if catalog is not None and path.startswith("bots") else {})}
    connection = _Connection(sock, TURN if talks else 30)
    try:
        connection.request(method, "/" + path, None if method == "GET" else json.dumps(body))
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise Unavailable("组件没有回应，结果未知，请重新读取") from e
    finally:
        connection.close()


def _channels(catalog):
    """The projects a Bot may propose a Task in. A Bot only ever sees their names."""
    from . import channels
    try:
        return [c["name"] for c in channels.list_channels(catalog)]
    except Exception:
        return []


def call_running(catalog, method, path, body=None):
    """For another process of this machine, such as one SSH started: ask the process the running Core keeps, never start one."""
    if method not in ("GET", "POST") or not PATH.fullmatch(path) or ".." in path:
        return None
    try:
        sock = (Path(catalog) / ".workflow" / SOCKET).read_text()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.connect(sock)
    except OSError as e:
        raise Unavailable("那台机器上的 Hoopoe 没有在运行。在上面执行 hoopoe-core start") from e
    return _request(sock, method, path, body, catalog)


class Apps:
    def __init__(self, catalog):
        self.catalog, self.workflow, self.bots = Path(catalog), Path(catalog) / ".workflow", Path(catalog).parent / "bots"
        self.socket, self.short = str(self.workflow / "api.sock"), None
        self.child, self.lock, self.closed = None, threading.Lock(), False

    def resume(self):
        """Open runs and the Bots' schedules go on without anyone looking at them, and other workspaces can reach them."""
        def start():
            try:
                self._ensure()
            except Unavailable:
                pass  # the page says so when it is opened
        threading.Thread(target=start, daemon=True).start()

    def _ensure(self):
        from .resources import skill_path
        with self.lock:
            if self.closed:
                raise Unavailable("Hoopoe Core 正在停止")
            if self.child:
                if self.child.poll() is None:
                    if Path(self.socket).exists():
                        return
                    self.child.stdin.close()
                    try:
                        self.child.wait(10)
                    except subprocess.TimeoutExpired:
                        self.child.kill()
                        self.child.wait()
                self.child.stdin.close()
                self.child.stdout.close()
            entry = Path(os.environ.get("HOOPOE_APPS_HOST") or skill_path() / "superagent-host/apps.ts")
            if not (entry.parent / "node_modules/@feng-y/workflow").is_dir():
                raise Unavailable("这台 Core 没有安装 Bot 和 Workflow 组件")
            self.workflow.mkdir(parents=True, mode=0o700, exist_ok=True)
            if len(os.fsencode(self.workflow / "api.sock")) > 100:  # macOS allows 104 bytes for the path of a socket
                if self.short:
                    shutil.rmtree(self.short, ignore_errors=True)
                self.short = tempfile.mkdtemp(prefix="hoopoe-", dir="/tmp")  # only this user can enter it
                self.socket = self.short + "/api.sock"
            # A gateway's model list can exceed the OS limit on a single environment variable.
            with (self.workflow / "service.log").open("ab") as log, tempfile.TemporaryFile(dir=self.workflow) as inventory:
                inventory.write(json.dumps(runtimes(self.catalog)).encode())
                inventory.seek(0)
                self.child = subprocess.Popen([os.environ.get("CHIEF_SUPERAGENT_NODE", "node"), "--disable-warning=ExperimentalWarning", str(entry),
                                               str(self.workflow), str(self.bots), self.socket],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                              pass_fds=(inventory.fileno(),), env={**os.environ, "HOOPOE_APPS_RUNTIME_FD": str(inventory.fileno()),
                                                                                  "CHIEF_PYTHON": sys.executable})
            ready = threading.Timer(15, self.child.kill)
            ready.start()
            try:
                if self.child.stdout.readline().strip() != b"ready":
                    self.child.kill()
                    self.child.wait()
                    raise Unavailable("Bot 和 Workflow 组件没有启动，详情见 " + str(self.workflow / "service.log"))
                (self.workflow / SOCKET).write_text(self.socket)
            finally:
                ready.cancel()

    def call(self, method, path, body=None):
        """(status, value), or None when there is no such path. Raises Unavailable when the outcome is not known."""
        if not PATH.fullmatch(path) or ".." in path:
            return None
        self._ensure()
        return _request(self.socket, method, path, body, self.catalog)

    def own(self, method, path, body=None):
        """What the Core itself asks of the Bots process. It never starts one: a poll must not bring it up."""
        if not OWN.fullmatch(path):
            return None
        with self.lock:
            if self.closed or not self.child or self.child.poll() is not None:
                raise Unavailable("Bot 和 Workflow 组件没有在运行")
        return _request(self.socket, method, path, body or {})

    def close(self):
        with self.lock:
            self.closed = True
            child = self.child
        if child and child.poll() is None:
            child.stdin.close()
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        if child:
            child.stdout.close()
        if self.short:
            shutil.rmtree(self.short, ignore_errors=True)
