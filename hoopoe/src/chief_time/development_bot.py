"""Built-in role for a managed development worker. Does not grant authority."""
from hashlib import sha256

from .store import Conflict, decode, encode

_DEFINITION = {
    "id": "hoopoe-development",
    "name": "Hoopoe Development",
    "job": (
        "Advance this goal in the assigned worktree. Inspect the code and the project's "
        "instructions, make the smallest correct change, and run the agreed checks. "
        "Report the changed files, exact candidate, checks actually run and their results, "
        "and any remaining gaps. A claim is not independent verification. Stop at the "
        "authorized scope. Do not merge, publish, deploy or start another worker."
    ),
}
READY_PROMPT = "Reply READY and wait for Hoopoe to send the development goal. Do not inspect files or take action yet."
_VERSION = sha256(encode(_DEFINITION).encode()).hexdigest()[:16]


def snapshot():
    return {**_DEFINITION, "version": _VERSION}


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
    job = decode(launches[0]["intent"]).get("bot")
    if not job:
        return text
    if set(job) != {"id", "name", "job", "version"} or job["id"] != _DEFINITION["id"] or any(
        not isinstance(v,str) for v in job.values()
    ) or sha256(encode({k:v for k,v in job.items() if k!="version"}).encode()).hexdigest()[:16] != job["version"]:
        raise Conflict("development Bot launch receipt has an invalid definition snapshot")
    todo = s.todo(todo_id)
    return (
        f"Role: {job['name']} ({job['id']}@{job['version']})\n"
        f"Responsibility: {job['job']}\n\n"
        f"Goal: {todo['goal']}\nAcceptance: {todo['acceptance']}\n\n"
        f"Current instruction: {text}"
    )
