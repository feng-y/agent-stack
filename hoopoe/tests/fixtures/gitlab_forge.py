"""One GitLab project with a memory, as the `glab` and `git` a bridge finds on PATH.

`forge.json` beside this script names the project's bare repository. A push to the project's URL goes there, and the
bare repository's own hooks may refuse it. Files that tests create beside it change how it answers:
`create` holds `lost` (the MR opens, then the network is gone), `silent` (it is gone before) or the HTTP status that answers and opens nothing.
`offline` is that lost network: it fails every read, `no-refs` withholds diff_refs or holds their late head, and `hold-push` stops the push until it is removed.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

here = Path(sys.argv[0]).parent
forge = json.loads((here/"forge.json").read_text())
args = sys.argv[1:]


def log(line):
    with (here/"forge.log").open("a") as out:
        print(line, file=out)


def git(*argv):
    return subprocess.run([forge["real_git"], "--git-dir", forge["bare"], *argv], capture_output=True, text=True).stdout.strip()


if Path(sys.argv[0]).name == "git":
    if "push" in args:
        log("push")
        if (here/"hold-push").exists():
            (here/"holding").write_text(str(os.getpid()))
            while (here/"hold-push").exists():
                time.sleep(.02)
        args = [forge["bare"] if a == forge["url"] else a for a in args]
    os.execv(forge["real_git"], [forge["real_git"], *args])

assert args[:3] == ["api", "--hostname", "gitlab.example.test"], args
rest = args[3:]
mode = (here/"create").read_text() if (here/"create").exists() else ""
state = here/"mrs.json"
mrs = json.loads(state.read_text()) if state.exists() else []
project = "projects/team%2Frepo"


def show(mr):
    if mr["state"] == "opened":
        mr["sha"] = git("rev-parse", "refs/heads/" + mr["source_branch"])
    base = mr.get("base") or git("merge-base", mr["sha"], "refs/heads/" + mr["target_branch"])
    late = (here/"no-refs").read_text() if (here/"no-refs").exists() else None
    return {**mr, "source_project_id": 5, "target_project_id": 5, "web_url": "https://gitlab.example.test/team/repo/-/merge_requests/%d" % mr["iid"],
            "merge_commit_sha": mr["sha"] if mr["state"] == "merged" else None,
            "diff_refs": None if late == "" else {"base_sha": base, "head_sha": late or mr["sha"]}}


if "POST" in rest:
    assert rest[:4] == ["-i", "-X", "POST", project + "/merge_requests"], rest
    fields = dict(f.split("=", 1) for f in rest[5::2])
    log("create")
    if mode.isdigit():
        print("HTTP/2.0 %s\n\n%s" % (mode, json.dumps({"message": "you may not open merge requests now"})))
        sys.exit("glab: " + mode)
    if mode != "silent":
        assert not [m for m in mrs if m["state"] == "opened" and m["source_branch"] == fields["source_branch"]], "GitLab allows one open MR"
        mrs.append({**fields, "iid": len(mrs) + 7, "state": "opened"})
        mrs[-1] = {k: v for k, v in show(mrs[-1]).items() if k in ("iid", "state", "sha", "title", "source_branch", "target_branch")}
        state.write_text(json.dumps(mrs))
    if mode:
        (here/"offline").touch()
        sys.exit("Post https://user:secret@gitlab.example.test/api: connection reset")
    print("HTTP/2.0 201 Created\n\n" + json.dumps(show(mrs[-1])))
    sys.exit()
if (here/"offline").exists():
    sys.exit("glab: 502 Bad Gateway")
endpoint = urlsplit(rest[0])
if endpoint.path == project:
    print(json.dumps({"id": 5, "path_with_namespace": "team/repo"}))
elif endpoint.path == project + "/merge_requests":
    query = {k: v[0] for k, v in parse_qs(endpoint.query).items()}
    found = [m for m in reversed(mrs) if m["source_branch"] == query["source_branch"] and query["state"] in ("all", m["state"])]
    print(json.dumps([show(m) for m in found][:int(query["per_page"])]))
elif endpoint.path.startswith(project + "/repository/commits/"):
    print(json.dumps({"committed_date": git("show", "-s", "--format=%cI", endpoint.path.split("/")[-1])}))
else:
    print(json.dumps(show(next(m for m in mrs if endpoint.path == project + "/merge_requests/%d" % m["iid"]))))
