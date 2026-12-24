"""The Workflow component beside this Core: one child process, reached over a private Unix socket.

Workflow owns definitions, versions and runs. The Core only keeps the process alive, authenticates the person and
says who acted. The child ends with the Core and goes on from its own store at the next start.
"""
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading

ID = r"[a-z0-9][a-z0-9._-]{0,79}"
READ = re.compile(r"catalog|definitions(?:/%s)?|runs(?:/[0-9a-f]{32})?" % ID)
WRITE = re.compile(r"compile|definitions(?:/%s/(?:publish|default))?|runs(?:/[0-9a-f]{32}/(?:decide|cancel|retry|resolve))?" % ID)
MAX = 256 * 1024
PERSON = "Hoopoe 用户"  # the Core has one signed-in person


class Unavailable(Exception):
    pass


class _Connection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("workflow", timeout=30)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class WorkflowService:
    def __init__(self, catalog):
        self.state = Path(catalog) / ".workflow"
        self.socket = str(self.state / "api.sock")
        self.child, self.lock, self.closed = None, threading.Lock(), False

    def resume(self):
        """Runs that were open when the Core stopped go on without anyone looking at them."""
        if (self.state / "workflow.db").is_file():
            try:
                self._ensure()
            except Unavailable:
                pass  # the page says so when it is opened

    def _ensure(self):
        with self.lock:
            if self.closed:
                raise Unavailable("Hoopoe Core 正在停止")
            if self.child and self.child.poll() is None:
                return
            entry = os.environ.get("HOOPOE_WORKFLOW_SERVICE", "")
            if not Path(entry).is_file():
                raise Unavailable("这台 Core 没有安装 Workflow 组件")
            self.state.mkdir(parents=True, mode=0o700, exist_ok=True)
            with (self.state / "service.log").open("ab") as log:
                self.child = subprocess.Popen([os.environ.get("CHIEF_SUPERAGENT_NODE", "node"), "--disable-warning=ExperimentalWarning", entry, str(self.state), self.socket],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            ready = threading.Timer(15, self.child.kill)
            ready.start()
            try:
                if self.child.stdout.readline().strip() != b"ready":
                    self.child.kill()
                    self.child.wait()
                    raise Unavailable("Workflow 组件没有启动，详情见 " + str(self.state / "service.log"))
            finally:
                ready.cancel()

    def call(self, method, path, body=None):
        """(status, value). Raises Unavailable when the outcome is not known."""
        self._ensure()
        connection = _Connection(self.socket)
        try:
            connection.request(method, "/" + path, None if body is None else json.dumps(body))
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Unavailable("Workflow 组件没有回应，结果未知，请重新读取") from e
        finally:
            connection.close()

    def route(self, method, path, body):
        """What the browser may ask for. None means there is no such route."""
        if not (READ if method == "GET" else WRITE).fullmatch(path):
            return None
        return self.call(method, path, None if method == "GET" else {**body, "by": PERSON})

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
