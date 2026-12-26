"""Run the service at login through the machine's own service manager: launchd on macOS, systemd on Linux."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

LABEL = "dev.hoopoe.core"
UNIT = "hoopoe.service"
KEPT = ("PATH", "CHIEF_TIME_CATALOG", "CHIEF_HOME", "HOOPOE_PEERS", "HOOPOE_START_FILE", "HOOPOE_NATIVE_RUNTIME_SOCKET", "CHIEF_HC", "CODEX_HOME",
        "CHIEF_SUPERAGENT_RUNTIME")


def path():
    return (Path.home() / "Library/LaunchAgents" / (LABEL + ".plist") if sys.platform == "darwin"
            else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / UNIT)


def enabled():
    return path().is_file()


def _run(*argv, check=True):
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    if check and done.returncode:
        raise ValueError(f"{argv[0]} 失败：{(done.stderr or done.stdout).strip()}")
    return done.returncode == 0


def available():
    return sys.platform == "darwin" or _systemd()


def _systemd():
    try:
        return _run("systemctl", "--user", "show-environment", check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _definition(program, port, start_file, log):
    argv = [str(program), "serve", "--port", str(port), "--start-file", str(start_file)]
    if sys.platform == "darwin":
        env = {**{k: os.environ[k] for k in KEPT if os.environ.get(k)}, "HOOPOE_MANAGER": "launchd"}
        return plistlib.dumps({"Label": LABEL, "ProgramArguments": argv, "EnvironmentVariables": env, "RunAtLoad": True, "KeepAlive": True,
                               "ThrottleInterval": 5, "Umask": 0o077, "StandardOutPath": str(log), "StandardErrorPath": str(log)})
    def quote(text):  # systemd expands % everywhere and $ in ExecStart
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    env = {**{k: os.environ[k] for k in KEPT if os.environ.get(k)}, "HOOPOE_MANAGER": "systemd"}
    return "\n".join(["[Unit]", "Description=Hoopoe", "StartLimitIntervalSec=0", "", "[Service]", "ExecStart=" + " ".join(quote(a).replace("$", "$$") for a in argv),
                      *("Environment=" + quote(f"{k}={v}") for k, v in env.items()), "Restart=always", "RestartSec=2", "UMask=0077",
                      "KillMode=process",  # its children end with its pipe; a check or a send that runs is finished
                      f"StandardOutput=append:{log}", f"StandardError=append:{log}", "", "[Install]", "WantedBy=default.target", ""]).encode()


def write(program, port, start_file, log):
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name("." + target.name + ".new")
    pending.write_bytes(_definition(program, port, start_file, log))
    os.replace(pending, target)


def load():
    if sys.platform == "darwin":
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{LABEL}", check=False)
        _run("launchctl", "enable", f"{domain}/{LABEL}")
        _run("launchctl", "bootstrap", domain, str(path()))
    else:
        _run("systemctl", "--user", "daemon-reload")
        _run("systemctl", "--user", "reset-failed", UNIT, check=False)  # a person asked: earlier starts do not count against this one
        _run("systemctl", "--user", "enable", "--now", UNIT)


def unload():
    """Stop it now. The definition stays, so it runs again at the next login."""
    if sys.platform == "darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}", check=False)
    else:
        _run("systemctl", "--user", "stop", UNIT)


def remove():
    unload()
    if sys.platform != "darwin":
        _run("systemctl", "--user", "disable", UNIT, check=False)
    path().unlink()
