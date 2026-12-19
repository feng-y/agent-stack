"""Deterministic Claude stream peer for the installed native-host acceptance."""
import json
from pathlib import Path
import re
import sys
import time

root = Path(sys.argv[1])
args = sys.argv[2:]
session = args[args.index("--session-id")+1]
review = "--tools" in args
mode = "default" if review else args[args.index("--permission-mode")+1]
assert mode == ("default" if review else "auto")
if review:
    assert args[args.index("--tools")+1] == "Read,Grep,Glob"


def emit(**packet):
    print(json.dumps({"session_id": session, **packet}), flush=True)


for line in sys.stdin:
    packet = json.loads(line)
    if packet["type"] == "control_request":
        emit(type="control_response", response={"subtype": "success", "request_id": packet["request_id"],
                                               "response": {"current_permission_mode": mode}})
    elif packet["type"] == "user":
        emit(type="system", subtype="init", permissionMode=mode, model="fixture")
        emit(type="user", uuid=packet["uuid"])
        with (root/"runtime.log").open("a") as log:
            print(json.dumps({"role": "review" if review else "development", "cwd": str(Path.cwd()),
                              "session": session, "input": packet["uuid"]}), file=log)
        text = "Development completed in the owned worktree"
        if review:
            prompt = packet["message"]["content"][0]["text"]
            candidate = re.search(r"Independently review exact candidate ([a-f0-9]{40})", prompt)[1]
            deadline = time.monotonic()+35
            while not (root/"release-review").exists():
                if time.monotonic() >= deadline:
                    sys.exit("Review receipt was never released")
                time.sleep(0.05)
            text = "Reviewed exact candidate diff\nREVIEW-PASS " + candidate
        emit(type="result", subtype="success", result=text)
        break
