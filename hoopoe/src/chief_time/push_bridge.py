"""Compatibility adapter for the current loopback Web host.

The existing host owns the poll lifecycle and reads its canonical task store.
TypeScript Core owns subscriptions, deduplication and Web Push transport.
No new port, model runtime, notification service or copy of the sender.
"""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from urllib.parse import urlsplit


class PushUnavailable(RuntimeError):
    pass


def public_origin(value):
    if not value:
        return None
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path not in ("", "/") or url.query or url.fragment
            or any(c.isspace() for c in value) or "\\" in value):
        raise ValueError("CHIEF_WEB_ORIGIN must be one exact HTTPS origin")
    try:
        port = url.port
    except ValueError as e:
        raise ValueError("invalid HTTPS origin port") from e
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("invalid HTTPS origin port")
    return "https://" + url.netloc.lower()


class PushBridge:
    def __init__(self, catalog, snapshot):
        self.directory = Path(catalog) / ".push"
        self.snapshot = snapshot
        self.executable = os.environ.get("CHIEF_PUSH_HELPER") or shutil.which("hoopoe-push")
        self.enabled = bool(self.executable)
        self.stop_event = threading.Event()
        self.thread = None

    def call(self, operation, data=None):
        if not self.enabled:
            raise PushUnavailable("push helper unavailable")
        if operation not in ("status", "subscribe", "unsubscribe", "sync", "test"):
            raise PushUnavailable("unsupported push operation")
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077:
                raise PushUnavailable("push directory must be private")
            # One state-file owner across web handler threads and processes of
            # this compatibility host. Hold the lock through the helper call.
            fd = os.open(self.directory / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                p = subprocess.run([self.executable, operation, str(self.directory)],
                                   input=json.dumps(data or {}), capture_output=True, text=True, timeout=85)
                result = json.loads(p.stdout)
                if p.returncode or result.get("ok") is not True or not isinstance(result.get("result"), dict):
                    raise PushUnavailable("push operation unavailable")
                return result["result"]
            finally:
                os.close(fd)
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as e:
            raise PushUnavailable("push operation unavailable") from e

    def subscribe(self, subscription):
        # Baseline is produced on the server; the browser cannot acknowledge
        # another device's decisions or create artificial notification events.
        data = self.snapshot()
        if not data.get("complete") and not isinstance(data.get("unavailableThreads"), list):
            raise PushUnavailable("goal snapshot unavailable")
        return self.call("subscribe", {"subscription": subscription, "snapshot": data})

    def tick(self):
        # No filesystem or catalog work until a device has actually subscribed.
        if not self.enabled or not (self.directory / "state.json").is_file():
            return
        status = self.call("status")
        if status.get("subscriptionIds"):
            self.call("sync", {"snapshot": self.snapshot()})

    def start(self):
        if not self.enabled or self.thread is not None:
            return
        def run():
            while not self.stop_event.is_set():
                try:
                    self.tick()
                except PushUnavailable:
                    # No endpoint, key or transcript appears in the service log.
                    pass
                self.stop_event.wait(5)
        self.thread = threading.Thread(target=run, name="hoopoe-push", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
