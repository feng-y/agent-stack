"""Claude stream fixture for an owned worktree and exact Task Feedback receipts."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time

root = Path(sys.argv[1])
args = sys.argv[2:]
session = args[args.index("--session-id")+1]
mode = args[args.index("--permission-mode")+1] if "--permission-mode" in args else "default"


def emit(**packet):
    print(json.dumps({"session_id":session, **packet}), flush=True)


def wait_for_gate(name):
    gate = root/name
    deadline = time.monotonic()+60
    while not gate.exists():
        if time.monotonic() >= deadline:
            sys.exit("Fixture gate timed out: "+name)
        time.sleep(0.05)


for line in sys.stdin:
    packet = json.loads(line)
    if packet["type"] == "control_request":
        assert packet["request"]["subtype"] == "initialize"
        emit(type="control_response", response={"subtype":"success","request_id":packet["request_id"],
                                               "response":{"current_permission_mode":mode}})
    elif packet["type"] == "user":
        emit(type="system",subtype="init",permissionMode=mode,model="fixture")
        prompt = packet["message"]["content"][0]["text"]
        match = re.match(r"Independently review exact candidate ([a-f0-9]{40})",prompt)
        role = "review" if match else "repair" if prompt.startswith("Repair") else "development"
        with (root/"runtime.log").open("a") as log:
            print(json.dumps({"role":role,"cwd":str(Path.cwd()),"session":session,"prompt":prompt}),file=log)
        if role == "repair":
            wait_for_gate("accept-repair")
        emit(type="user",uuid=packet["uuid"])
        wait_for_gate("release-"+role)
        if role == "repair":
            assert mode == "auto" and "Correct the fixture output" in prompt
            Path("a.txt").write_text("repaired\n")
            subprocess.run(["git","add","a.txt"],check=True)
            subprocess.run(["git","commit","-qm","repair from Task Feedback"],check=True)
        text = "Reviewed exact candidate diff\nREVIEW-PASS "+match[1] if match else "Development finished"
        emit(type="result",subtype="success",result=text)
        break
