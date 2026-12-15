"""Run the frozen prompt-binding evaluation in fresh native Claude Code terminals.

Each prepared run directory (see setup.py) gets one hc terminal with cwd there. The runner answers
the workspace-trust dialog, pastes request.txt, waits for EVAL_RESULT_WRITTEN, then records the
session transcript facts in native.json and kills the terminal.

  python3 setup.py /tmp/chief-eval/orig && python3 native_run.py /tmp/chief-eval/orig --parallel 3
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

READ = re.compile(r'"name":\s*"Read".*?"file_path":\s*"([^"]+)"', re.S)
CAT = re.compile(r"(?:^|[;&|]\s*)(?:cat|head|tail|less)\s+([^\s;|&<>]+)")


def files_read(text):
    """Fixture basenames loaded through the Read tool or a shell cat/head/tail."""
    def plain(m):
        return re.fullmatch(r"[\w.-]+", m) is not None
    names = {Path(m).name for m in READ.findall(text)}
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") != "assistant":
            continue
        for c in (e.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Bash":
                names |= {Path(m).name for m in CAT.findall((c.get("input") or {}).get("command") or "")
                          if plain(Path(m).name)}
    return names


def hc(*args, timeout=60):
    return subprocess.run(["hc", *args], capture_output=True, text=True, timeout=timeout)


def launch(name, cwd, profile):
    out = hc("run", "--json", "--bg", "--no-parent", "--no-notify", "--name", name, "--cwd", str(cwd), "--", "zsh", "-ic", profile)
    return json.loads(out.stdout)["address"]


def screen(address):
    return hc("read", address).stdout


def wait_ready(address, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = screen(address)
        if re.search(r"do you trust|trust this folder", text, re.I):
            hc("keys", address, "enter")
            time.sleep(2)
            continue
        if re.search(r"shortcuts|accept edits|bypass permissions", text, re.I):
            return True
        time.sleep(2)
    return False


def transcript(cwd, since):
    """The newest Claude session jsonl for this cwd that started after launch."""
    slug = str(cwd).replace("/", "-")
    d = Path.home() / ".claude" / "projects" / slug
    files = [f for f in d.glob("*.jsonl") if f.stat().st_mtime >= since] if d.exists() else []
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


def last_assistant(log):
    text = ""
    if log and log.exists():
        for line in log.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            m = e.get("message") or {}
            c = m.get("content")
            if e.get("type") == "assistant" and isinstance(c, list):
                text = " ".join(x.get("text", "") for x in c if x.get("type") == "text") or text
    return text


def ended_with_api_error(log, since):
    """True when the transcript's latest event is a provider error from this attempt."""
    if not log or not log.exists():
        return False
    lines = [x for x in log.read_text().splitlines() if x.strip()]
    if not lines:
        return False
    try:
        e = json.loads(lines[-1])
    except ValueError:
        return False
    stamp = e.get("timestamp")
    try:
        at = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else 0
    except ValueError:
        at = 0
    if at < since - 5:
        return False
    c = (e.get("message") or {}).get("content")
    return e.get("type") == "assistant" and isinstance(c, list) and any(
        "API Error" in x.get("text", "") for x in c if x.get("type") == "text")


def run_one(root, name, profile):
    d = root / name
    started = time.time()
    address = launch("eval-" + root.name + "-" + name, d, profile)
    try:
        if not wait_ready(address):
            raise RuntimeError("terminal never became ready: " + address)
        request = (d / "request.txt").read_text()
        hc("send", address, request)
        sent = time.time()
        deadline = time.time() + 2400
        attempts = 0
        while time.time() < deadline:
            if (d / "result.json").exists():
                try:
                    json.loads((d / "result.json").read_text())
                    break
                except ValueError:
                    pass
            log = transcript(d, started - 5)
            if ended_with_api_error(log, sent) or (log is None and re.search(r"API Error", screen(address))):
                attempts += 1
                if attempts > 3:
                    raise RuntimeError("model rejects the request: " + last_assistant(log)[:200])
                print(name, "retry after API error", flush=True)
                time.sleep(120)
                hc("send", address, request)
                sent = time.time()
            time.sleep(8)
        else:
            raise RuntimeError("no result.json within the deadline: " + address)
        hc("wait", address, timeout=180)
        log = transcript(d, started - 5)
        refs = {"request.txt"}
        if log:
            refs |= files_read(log.read_text())
        (d / "native.json").write_text(json.dumps(
            {"address": address, "session": log.stem if log else None, "loaded_references": sorted(refs),
             "native_log_count": 1 if log else 0}, indent=2))
    finally:
        hc("kill", address)
    print(name, "done", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--profile", default="pro_cc", help="zsh-ic command that starts the native Claude Code session")
    a = ap.parse_args()
    names = a.only or sorted(p.name for p in a.root.iterdir() if (p / "request.txt").exists())
    sem = threading.Semaphore(a.parallel)
    errors = []

    def worker(n):
        with sem:
            try:
                run_one(a.root, n, a.profile)
            except Exception as e:  # one failed run stays visible; the record then cannot be built
                errors.append((n, str(e)))
                print(n, "FAILED", e, flush=True)

    threads = [threading.Thread(target=worker, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        print(json.dumps(errors, indent=2), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
