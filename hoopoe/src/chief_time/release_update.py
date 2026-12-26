"""`hoopoe-core update`: install a published release beside this one, switch to it, and switch back if it does not serve."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from . import group

RELEASES = "https://github.com/feng-y/agent-stack/releases"
ARCHIVE, INSTALLER = "hoopoe-workbench.tar.gz", "install-hoopoe-workbench.py"
COMMIT, DIGEST = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?")
MAX = 80 * 1024 * 1024


class UpdateError(ValueError):
    pass


def home():
    """releases/<commit>/venv is this program's own prefix."""
    release = Path(sys.prefix).parent
    if not (release / "release-id").is_file() or release.parent.name != "releases":
        raise UpdateError("这不是安装版，不能用 update 升级")
    return release.parent.parent


def current(root):
    try:
        return (root / "current/release-id").read_text().strip()
    except OSError:
        return None


def named(root, commit):
    try:
        version = (root / "releases" / commit / "release-version").read_text().strip() + " "
    except OSError:
        version = ""
    return f"{version}({commit[:8]})" if version else commit[:8]


def _fetch(url, limit):
    try:
        with urllib.request.urlopen(url, timeout=60) as reply:
            data = reply.read(limit + 1)
    except (OSError, urllib.error.URLError) as exc:
        raise UpdateError(f"下载失败：{url}（{exc}）") from exc
    if len(data) > limit:
        raise UpdateError("下载内容过大：" + url)
    return data


def published(version=None):
    """What a release offers. Its files are only used when they match the digests listed here."""
    if version and not VERSION.fullmatch(version):
        raise UpdateError("版本号格式是 v0.2.0")
    base = os.environ.get("HOOPOE_RELEASE_URL") or RELEASES + (f"/download/{version}" if version else "/latest/download")
    try:
        found = json.loads(_fetch(base + "/release.json", 65536))
        ok = (VERSION.fullmatch(found["version"]) and COMMIT.fullmatch(found["commit"])
              and all(DIGEST.fullmatch(found["files"][name]) for name in (ARCHIVE, INSTALLER)))
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, UpdateError):
            raise
        ok = False
    if not ok:
        raise UpdateError("发布信息格式不对：" + base)
    return {**found, "base": base}


def _install(root, release):
    if (root / "releases" / release["commit"] / "release-id").is_file():
        return
    with tempfile.TemporaryDirectory(prefix=".update-", dir=root) as folder:
        for name in (ARCHIVE, INSTALLER):
            data = _fetch(f"{release['base']}/{name}", MAX)
            if hashlib.sha256(data).hexdigest() != release["files"][name]:
                raise UpdateError("校验值不符，没有安装：" + name)
            (Path(folder) / name).write_bytes(data)
        node = os.environ.get("CHIEF_SUPERAGENT_NODE") or "node"
        # The base interpreter: a virtual environment built from this release's own would depend on it.
        done = subprocess.run([getattr(sys, "_base_executable", sys.executable), "-I", str(Path(folder) / INSTALLER), "--home", str(root), "install",
                               str(Path(folder) / ARCHIVE), "--sha256", release["files"][ARCHIVE], "--node", node],
                              capture_output=True, text=True, timeout=300)
        if done.returncode:
            raise UpdateError("安装失败：" + (done.stderr or done.stdout).strip()[-600:])


def _core(root, commit):
    return root / "releases" / commit / "bin/hoopoe-core"


