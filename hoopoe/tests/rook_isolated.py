"""Start, inspect and stop the isolated real Rook Kanban API used for Chief Time acceptance.

The server is the Rook checkout's own code (rook_real_api.mts) on a disposable rook_test_ MySQL
database. It is not the production Multica host. The real rook-chat script reaches it through a
Node preload that points it at a stand-in address and maps only that to the loopback server.

  python3 rook_isolated.py start --checkout /code/b/rook-chief-kanban-20261209 --user chief1 --user worker1
  python3 rook_isolated.py status
  eval "$(python3 rook_isolated.py env chief1)"   # then run rook-chat directly as chief1
  chief-time rook-account chief1 --script <state script> --node /tmp/chief-rook-isolated/bin/node-chief1
  python3 rook_isolated.py stop [--mysql]

State lives in --state (default /tmp/chief-rook-isolated). The SSO env file of each user holds a
fixture session equal to the username; no real credential is created or read.
"""
import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def mysqld(state, socket):
    if Path(socket).exists():
        return
    data = state / "mysql"
    if not (data / "mysql").exists():
        # The distro mysqld drops to the mysql user; it must reach and own its data directory.
        state.chmod(0o755)
        data.mkdir(parents=True, exist_ok=True)
        data.chmod(0o777)
        subprocess.run(["mysqld", "--initialize-insecure", "--user=root", "--datadir=" + str(data)], check=True)
    run = state / "run"
    run.mkdir(exist_ok=True)
    run.chmod(0o777)
    log = open(state / "mysqld.log", "a")
    p = subprocess.Popen(["mysqld", "--datadir=" + str(data), "--socket=" + socket, "--skip-networking", "--user=root",
                          "--pid-file=" + str(run / "mysqld.pid"), "--mysqlx=OFF", "--log-error=" + str(run / "mysqld.err")],
                         stdout=log, stderr=log, start_new_session=True)
    for _ in range(60):
        if Path(socket).exists():
            return
        time.sleep(1)
    raise SystemExit("mysqld did not create " + socket)


def start(a):
    state = Path(a.state)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    old = state / "state.json"
    if old.exists() and alive(json.loads(old.read_text())["server_pid"]):
        raise SystemExit("already running; see status")
    socket = a.socket or str(state / "run" / "mysqld.sock")
    mysqld(state, socket)
    if not a.database.startswith("rook_test_"):
        raise SystemExit("only a disposable rook_test_ database")
    subprocess.run(["mysql", "-S", socket, "-uroot", "-e", "CREATE DATABASE IF NOT EXISTS `%s`" % a.database], check=True)
    users = a.user or ["chief", "worker", "other"]
    env = {**os.environ, "ROOK_TEST_MYSQL_SOCKET": socket, "ROOK_TEST_MYSQL_DATABASE": a.database}
    log = open(state / "server.log", "a")
    server = subprocess.Popen(["node", "--import", "tsx", str(HERE / "rook_real_api.mts"), *users], cwd=a.checkout, env=env,
                              stdout=subprocess.PIPE, stderr=log, text=True, start_new_session=True)
    ready = json.loads(server.stdout.readline())
    homes, nodes = {}, {}
    real_node = subprocess.run(["sh", "-c", "command -v node"], capture_output=True, text=True).stdout.strip()
    (state / "bin").mkdir(exist_ok=True)
    for user in users:
        home = state / "home" / user
        (home / ".clawsec").mkdir(parents=True, exist_ok=True)
        (home / ".clawsec" / ".env").write_text(f"SSO_USERNAME={user}\nSSO_ACCESS_TOKEN={user}\n")
        homes[user] = str(home)
        # rook-account --node <this>: only the rook-chat process sees the fixture HOME and the loopback preload.
        wrapper = state / "bin" / ("node-" + user)
        wrapper.write_text("#!/bin/sh\nHOME=%s NODE_OPTIONS=--import=%s exec %s \"$@\"\n"
                           % (shlex.quote(str(home)), shlex.quote(Path(ready["preload"]).as_uri()), shlex.quote(real_node)))
        wrapper.chmod(0o755)
        nodes[user] = str(wrapper)
    info = {**ready, "server_pid": server.pid, "socket": socket, "database": a.database,
            "checkout": a.checkout, "script": str(Path(a.checkout) / "skills/rook-chat/scripts/rook-chat.mjs"),
            "users": users, "homes": homes, "nodes": nodes, "started": time.time()}
    old.write_text(json.dumps(info, indent=2))
    print(json.dumps(info, indent=2))


def load(a):
    f = Path(a.state) / "state.json"
    if not f.exists():
        raise SystemExit("not started")
    return json.loads(f.read_text())


def status(a):
    info = load(a)
    probe = None
    if alive(info["server_pid"]):
        probe = subprocess.run(["node", "-e", "fetch(process.argv[1]+'/healthz').then(r=>console.log(r.status)).catch(e=>console.log(String(e)))",
                                info["base"]], capture_output=True, text=True, timeout=20).stdout.strip()
    print(json.dumps({"base": info["base"], "server": alive(info["server_pid"]), "healthz": probe,
                      "mysql_socket": Path(info["socket"]).exists(), "projectId": info["projectId"], "users": info["users"]}, indent=2))


def env(a):
    info = load(a)
    values = {"HOME": info["homes"][a.user], "NODE_OPTIONS": "--import=" + Path(info["preload"]).as_uri(),
              "ROOK_CHAT_SCRIPT": info["script"]}
    print("\n".join("export %s=%s" % (k, shlex.quote(v)) for k, v in values.items()))


def stop(a):
    info = load(a)
    if alive(info["server_pid"]):
        os.kill(info["server_pid"], signal.SIGTERM)
    pidfile = Path(a.state) / "run" / "mysqld.pid"
    if a.mysql and pidfile.exists():
        # Only the mysqld this script started under --state; a reused --socket is left alone.
        os.kill(int(pidfile.read_text()), signal.SIGTERM)
    (Path(a.state) / "state.json").rename(Path(a.state) / ("stopped-%d.json" % time.time()))
    print("stopped")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", default="/tmp/chief-rook-isolated")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("--checkout", required=True)
    p.add_argument("--user", action="append")
    p.add_argument("--socket", help="reuse a running disposable mysqld socket")
    p.add_argument("--database", default="rook_test_chief")
    sub.add_parser("status")
    p = sub.add_parser("env")
    p.add_argument("user")
    p = sub.add_parser("stop")
    p.add_argument("--mysql", action="store_true", help="also stop the mysqld this script started")
    a = ap.parse_args()
    {"start": start, "status": status, "env": env, "stop": stop}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
