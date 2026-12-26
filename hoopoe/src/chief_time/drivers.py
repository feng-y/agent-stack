"""The Core keeps one Driver running for each SuperAgent Profile that is not stopped.

Every pass reads `engine.json`, the Profile mode and `driver.lock` again; nothing here records what should run.
A Driver, and the Host under it, reads this Core's pipe as stdin and ends with the Core.
"""
from contextlib import closing
import fcntl
from pathlib import Path
import sqlite3
import subprocess
import threading
import time

from .deployment import driver_command, lock_held
from .store import engine
from .views import goal_roots


def _wanted(root):
    if engine(root) != "superagent":
        return False
    # Not a Store: the Driver itself migrates an older Profile.
    with closing(sqlite3.connect((root / "chief.db").as_uri() + "?mode=ro", uri=True)) as db:
        mode, health = db.execute("SELECT mode,health FROM chief WHERE slot=1").fetchone()
    # `start` writes engine.json before the Store accepts the switch. Only an accepted one has this health.
    return health == "superagent" and mode != "stopped" and not lock_held(root / "driver.lock")


class Drivers:
    def __init__(self, catalog):
        self.catalog = Path(catalog)
        self.children = {}  # Profile root -> (the last Driver started, when, seconds until the next may start)
        self.lock, self.stop_event = threading.Lock(), threading.Event()

    def start(self):
        def run():
            while not self.stop_event.is_set():
                self.tick()
                self.stop_event.wait(5)
        threading.Thread(target=run, name="hoopoe-drivers", daemon=True).start()

    def tick(self):
        from .cli import ROOT
        for root in dict.fromkeys(p.resolve() for p in (*goal_roots(self.catalog), Path(ROOT))):
            try:
                with self.lock:
                    if not self.stop_event.is_set():
                        self._ensure(root)
            except Exception as e:  # one bad Profile must not leave the others without a Driver
                print("hoopoe-core: driver of %s: %s" % (root.name, e), flush=True)

    def _ensure(self, root):
        child, began, delay = self.children.get(root, (None, 0, 0))
        if child and child.poll() is None or not _wanted(root):
            return
        since = time.monotonic() - began
        if child and (child.returncode == 0 or since > 60):
            delay = 0
        if since < delay:
            return
        with (root / "lifecycle.lock").open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if not _wanted(root):  # a switch of engine writes engine.json before it is accepted
                return
            (root / "superagent").mkdir(mode=0o700, exist_ok=True)
            with (root / "superagent/driver.log").open("ab") as log:
                started = subprocess.Popen([*driver_command(root), "--with-core"], stdin=subprocess.PIPE, stdout=log, stderr=log,
                                           start_new_session=True)
        self.children[root] = (started, time.monotonic(), min(max(delay * 2, 1), 30))
        if child:
            child.stdin.close()  # only now: a Host that outlived its Driver ends with this pipe

    def close(self):
        self.stop_event.set()
        with self.lock:
            children = [child for child, _, _ in self.children.values()]
        for child in children:
            child.stdin.close()
        deadline = time.monotonic() + 10
        for child in children:
            try:
                child.wait(max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