def _unreadable(root, commit):
    """Ask that release itself how many tasks it cannot open."""
    try:
        done = subprocess.run([_core(root, commit), "status", "--json"], capture_output=True, text=True, timeout=60)
        return json.loads(done.stdout)["tasks"]["unreadable"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None


def _switch(root, commit):
    with tempfile.TemporaryDirectory(prefix=".switch-", dir=root) as folder:
        pending = Path(folder) / "current"
        pending.symlink_to(Path("releases") / commit, target_is_directory=True)
        os.replace(pending, root / "current")


def _restart(catalog, root, commit, service):
    """Restart through whoever runs it, then wait until that release serves the page. Returns what went wrong, if anything."""
    from .service import answers, running
    if service["manager"] == "hoopoe-core":
        port = service["origin"].rsplit(":", 1)[1]
        for command in (["stop"], ["start", "--port", port]):
            done = subprocess.run([_core(root, commit), *command], capture_output=True, text=True, timeout=60, env={**os.environ, **(service.get("env") or {})})
            if done.returncode:
                return (done.stderr or done.stdout).strip()
    else:
        live = running(catalog)
        if live:  # its manager starts it again, from the `current` link
            os.kill(live["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 40
    seen = None
    while time.monotonic() < deadline:
        seen = running(catalog)
        if seen and seen["release"] == commit and answers(seen["origin"]):
            return None
        time.sleep(0.2)
    if seen and seen["release"] != commit:
        return f"{service['manager']} 启动的仍是 {(seen['release'] or '未知版本')[:8]}。请把它的启动命令改成 {root / 'current/bin/hoopoe-core'}"
    return "新版本没有启动成功，用 hoopoe-core logs 查看原因"


def ask(question):
    """Only a person who typed yes has agreed. A program says so with --yes."""
    if not sys.stdin.isatty():
        raise UpdateError(question + "\n没有终端可以确认，没有更新。确定要更新就加 --yes")
    try:
        return input(question + "继续吗？[y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def change(catalog, *, version=None, rollback=False, check=False, say=print, agree=ask):
    from .service import _unrecorded, running
    root = home()
    with open(root / ".update.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateError("另一个更新正在进行") from None
        active = current(root)
        for key, value in list(os.environ.items()):  # what this release set for itself is not for the one that starts next
            if value.startswith(str(root / "releases") + "/") and ":" not in value:
                del os.environ[key]
        if rollback:
            try:
                target = (root / "previous").read_text().strip()
            except OSError:
                raise UpdateError("没有可以退回的版本") from None
            if not COMMIT.fullmatch(target) or not _core(root, target).is_file():
                raise UpdateError("上一个版本已经不在这台机器上")
        else:
            release = published(version)
            target = release["commit"]
            if target == active:
                say(f"已经是最新：{release['version']} ({target[:8]})")
                return 0
            if check:
                say(f"有新版本：{release['version']} ({target[:8]})，当前 {named(root, active) if active else '未启用'}\n升级：hoopoe-core update")
                return 0
        service = running(catalog) or _unrecorded(catalog)
        if service and service["manager"] is None:
            raise UpdateError(f"服务不是由 hoopoe-core 启动的，不能替你重启。先停掉它，再更新：{service['origin']}")
        if service and service["manager"] == "hoopoe-core" and group.agent_shell():
            raise UpdateError("在 hc 终端或 native Worker 里不能重新启动服务。请在普通终端里更新")
        verb, to = ("退回", named(root, target)) if rollback else ("更新", f"{release['version']} ({target[:8]})")
        if not agree((f"从 {named(root, active)} {verb}到 {to}" if active else f"启用 {to}") + ("，会重启服务。" if service else "。")):
            say("没有更新" if not rollback else "没有退回")
            return 0
        if not rollback:
            say(f"正在安装 {release['version']}…")
            _install(root, release)
        before, after = _unreadable(root, active) if active else 0, _unreadable(root, target)
        if after is None:
            raise UpdateError(f"{named(root, target)} 不能检查现有任务，没有切换")
        if after > (before or 0):
            raise UpdateError(f"{named(root, target)} 读不了 {after} 个现有任务，没有切换")
        _switch(root, target)
        problem = _restart(catalog, root, target, service) if service else None
        if problem:
            if active:
                _switch(root, active)
                undone = _restart(catalog, root, active, service)
                raise UpdateError(problem + ("\n已退回 " + named(root, active) if not undone else "\n退回后仍未恢复：" + undone))
            raise UpdateError(problem)
        if active:
            (root / "previous").write_text(active + "\n")
        say(f"现在是 {named(root, target)}" + ("，服务已重启" if service else "，服务没有在运行")
            + (f"\n退回：hoopoe-core update --rollback" if active else ""))
        if os.environ.get("HOOPOE_NATIVE_RUNTIME_SOCKET"):
            say("原生 Runtime 服务没有重启，它空闲时再重启即可")
        return 0
