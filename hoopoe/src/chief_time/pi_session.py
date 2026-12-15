"""Read a handed-off Pi Session from its live native reference."""
import json
from pathlib import Path

from .native_reader import text_of, ts
from .store import Conflict


def live(terminal, path):
    try:
        ref = json.loads(Path(path).read_text())
        session = Path(ref["sessionFile"]).resolve(strict=True)
        with session.open() as f:
            header = json.loads(f.readline())
        if ref["pid"] != (terminal.get("foreground") or {}).get("pid"):
            raise Conflict("Pi reference is for a different foreground process")
        if header["type"] != "session" or header["id"] != ref["id"]:
            raise Conflict("Pi native Session identity changed")
        return {"pi_ref": str(path), "pi_file": str(session), "pi_id": ref["id"]}, ref.get("leafId")
    except (OSError, ValueError, TypeError, KeyError) as e:
        raise Conflict("Pi live Session reference unavailable") from e


def checked(binding, terminal):
    actual, leaf = live(terminal, binding["pi_ref"])
    if any(binding.get(k) != v for k, v in actual.items()):
        raise Conflict("Pi native Session changed")
    return leaf


def branch(binding, leaf):
    """Read only the active branch. Sibling replies never settle an action."""
    entries = {}
    with Path(binding["pi_file"]).open() as f:
        header = json.loads(f.readline())
        if header.get("id") != binding["pi_id"]:
            raise Conflict("Pi native Session file changed")
        for line in f:
            if not line.endswith("\n"):
                break
            entry = json.loads(line)
            if entry.get("id"):
                entries[entry["id"]] = entry
    chain = []
    seen = set()
    while leaf:
        if leaf in seen or leaf not in entries:
            raise Conflict("Pi active branch is incomplete")
        seen.add(leaf)
        entry = entries[leaf]
        chain.append(entry)
        leaf = entry.get("parentId")
    return reversed(chain)


def records(binding, terminal):
    for entry in branch(binding, checked(binding, terminal)):
        if entry["type"] == "compaction":
            yield {"kind": "boundary"}
            continue
        if entry["type"] != "message":
            continue
        message = entry["message"]
        body = text_of(message.get("content"))
        created = ts(entry.get("timestamp"))
        if message["role"] == "user":
            kind = "input"
        elif message["role"] == "assistant" and body and message.get("stopReason") == "stop":
            kind = "native_reply"
        else:
            continue
        if created is not None:
            yield {"kind": kind, "body": body, "created": created, "native_id": entry["id"]}
