"""Verification commands that may take hours, run by a process of their own.

Whoever asks starts the job once and reads it later: nothing waits in a follow-up or in an Agent's turn. The process
holds a lock for as long as it lives, so a job without a result and without a holder is known to have died. A check
is made to be repeated, so such a job is run again, a few times.
"""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .store import Conflict, Store, encode, now

HOURS = 2  # of one command: only a guard against one that hangs
TRIES = 3
ASK = 10  # seconds between looks at whether the Goal still wants it
AT_ONCE = 5  # seconds a caller stays for a job that is quickly done
# It is told where this code is, not through PYTHONPATH: the checks would inherit that.
RUNNER = "import sys; sys.path.insert(0, sys.argv[1]); from chief_time.check_jobs import main; main(*sys.argv[2:])"
RUNNING = {"running": True, "evidence": "not yet: the command goes on in the background. Core records its result and wakes you with "
                                        "criterion.check_finished; settle this wake instead of waiting or asking again"}
DETACHED, RESULT, SPEC, STATUS, LOCK = "detached", "result.json", "job.json", "status.json", "lock"


def _json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def directory(root, *key):
    return Path(root) / "checks" / hashlib.sha256(encode(list(key)).encode()).hexdigest()[:32]


def alive(job):
    try:
        with (job / LOCK).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except FileNotFoundError:
        return False
    except OSError:  # held, or nobody can tell
        return True


def _start(job, spec):
    from .handoff import atomic_json
    job.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The lock is taken here and handed over, so there is no moment in which a started job looks dead.
    with (job / LOCK).open("a") as lock:
        for _ in range(20):  # `alive` holds it for a moment to look
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.01)
        else:
            return
        (job / RESULT).unlink(missing_ok=True)
        (job / DETACHED).unlink(missing_ok=True)
        atomic_json(job / SPEC, spec)  # after those two: `_settle` must not take what is left of an earlier run for this one's
        atomic_json(job / STATUS, {"index": 1, "since": now()})
        with (job / "runner.log").open("ab") as log:
            subprocess.Popen([sys.executable, *(["-I"] if sys.flags.isolated else []), "-c", RUNNER, str(Path(__file__).resolve().parents[1]), str(job), str(lock.fileno())],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, pass_fds=(lock.fileno(),))


def follow(root, todo, revision, key, commands, cwd, *, record=None, wait=AT_ONCE):
    """The results of these commands in this place, or {"running": job} while they are not there yet.

    A criterion keeps its result for replay. The native Pipeline consumes a failure once."""
    job = directory(root, key, commands, str(cwd), revision)
    for _ in range(40):  # one whose result was already taken is about to leave
        if (job / SPEC).exists() or not alive(job):
            break
        time.sleep(0.05)
    dead, started = not alive(job), False  # asked first: a job that ends in between has left its result
    if dead and _json(job / RESULT) is None:
        spec = _json(job / SPEC) or {}
        tries = spec.get("tries", 0) + 1
        if tries > TRIES:
            (job / SPEC).unlink(missing_ok=True)
            return {"error": "its process ended %d times without a result" % TRIES, "command": commands[0], "results": []}
        _start(job, {"root": str(root), "todo": todo, "revision": revision, "commands": commands, "cwd": str(cwd), "record": record, "tries": tries})
        started = True
    # A follow-up that finds the job still running has nothing to stay for; one who asks for a criterion does.
    deadline = time.monotonic() + (wait if started or record else 0)
    while (result := _json(job / RESULT)) is None:
        if time.monotonic() >= deadline:
            return {"running": job.name}
        time.sleep(0.05)
    if not record and not result.get("passed"):
        os.replace(job / RESULT, job / "last-result.json")
        (job / SPEC).unlink(missing_ok=True)
    return result


def ended(root, name):
    """Whether a job that was running has a result, or died and has to be looked at."""
    job = Path(root) / "checks" / name
    return (job / RESULT).is_file() or not alive(job)


def running(root):
    """What runs now, for a page: which command of how many, and since when."""
    found = []
    for spec in (Path(root) / "checks").glob("*/" + SPEC):
        job, value = spec.parent, _json(spec)
        status = _json(job / STATUS)
        if value and status and not (job / RESULT).is_file() and alive(job):
            found.append({"todo": value["todo"], "command": " ".join(value["commands"][status["index"] - 1])[:120],
                          "index": status["index"], "total": len(value["commands"]), "since": status["since"]})
    return found


def _wanted(spec):
    """The Goal these commands check is still the one in force. A paused Task keeps its check."""
    try:
        from .web_api import open_store
        with closing(open_store(Path(spec["root"]))) as s:
            t = s.todo(spec["todo"])
            return t["status"] not in ("completed", "cancelled") and t["work_revision"] == spec["revision"]
    except Conflict:
        return False
    except Exception:
        return True  # a store that does not answer now says nothing about the Goal


def _command(argv, cwd, log, spec):
    """(exit code, None) or (None, why there is none)."""
    try:
        # It runs what a Worker wrote, so it is no person: the commands of a person refuse it.
        child = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                 env={**os.environ, "HOOPOE_NATIVE_WORKER": "1"})
    except OSError as e:
        return None, "cannot run: " + str(e.strerror or e)
    begin = asked = time.monotonic()
    while True:
        try:
            return child.wait(1), None
        except subprocess.TimeoutExpired:
            at, why = time.monotonic(), None
            if at - begin > HOURS * 3600:
                why = "did not finish in %s hours" % HOURS
            elif at - asked > ASK:
                asked = at
                why = None if _wanted(spec) else "stopped: the Goal it checks has ended or changed"
            if why:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                return None, why


