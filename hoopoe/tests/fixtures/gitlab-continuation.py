"""Isolated glab responses and exact Git push to a disposable bare repo."""
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlsplit

path = Path(sys.argv[0]).parent
fixture = json.loads((path/"forge.json").read_text())
mr = fixture["mr"]
args = sys.argv[1:]

if Path(sys.argv[0]).name == "git":
    git = fixture["real_git"]
    if args[2:3] == ["push"]:
        assert args[3:] == ["--porcelain", "--no-follow-tags", fixture["remote"],
                            mr["sha"]+":refs/heads/"+mr["source_branch"]], args
        args[5] = fixture["bare"]
    os.execv(git, [git, *args])

assert args[:3] == ["api", "--hostname", "gitlab.example.test"], args
with (path/"forge.log").open("a") as log:
    print(json.dumps(args[3:]), file=log)
project = "projects/team%2Frepo"
endpoint = urlsplit(args[3])
mode = (path/"mode").read_text()
if "POST" in args:
    assert args[3:] == [project+"/merge_requests", "-X", "POST", "-f",
                        "source_branch="+mr["source_branch"], "-f", "target_branch=main", "-f", "title=repair"]
    (path/"created").touch(exist_ok=False)
    sys.exit("creation response lost")
if endpoint.path == project+"/merge_requests":
    assert parse_qs(endpoint.query)["source_branch"] == [mr["source_branch"]]
    value = [mr, dict(mr, iid=8)] if mode == "ambiguous" else [mr]
    if not (path/"created").exists():
        value = []
elif endpoint.path == project+"/merge_requests/7":
    value = dict(mr)
    if mode == "unreadable":
        sys.exit("fixture HTTP 502")
    if mode == "merged":
        value.update(state="merged", merge_commit_sha="d"*40)
    if mode == "pending":
        value["diff_refs"] = None
        hold = path/"hold-diff-refs"
        if hold.exists():
            (path/"diff-refs-held").touch()
            deadline = time.monotonic()+25
            while hold.exists():
                if time.monotonic() >= deadline:
                    sys.exit("fixture diff_refs hold timed out")
                time.sleep(.05)
    if mode == "wrong":
        value.update(sha="b"*40, diff_refs=dict(mr["diff_refs"], head_sha="b"*40))
    if mode == "wrong-base":
        value["diff_refs"] = dict(mr["diff_refs"], base_sha="c"*40)
else:
    assert endpoint.path == project, args
    value = {"id": 5, "path_with_namespace": "team/repo"}
print(json.dumps(value))
