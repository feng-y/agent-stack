"""Two devices behind separate NATs reach a gateway only by dialing out.

Needs no privileges on the host: the script re-executes itself in a new user +
network + mount namespace, where it owns CAP_NET_ADMIN, and builds:

    pub (gateway 198.51.100.10, MCP client) ─┬─ 10.200.1.0/24 ─ nat-a ─ 192.168.50.0/24 ─ dev-a
                                             └─ 10.200.2.0/24 ─ nat-b ─ 192.168.50.0/24 ─ dev-b

Both devices use the same private address (192.168.50.2) and the same runtime
port. Each NAT masquerades outbound traffic and drops new inbound connections.
Checks: pub cannot reach a device; both devices come online through their NAT
address; routing goes by device id; a NAT rebind (nat-a changes its public
address) drops the relay, which reconnects from the new address, and a process
started before the rebind is still readable.

Run: python3 rdr/validation/e2e/nat_netns.py   (from the repo root; prints a JSON summary)
"""

from __future__ import annotations

import asyncio
import faulthandler
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # rdr/
NS = "/run/netns"
GATEWAY_IP = "198.51.100.10"


def sh(*argv: str, ns: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    prefix = ["nsenter", f"--net={NS}/{ns}"] if ns else []
    return subprocess.run([*prefix, *argv], check=check, capture_output=True, text=True)


def topology() -> None:
    sh("mount", "-t", "tmpfs", "none", "/run")
    os.makedirs(NS)
    sh("ip", "link", "set", "lo", "up")
    sh("ip", "addr", "add", f"{GATEWAY_IP}/32", "dev", "lo")
    for i, side in ((1, "a"), (2, "b")):
        nat, dev = f"nat-{side}", f"dev-{side}"
        for name in (nat, dev):
            sh("ip", "netns", "add", name)
            sh("ip", "link", "set", "lo", "up", ns=name)
        # pub <-> nat: the "internet" side
        sh("ip", "link", "add", f"p{side}", "type", "veth", "peer", "name", f"w{side}")
        sh("ip", "link", "set", f"w{side}", "netns", nat)
        sh("ip", "addr", "add", f"10.200.{i}.1/24", "dev", f"p{side}")
        sh("ip", "link", "set", f"p{side}", "up")
        sh("ip", "addr", "add", f"10.200.{i}.2/24", "dev", f"w{side}", ns=nat)
        sh("ip", "link", "set", f"w{side}", "up", ns=nat)
        sh("ip", "route", "add", "default", "via", f"10.200.{i}.1", ns=nat)
        # nat <-> dev: the private LAN, identical on both sides
        sh("ip", "link", "add", f"l{side}", "type", "veth", "peer", "name", "eth0", ns=nat)
        sh("ip", "link", "set", "eth0", "netns", dev, ns=nat)
        sh("ip", "addr", "add", "192.168.50.1/24", "dev", f"l{side}", ns=nat)
        sh("ip", "link", "set", f"l{side}", "up", ns=nat)
        sh("ip", "addr", "add", "192.168.50.2/24", "dev", "eth0", ns=dev)
        sh("ip", "link", "set", "eth0", "up", ns=dev)
        sh("ip", "route", "add", "default", "via", "192.168.50.1", ns=dev)
        def nft(*args: str) -> None:
            sh("nft", *args, ns=nat)

        nft("add", "table", "ip", "nat")
        nft("add", "chain", "ip", "nat", "post", "{", "type", "nat", "hook", "postrouting", "priority", "100;", "}")
        nft("add", "rule", "ip", "nat", "post", "oifname", f"w{side}", "masquerade")
        nft("add", "table", "ip", "filter")
        nft("add", "chain", "ip", "filter", "fwdchain", "{", "type", "filter", "hook", "forward", "priority", "0;",
            "policy", "drop;", "}")
        nft("add", "rule", "ip", "filter", "fwdchain", "ct", "state", "established,related", "accept")
        nft("add", "rule", "ip", "filter", "fwdchain", "iifname", f"l{side}", "accept")


def env(**extra: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in ("RDR_TOKEN", "RDR_DEVICE_TOKEN")}
    return {**base, "PYTHONPATH": str(ROOT / "src"), **extra}


class Run:
    def __init__(self, workdir: Path) -> None:
        self.dir = workdir
        self.procs: list[subprocess.Popen] = []

    def spawn(self, name: str, argv: list[str], ns: str | None = None, **extra: str) -> subprocess.Popen:
        prefix = ["nsenter", f"--net={NS}/{ns}"] if ns else []
        with open(self.dir / f"{name}.log", "ab") as log:
            proc = subprocess.Popen([*prefix, sys.executable, *argv], stdout=subprocess.PIPE, stderr=log,
                                    env=env(**extra))
        self.procs.append(proc)
        return proc

    def log(self, name: str) -> str:
        return (self.dir / f"{name}.log").read_text(errors="replace")


async def scenario(run: Run) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    d = run.dir
    cert, key = d / "cert.pem", d / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=gw",
                    "-addext", f"subjectAltName=IP:{GATEWAY_IP}", "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    registry = d / "devices.json"
    tokens = {}
    for side in "ab":
        tokens[side] = subprocess.run(
            [sys.executable, "-m", "rdr.gateway", "device", "--registry", str(registry), "add", side],
            check=True, capture_output=True, text=True, env=env()).stdout.strip()

    for side in "ab":  # same address, same port, separate networks
        (d / f"access-{side}.json").write_text(json.dumps({"tokens": [f"runtime-{side}"]}))
        run.spawn(f"runtime-{side}", ["-m", "rdr.server", "--host", "127.0.0.1", "--port", "19090",
                                      "--access-config", str(d / f"access-{side}.json"),
                                      "--global-access-config", str(d / "absent.json")],
                  ns=f"dev-{side}", RDR_E2E_SIDE=side).stdout.readline()
    gateway = run.spawn("gateway", ["-m", "rdr.gateway", "serve", "--registry", str(registry),
                                    "--agent-listen", f"{GATEWAY_IP}:7443", "--tls-cert", str(cert),
                                    "--tls-key", str(key), "--http-listen", "127.0.0.1:0", "--no-auth",
                                    "--heartbeat", "0.5"])
    mcp_url = json.loads(gateway.stdout.readline())["mcp"]
    for side in "ab":
        run.spawn(f"relay-{side}", ["-m", "rdr.relay", "--gateway", f"{GATEWAY_IP}:7443", "--ca", str(cert),
                                    "--device", side, "--runtime", "127.0.0.1:19090", "--max-backoff", "1"],
                  ns=f"dev-{side}", RDR_DEVICE_TOKEN=tokens[side], RDR_TOKEN=f"runtime-{side}")

    # The gateway side has no route into either private network.
    probe = subprocess.run([sys.executable, "-c",
                            "import socket; socket.create_connection(('192.168.50.2', 19090), timeout=2)"],
                           capture_output=True, text=True)
    result: dict = {"pub_to_device_connect": probe.stderr.strip().splitlines()[-1]}

    async def call(session, tool, **args):
        reply = await session.call_tool(tool, args)
        if reply.isError:
            raise AssertionError(f"{tool}: {reply.content[0].text}")
        return json.loads(reply.content[0].text)

    async def until(session, predicate, timeout=20.0):
        deadline = time.monotonic() + timeout
        while True:
            devices = {x["device"]: x for x in (await call(session, "list_devices"))["devices"]}
            if predicate(devices):
                return devices
            if time.monotonic() > deadline:
                raise AssertionError(f"not reached: {devices}")
            await asyncio.sleep(0.2)

    async def output(session, side, execution_id):
        text, cursor = "", 0
        while True:
            page = await call(session, "read_process_output", device=side, execution_id=execution_id,
                              cursor=cursor, wait_seconds=5)
            text, cursor = text + page["text"], page["next"]
            if page["eof"]:
                return text

    def peers() -> list[str]:
        return re.findall(r'"device": "(\w)".*?"peer": "\(\'([\d.]+)\'', run.log("gateway"))

    async with streamablehttp_client(mcp_url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await until(session, lambda x: x["a"]["ready"] and x["b"]["ready"])
            for side in "ab":
                await call(session, "start_process", device=side, execution_id="who", wait_seconds=0,
                           command="echo $RDR_E2E_SIDE $(ip -4 -o addr show eth0 | awk '{print $4}')")
                result[f"device_{side}_says"] = (await asyncio.wait_for(output(session, side, "who"), 20)).strip()
            result["online_peers"] = sorted(set(peers()))

            # NAT rebind: nat-a takes a new public address; masquerade drops its old flows.
            await call(session, "start_process", device="a", execution_id="across", wait_seconds=0,
                       command="echo before; sleep 3; echo after")
            sh("ip", "addr", "del", "10.200.1.2/24", "dev", "wa", ns="nat-a")
            sh("ip", "addr", "add", "10.200.1.3/24", "dev", "wa", ns="nat-a")
            sh("ip", "route", "add", "default", "via", "10.200.1.1", ns="nat-a")
            for _ in range(100):
                devices = {x["device"]: x for x in (await asyncio.wait_for(call(session, "list_devices"), 10))["devices"]}
                if devices["a"]["relay_sessions"] >= 2 and devices["a"]["ready"]:
                    break
                await asyncio.sleep(0.5)
            else:
                raise AssertionError("no reconnect")
            result["after_rebind_peers"] = sorted(set(peers()))
            try:
                result["process_across_rebind"] = await asyncio.wait_for(output(session, "a", "across"), 30)
            except asyncio.TimeoutError:
                print("--- gateway log tail ---\n" + run.log("gateway")[-3000:], flush=True)
                print("--- relay-a log tail ---\n" + run.log("relay-a")[-1500:], flush=True)
                raise
            devices = await until(session, lambda x: x["b"]["ready"])
            result["relay_sessions"] = {s: devices[s]["relay_sessions"] for s in "ab"}
    return result


def main() -> None:
    if os.environ.get("RDR_NAT_INNER") != "1":
        os.execvp("unshare", ["unshare", "-Urnm", "--propagation", "private", "env", "RDR_NAT_INNER=1",
                              sys.executable, *sys.argv])
    faulthandler.dump_traceback_later(90, exit=True)
    topology()
    with tempfile.TemporaryDirectory(prefix="rdr-nat-") as tmp:
        run = Run(Path(tmp))
        try:
            result = asyncio.run(asyncio.wait_for(scenario(run), 120))
        except BaseException:
            for name in ("gateway", "relay-a", "relay-b", "runtime-a", "runtime-b"):
                if (Path(tmp) / f"{name}.log").exists():
                    print(f"--- {name}.log ---\n{run.log(name)[-1500:]}", flush=True)
            raise
        finally:
            for proc in run.procs:
                proc.kill()
                proc.wait()
            logs = "".join(run.log(p) for p in ("gateway", "relay-a", "relay-b") if (Path(tmp) / f"{p}.log").exists())
        print(json.dumps(result, indent=2))
        assert "No route" in result["pub_to_device_connect"] or "unreachable" in result["pub_to_device_connect"]
        assert result["device_a_says"] == "a 192.168.50.2/24" and result["device_b_says"] == "b 192.168.50.2/24"
        assert ["a", "10.200.1.2"] in [list(p) for p in result["online_peers"]]
        assert ["b", "10.200.2.2"] in [list(p) for p in result["online_peers"]]
        assert ["a", "10.200.1.3"] in [list(p) for p in result["after_rebind_peers"]]
        assert result["process_across_rebind"] == "before\nafter\n"
        assert result["relay_sessions"]["b"] == 1
        assert "runtime-a" not in logs and "runtime-b" not in logs and "RDR_DEVICE" not in logs
        print("nat e2e ok")


if __name__ == "__main__":
    main()
