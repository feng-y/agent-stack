"""See and control the local Hoopoe service: `hoopoe-core status | start | stop | restart | logs | discover`."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

RECORD = ".serve.json"
NOT_RUNNING = 3  # the exit code service managers use for "status: stopped"


def release():
    """The installed release this program belongs to; a source checkout has none."""
    try:
        return (Path(sys.prefix).parent / "release-id").read_text().strip()
    except OSError:
        return None


def _manager():
    # Whoever starts a stopped service again must also be the one to stop it.
    return ("hoopoe-core" if os.environ.get("HOOPOE_DETACHED") else "supervisord" if os.environ.get("SUPERVISOR_ENABLED") else
            "systemd" if os.environ.get("INVOCATION_ID") else
            "launchd" if os.environ.get("XPC_SERVICE_NAME", "0") != "0" else None)


@contextmanager
def recorded(catalog, origin):
    """Hold a lock for as long as this service runs. The kernel drops it on any exit, so a record never outlives its process."""
    catalog = Path(catalog)
    catalog.mkdir(parents=True, mode=0o700, exist_ok=True)
    with os.fdopen(os.open(catalog / RECORD, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as f:
        for _ in range(20):  # a concurrent `status` holds the lock for an instant
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.05)
        else:
            yield  # another service already owns this data and stays the one on record
            return
        f.truncate(0)
        json.dump({"pid": os.getpid(), "origin": origin, "startedAt": int(time.time()), "release": release(), "manager": _manager()}, f)
        f.flush()
        yield


def running(catalog):
    try:
        with os.fdopen(os.open(Path(catalog) / RECORD, os.O_RDONLY | os.O_NOFOLLOW), "r") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                return json.load(f)
    except (OSError, ValueError):
        return None


def _answers(origin):
    url = urlsplit(origin)
    conn = (http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection)(url.hostname, url.port, timeout=3)
    try:
        conn.request("GET", "/")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _workspaces():
    from .core_bridge import run
    peers = run("list")
    if not isinstance(peers, list):
        return None
    def check(peer):
        begin = time.monotonic()
        reply = run("call", peer["key"], "status") or {}
        ok = reply.get("status") == 200
        return {"key": peer["key"], "label": peer["label"], "ssh": peer["ssh"], "connected": ok,
                "ms": round((time.monotonic() - begin) * 1000), "version": reply["data"].get("version") if ok else None,
                "error": None if ok else reply.get("error") or "no reply"}
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(check, peers))


def _tasks(catalog):
    from .web_api import list_threads
    rows = list_threads(Path(catalog))
    readable = [r for r in rows if not r.get("unavailable")]
    return {"open": sum(not r.get("ended") for r in readable), "total": len(rows), "unreadable": len(rows) - len(readable)}


def _execution(catalog):
    from .execution_choices import discover
    from .store import Conflict
    try:
        found = discover(catalog)
    except Conflict as exc:
        return {"error": str(exc)}
    provider = found["magpieProvider"]
    return {"entries": [{"name": c["name"], "ready": c["ready"]} for c in found["choices"] if c["source"] != "magpie"],
            "defaults": {role: d["ref"].split("@")[0] for role, d in found["defaults"].items()},
            "magpie": {"state": provider["state"], "models": len(provider["models"])}}


def _unrecorded(catalog):
    """A service started by a release from before the record: only its address is known."""
    try:
        origin = json.loads((Path(catalog) / ".web.json").read_text())["url"]
        return {"origin": origin, "pid": None, "startedAt": None, "release": None, "manager": None} if _answers(origin) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def status(catalog):
    service = running(catalog) or _unrecorded(catalog)
    with ThreadPoolExecutor(4) as pool:
        answers = pool.submit(_answers, service["origin"]) if service else None
        tasks, execution, workspaces = pool.submit(_tasks, catalog), pool.submit(_execution, catalog), pool.submit(_workspaces)
        return {"running": bool(service), "answering": bool(answers and answers.result()), "service": service, "release": release(),
                "catalog": str(catalog), "tasks": tasks.result(), "execution": execution.result(), "workspaces": workspaces.result()}


def _duration(seconds):
    days, hours, minutes = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    return f"{days} 天 {hours} 小时" if days else f"{hours} 小时 {minutes} 分" if hours else f"{minutes} 分" if minutes else "不到 1 分"


def describe(s):
    service, short = s["service"], lambda commit: commit[:8] if commit else "源码"
    rows = [("服务", "没有在运行。用 hoopoe-core start 启动" if not service else "正在运行" if s["answering"] else "进程还在，但网页没有应答")]
    if service:
        rows.append(("网页", service["origin"]))
        rows.append(("进程", "由较早的版本启动，重启后才能看到详情") if service["pid"] is None else ("进程", f"pid {service['pid']}，已运行 {_duration(int(time.time()) - service['startedAt'])}"
                         + (f"，由 {service['manager']} 管理" if service["manager"] else "")))
    known = service and service["pid"]
    version = short(service["release"] if known else s["release"])
    if known and service["release"] != s["release"]:
        version += f"（已安装 {short(s['release'])}，重启服务后生效）"
    tasks, execution = s["tasks"], s["execution"]
    rows += [("版本", version), ("数据", s["catalog"]),
             ("任务", f"{tasks['open']} 个未完成，共 {tasks['total']} 个" + (f"，{tasks['unreadable']} 个读不了" if tasks["unreadable"] else ""))]
    if "error" in execution:
        rows.append(("执行入口", "读不了：" + execution["error"]))
    else:
        names = {role: name for role, name in (("chief", "主控"), ("development", "开发"))}
        rows += [("执行入口", "、".join(e["name"] + ("" if e["ready"] else "（不可用）") for e in execution["entries"]) or "没有"),
                 ("默认", "，".join(f"{names[r]} {execution['defaults'].get(r, '未设置')}" for r in names)),
                 ("Magpie", {"ready": f"已连接，{execution['magpie']['models']} 个模型", "unavailable": "连接异常"}.get(execution["magpie"]["state"], "未连接"))]
    peers = s["workspaces"]
    lines = ["读不了工作区列表"] if peers is None else ["没有添加其他工作区。用 hoopoe-core discover 查找"] if not peers else [
        f"{p['label']}（ssh {p['ssh']}）" + (f"已连接，{p['ms']} ms" if p["connected"] else f"连接异常：{p['error']}") for p in peers]
    rows += [("工作区" if i == 0 else "", line) for i, line in enumerate(lines)]
    # CJK characters take two columns; pad by display width.
    return "\n".join(name + " " * (10 - sum(2 if ord(c) > 0x2e80 else 1 for c in name)) + value for name, value in rows)


def _start_file():
    return Path(os.environ.get("HOOPOE_START_FILE") or Path.home() / ".local/state/hoopoe/run/start.url")


def _log_file():
    return _start_file().parent / "core.log"


def logs(lines=40):
    try:
        text = _log_file().read_text(errors="replace")
    except OSError:
        return "没有日志：" + str(_log_file())
    return "\n".join(text.splitlines()[-lines:])


def start(catalog, port):
    from .web_session import private_directory
    service = running(catalog) or _unrecorded(catalog)
    if service:
        return 0, "已经在运行：" + service["origin"]
    file = _start_file()
    private_directory(file.parent)
    try:
        # A service from another data directory or an older release may own this link; never replace a live one.
        link = urlsplit(file.read_text().strip())
        if link.hostname and _answers(f"{link.scheme}://{link.netloc}"):
            return 1, f"另一个 Hoopoe 正在使用 {file}（{link.scheme}://{link.netloc}）。先停掉它，或用 HOOPOE_START_FILE 换一个位置"
    except OSError:
        pass
    log = _log_file()
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600), "ab") as output:
        begin = output.tell()
        child = subprocess.Popen(
            [sys.executable, *(["-I"] if sys.flags.isolated else []), "-m", "chief_time", "serve", "--port", str(port), "--start-file", str(file)],
            stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True, env={**os.environ, "HOOPOE_DETACHED": "1"})
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and child.poll() is None:
        service = running(catalog)
        if service and service["pid"] == child.pid and _answers(service["origin"]):
            return 0, f"已启动：{service['origin']}\n用 hoopoe-core open 打开"
        time.sleep(0.1)
    if child.poll() is None:
        child.terminate()
    with log.open("rb") as f:
        f.seek(begin)
        return 1, "没有启动成功：\n" + f.read().decode(errors="replace").strip()


def stop(catalog):
    service = running(catalog) or _unrecorded(catalog)
    if not service:
        return 0, "没有在运行"
    if service["pid"] is None:
        return 1, "这个服务由较早的版本启动，请在启动它的地方停止：" + service["origin"]
    if service["manager"] != "hoopoe-core":
        return 1, f"这个服务由 {service['manager'] or '启动它的终端'} 管理，请在那里停止（pid {service['pid']}）"
    os.kill(service["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        current = running(catalog)
        if not current or current["pid"] != service["pid"]:
            return 0, "已停止"
        time.sleep(0.1)
    return 1, f"还没有停下来（pid {service['pid']}），稍后用 hoopoe-core status 再看"


STATE = {"found": "已安装 Hoopoe，可以添加", "registered": "已添加", "local": "就是当前这台机器", "uninitialized": "已安装 Hoopoe，还没有初始化，可以添加",
         "missing": "没有找到 Hoopoe", "auth": "不能免密登录", "unreachable": "连接不上", "hostkey": "主机密钥未确认，先 ssh 一次", "unreadable": "Hoopoe 没有正常应答"}


def discover(catalog, add=None):
    """Look for Hoopoe on the hosts in this user's SSH config, or add the one that was named."""
    from .core_bridge import find_core, run
    from .web_api import ApiError
    hosts = [{"ssh": add}] if add else run("ssh-hosts")
    if not isinstance(hosts, list):
        return None
    def look(host):
        try:
            return {**host, **find_core(catalog, host["ssh"], add is not None)}
        except ApiError as exc:
            return {**host, "state": "failed", "error": str(exc)}
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(look, hosts))


def main(catalog, args):
    action = args.action
    if action == "status":
        result = status(catalog)
        print(json.dumps(result, ensure_ascii=False) if args.json else describe(result))
        return 0 if result["answering"] else NOT_RUNNING
    if action == "discover":
        rows = discover(catalog, args.add)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False))
        elif not rows:
            print("读不了 SSH 配置" if rows is None else "SSH 配置里没有可用的主机")
        else:
            for row in rows:
                print(f"{row['ssh']:<28}{STATE.get(row['state']) or row.get('error')}")
            if not args.add and any(r["state"] in ("found", "uninitialized") for r in rows):
                print("\n添加：hoopoe-core discover --add <主机>")
        return 1 if rows is None or args.add and rows[0]["state"] != "registered" else 0
    if action == "logs":
        print(logs())
        return 0
    code, text = stop(catalog) if action in ("stop", "restart") else (0, "")
    if action in ("start", "restart") and code == 0:
        code, text = start(catalog, args.port)
    print(text, file=sys.stderr if code else sys.stdout)
    return code