def _run(job, spec):
    from . import acceptance
    from .handoff import atomic_json
    results = []
    for index, argv in enumerate(spec["commands"], 1):
        atomic_json(job / STATUS, {"index": index, "since": now()})
        path = job / ("%d.log" % index)
        with path.open("wb") as log:
            code, why = _command(argv, spec["cwd"], log, spec)
        with path.open("rb") as log:
            log.seek(max(0, path.stat().st_size - 20000))
            tail = log.read().decode(errors="replace")[-5000:]
        if why:
            return {"error": why, "command": argv, "output": tail, "results": results}
        results.append({"argv": argv, "exit": code, "output": tail})
        if code:
            return {"passed": False, "results": results}
        if acceptance.empty_unittest(argv, tail):
            results[-1]["why"] = acceptance.NO_TESTS
            return {"passed": False, "results": results}
    return {"passed": True, "results": results}


def _criterion(job, spec):
    """One criterion's command: the evidence is recorded here, and the Chief hears of it when it no longer waits."""
    from . import acceptance
    source = spec["record"]

    def runner(argv, cwd):
        done = _run(job, spec)
        last = done["results"][-1] if done["results"] else {"exit": None, "output": done.get("output", "") + "\n" + done["error"]}
        return {"exit": last["exit"], "tail": last["output"][-5000:].strip("\n")}
    with closing(Store(Path(spec["root"]))) as s:
        receipt = acceptance.run_check(s, spec["todo"], spec["commands"][0], spec["cwd"], source, runner)
    return {"passed": receipt["exit"] == 0 and not receipt.get("why"), "receipt": receipt, "results": []}


def main(folder, lock):
    from .handoff import atomic_json
    job, spec = Path(folder), _json(Path(folder) / SPEC)
    os.set_inheritable(int(lock), False)  # what a check leaves running must not look like the check
    done = _criterion(job, spec) if spec["record"] else _run(job, spec)
    atomic_json(job / RESULT, done)
    if spec["record"] and (job / DETACHED).exists():
        with closing(Store(Path(spec["root"]))) as s:
            _tell(s, spec, done["receipt"])


def _tell(s, spec, receipt):
    s.event("check-finished:" + spec["record"], spec["todo"], "criterion.check_finished",
            {"command": spec["commands"][0], "receipt": receipt})


def _settle(s, job):
    """Tells the Chief of a check it was told to wait for whose process ended without doing so. It runs nothing."""
    spec = _json(job / SPEC) or {}
    if (not spec.get("record") or s.row("SELECT 1 FROM inbox WHERE id=?", ("check-finished:" + spec["record"],))
            or not s.row("SELECT 1 FROM todos WHERE id=?", (spec["todo"],)) or alive(job)):
        return
    done = _json(job / RESULT)  # read only now: a process that was just finishing has left it
    if (job / DETACHED).exists():  # else it was started again meanwhile, or its asker got the result
        _tell(s, spec, done["receipt"] if done else {"exit": None, "tail": "", "evidence": "no result: the check's process ended without one"})


def reconcile(s):
    # shortcut: looks at every check that ever outlasted its caller; clean up checks/ when a Profile has thousands
    for flag in (s.root / "checks").glob("*/" + DETACHED):
        _settle(s, flag.parent)


def criterion(s, todo, argv, cwd, *, wait=45, source=None):
    """Runs a criterion's command. One that takes longer goes on by itself; Core records it and wakes the Chief.

    `source` names the request: the same one, asked again after its asker was lost, takes the result it already has."""
    import uuid
    from .handoff import atomic_json
    from .lifecycle import _read
    # A replay belongs to the original Effect even when HEAD or the Goal has moved.
    if source:
        if s.row("SELECT 1 FROM inbox WHERE id=?", ("check-finished:" + source,)):
            return RUNNING
        saved = directory(s.root, "receipt", todo, source).with_suffix(".json")
        prior = _json(saved)
        if prior and "receipt" in prior:
            return prior["receipt"]
    record = source or uuid.uuid4().hex
    t, head = s.todo(todo), _read(cwd, "rev-parse", "HEAD")
    job = directory(s.root, ["criterion", todo, head], [argv], str(cwd), t["work_revision"])
    if source:
        if not prior:
            atomic_json(saved, {"head": head, "revision": t["work_revision"]})
        elif (prior["head"], prior["revision"]) != (head, t["work_revision"]):
            original = directory(s.root, ["criterion", todo, prior["head"]], [argv], str(cwd), prior["revision"])
            if (_json(original / SPEC) or {}).get("record") != source:
                return {"exit": None, "tail": "", "evidence": "no result: the original check is no longer available"}
            (original / DETACHED).touch()
            _settle(s, original)
            return RUNNING
    if (job / DETACHED).exists():
        _settle(s, job)  # its asker is told before the directory is used again
        if (_json(job / SPEC) or {}).get("record") == record:
            return RUNNING
    if (job / RESULT).exists() and (_json(job / SPEC) or {}).get("record") != record:
        os.replace(job / RESULT, job / "last-result.json")
        (job / SPEC).unlink(missing_ok=True)
    got = follow(s.root, todo, t["work_revision"], ["criterion", todo, head], [argv], cwd, record=record, wait=wait)
    if "running" in got:
        (job / DETACHED).touch()
        return RUNNING  # also when it has just ended: its process may be sending the event already
    receipt = got.get("receipt") or {"exit": None, "tail": got["error"], "evidence": "not recorded: " + got["error"]}
    if source:
        atomic_json(saved, {"receipt": receipt})
    return receipt
