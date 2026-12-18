"""Built-in role for a managed development worker. Does not grant authority."""
from hashlib import sha256

from .store import Conflict, decode, encode

from pathlib import Path
import os
import stat

_ID = "hoopoe-development"
_NAME = "Hoopoe Development"
READY_PROMPT = "Reply READY and wait for Hoopoe to send the development goal. Do not inspect files or take action yet."


def snapshot(catalog=None):
    job = Path(__file__).with_name("development-bot.md").read_text(encoding="utf-8").strip()
    if catalog is not None:
        override = Path(catalog) / "development-bot.md"
        try:
            with os.fdopen(os.open(override, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r", encoding="utf-8") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
                    raise Conflict("invalid private development Bot behavior file")
                extra = f.read().strip()
        except FileNotFoundError:
            pass
        else:
            if extra:
                job += "\n\nWorkspace notes (do not extend operative authority):\n" + extra
    definition = {"id": _ID, "name": _NAME, "job": job}
    return {**definition, "version": sha256(encode(definition).encode()).hexdigest()[:16]}


def bootstrap(runtime):
    # Never append positional arguments to an arbitrary registered command.
    if runtime.get("source") == "native":
        return [*runtime["argv"], READY_PROMPT]
    if runtime.get("source") == "magpie":
        return [*runtime["argv"], "--hoopoe-development-ready"]
    return runtime["argv"]


def instruction(s, todo_id, worker_id, text):
    if not worker_id:
        return text
    launches = s.rows(
        "SELECT intent FROM actions WHERE todo_id=? AND worker_id=? AND kind='launch' "
        "AND state='confirmed' AND association='bound' ORDER BY updated DESC,id DESC",
        (todo_id, worker_id),
    )
    if not launches:
        return text
    launched = decode(launches[0]["intent"])
    job = launched.get("bot")
    if not job:
        return text
    base = {"id","name","job","version"}
    if (not isinstance(job, dict) or not all(isinstance(v,str) for v in job.values())
            or not ((set(job) == base and job["id"] == _ID)
                    or (set(job) == base | {"sourceVersion","origin"} and job["origin"] == "orca"))
            or sha256(encode({k:v for k,v in job.items() if k!="version"}).encode()).hexdigest()[:16] != job["version"]):
        raise Conflict("development Bot launch receipt has an invalid definition snapshot")
    todo = s.todo(todo_id)
    report = (
        "\n\nAcknowledge the exact instruction with the installed Hoopoe CLI: "
        "post @chief '<what you received>' --kind progress --reply-to <id from chief-msg marker>. "
        "When the candidate commit and local tests are ready, post @chief '<tests and evidence path>' "
        "--kind complete --reply-to <same id> --candidate <full commit SHA>. "
        "Do not claim completion on a blocked run; send a help post instead. "
        "This report does not authorize merge or release."
        if launched.get("dispatch_receipts") else ""
    )
    return (
        f"Role: {job['name']} ({job['id']}@{job['version']})\n"
        f"Responsibility: {job['job']}\n\n"
        f"Goal: {todo['goal']}\nAcceptance: {todo['acceptance']}\n\n"
        f"Current instruction: {text}{report}"
    )
