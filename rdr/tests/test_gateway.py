"""Remote access over the gateway, all with real processes on loopback.

Two `rdr-server` runtimes stand in for two devices. Each has an `rdr-relay`
agent that dials the `rdr-gateway` TLS listener. A local OIDC issuer serves
discovery and a JWKS; the official MCP streamable HTTP client calls the
gateway with JWTs it signs. Nothing here mocks the gateway, the relay or the
runtime.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import rdr
from rdr.client import RDRClient

from agent_scenario import run_agent_scenario

try:
    import httpx
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
except ImportError:  # optional extra
    ClientSession = None

# Children import the same rdr as this process: src in a dev run, site-packages in build.sh.
PACKAGE = Path(rdr.__file__).resolve().parent
PACKAGE_ROOT = str(PACKAGE.parent)
AUDIENCE = "rdr-gateway-test"
RUNTIME_TOKEN = {"a": "runtime-secret-a", "b": "runtime-secret-b", "slow": "runtime-secret-slow"}


class Issuer:
    """Minimal OIDC issuer: discovery + JWKS over HTTP on loopback, RS256 signing."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update(kid="test-key", use="sig", alg="RS256")
        issuer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/.well-known/openid-configuration":
                    body = {"issuer": issuer.url, "jwks_uri": f"{issuer.url}/jwks", **issuer.metadata()}
                elif self.path == "/jwks":
                    body = {"keys": [jwk]}
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802
                from urllib.parse import parse_qs

                form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                status, body = issuer.post(self.path, {key: values[0] for key, values in form.items()})
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def metadata(self) -> dict:
        return {}

    def post(self, path: str, form: dict) -> tuple[int, dict]:
        return 404, {}

    def token(self, scope: str, *, audience: str = AUDIENCE, ttl: int = 600, key=None,
              typ: str = "JWT", **extra) -> str:
        now = int(time.time())
        claims = {"iss": self.url, "sub": "agent-1", "aud": audience, "iat": now, "exp": now + ttl,
                  "scope": scope, "azp": "test-client", **extra}
        return jwt.encode(claims, key or self.key, algorithm="RS256", headers={"kid": "test-key", "typ": typ})

    def close(self) -> None:
        self.http.shutdown()


@unittest.skipIf(ClientSession is None, "optional MCP dependency not installed")
class GatewayFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.procs: dict[str, subprocess.Popen] = {}
        self.cert, self.key = self.dir / "cert.pem", self.dir / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
             "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
             "-keyout", str(self.key), "-out", str(self.cert)],
            check=True, capture_output=True,
        )
        self.issuer = Issuer()
        self.registry = self.dir / "devices.json"
        self.device_token = {name: self.device_cli("add", name, "--alias", f"lab-{name}").strip()
                             for name in ("a", "b")}
        self.runtime_port = {name: self.start_runtime(name) for name in ("a", "b")}
        self.agent_port, self.mcp_url = self.start_gateway()
        for name in ("a", "b"):
            self.start_agent(name)

    async def asyncTearDown(self) -> None:
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.issuer.close()
        self.tmp.cleanup()

    # -- process plumbing ------------------------------------------------------

    def env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in ("RDR_TOKEN", "RDR_DEVICE_TOKEN")}
        return {**env, "PYTHONPATH": PACKAGE_ROOT, **extra}

    def device_cli(self, *args: str) -> str:
        return subprocess.run(
            [sys.executable, "-m", "rdr.gateway", "device", "--registry", str(self.registry), *args],
            check=True, capture_output=True, text=True, env=self.env(),
        ).stdout

    def spawn(self, name: str, argv: list[str], env: dict[str, str]) -> subprocess.Popen:
        log = open(self.dir / f"{name}.log", "ab")
        proc = subprocess.Popen([sys.executable, *argv], stdout=subprocess.PIPE, stderr=log, env=env)
        log.close()
        self.procs[name] = proc
        return proc

    def first_line(self, proc: subprocess.Popen) -> str:
        line = proc.stdout.readline().decode()
        if not line:
            raise AssertionError(f"process exited early: {proc.wait()}")
        return line

    def start_runtime(self, name: str, port: int = 0) -> int:
        config = self.dir / f"access-{name}.json"
        config.write_text(json.dumps({"tokens": [RUNTIME_TOKEN[name]]}))
        proc = self.spawn(
            f"runtime-{name}",
            ["-m", "rdr.server", "--host", "127.0.0.1", "--port", str(port), "--access-config", str(config),
             "--global-access-config", str(self.dir / "absent.json")],
            self.env(),
        )
        return int(re.search(r"', (\d+)\)", self.first_line(proc)).group(1))

    def gateway_auth(self) -> list[str]:
        return ["--oidc-issuer", self.issuer.url, "--audience", AUDIENCE]

    def start_gateway(self, agent_port: int = 0, http_port: int = 0, *options: str) -> tuple[int, str]:
        proc = self.spawn(
            "gateway",
            ["-m", "rdr.gateway", "serve", "--registry", str(self.registry),
             "--agent-listen", f"127.0.0.1:{agent_port}", "--tls-cert", str(self.cert), "--tls-key", str(self.key),
             "--http-listen", f"127.0.0.1:{http_port}", *self.gateway_auth(),
             "--heartbeat", "0.5", "--registry-poll", "0.2", *options],
            self.env(),
        )
        ready = json.loads(self.first_line(proc))
        return int(ready["agent"].rsplit(":", 1)[1]), ready["mcp"]

    def start_agent(self, name: str, token: str | None = None, runtime_port: int | None = None) -> subprocess.Popen:
        return self.spawn(
            f"agent-{name}",
            ["-m", "rdr.relay", "--gateway", f"127.0.0.1:{self.agent_port}", "--ca", str(self.cert),
             "--device", name, "--runtime", f"127.0.0.1:{runtime_port or self.runtime_port[name]}",
             # Slower than the gateway's 0.5 s: the agent must adopt the announced heartbeat.
             "--heartbeat", "30", "--max-backoff", "1"],
            self.env(RDR_DEVICE_TOKEN=token or self.device_token[name], RDR_TOKEN=RUNTIME_TOKEN[name]),
        )

    def stop(self, name: str, sig: int = signal.SIGTERM) -> None:
        proc = self.procs[name]
        proc.send_signal(sig)
        proc.wait(10)

    async def exit_code(self, name: str, timeout: float = 10) -> int:
        deadline = time.monotonic() + timeout
        while self.procs[name].poll() is None:
            if time.monotonic() > deadline:
                raise AssertionError(f"{name} still running")
            await asyncio.sleep(0.1)
        return self.procs[name].returncode

    # -- MCP plumbing -------------------------------------------------------------

    @asynccontextmanager
    async def session(self, scope: str = "rdr:device:*"):
        headers = {"Authorization": f"Bearer {self.issuer.token(scope)}"}
        async with streamablehttp_client(self.mcp_url, headers=headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    async def call(self, session, tool: str, **args):
        result = await session.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        if result.isError:
            raise AssertionError(f"{tool} failed: {text}")
        return json.loads(text)

    async def call_error(self, session, tool: str, **args) -> str:
        result = await session.call_tool(tool, args)
        self.assertTrue(result.isError, f"{tool} unexpectedly succeeded")
        return result.content[0].text

    async def devices(self, session) -> dict[str, dict]:
        return {d["device"]: d for d in (await self.call(session, "list_devices"))["devices"]}

    async def until(self, session, predicate, timeout: float = 15) -> dict[str, dict]:
        deadline = time.monotonic() + timeout
        while True:
            devices = await self.devices(session)
            if predicate(devices):
                return devices
            if time.monotonic() > deadline:
                raise AssertionError(f"condition not reached: {devices}")
            await asyncio.sleep(0.2)

    async def read_all(self, session, device: str, execution_id: str) -> str:
        output = await self.call(session, "read_process_output", device=device, execution_id=execution_id,
                                 wait_seconds=5)
        text = output["text"]
        while not output["eof"]:
            output = await self.call(session, "read_process_output", device=device, execution_id=execution_id,
                                     cursor=output["next"], wait_seconds=5)
            text += output["text"]
        return text

class GatewayTest(GatewayFixture):
    async def test_agent_scenario_after_relay_reconnect(self) -> None:
        async def ready() -> None:
            async with self.session("rdr:device:a") as session:
                await self.until(session, lambda devices: devices["a"]["ready"])

        async def reconnect() -> None:
            self.stop("agent-a", signal.SIGKILL)
            async with self.session("rdr:device:a") as session:
                await self.until(session, lambda devices: not devices["a"]["online"])
            self.start_agent("a")
            await ready()

        await ready()
        await run_agent_scenario(lambda: self.session("rdr:device:a"), self.dir / "agent fixture", "a", reconnect)

    async def test_read_image_through_relay(self) -> None:
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAQAAAADAQAAAACcj5NrAAAABGdBTUEAALGPC/xhBQAAACBjSFJN"
            "AAB6JgAAgIQAAPoAAACA6AAAdTAAAOpgAAA6mAAAF3CculE8AAAAAmJLR0QAAd2KE6QAAAAHdElN"
            "RQfqDAsPOwPHHQH7AAAADElEQVQI12P4wACEAAh2AtHUhx4MAAAAJXRFWHRkYXRlOmNyZWF0ZQAy"
            "MDI2LTEyLTExVDE1OjU5OjAzKzAwOjAwevqUZwAAACV0RVh0ZGF0ZTptb2RpZnkAMjAyNi0xMi0x"
            "MVQxNTo1OTowMyswMDowMAunLNsAAAAASUVORK5CYII="
        )
        local = self.dir / "relay-shot.png"
        local.write_bytes(png)
        direct = RDRClient("127.0.0.1", self.runtime_port["a"], RUNTIME_TOKEN["a"])
        await direct.connect()
        try:
            await direct.upload(local, str(local))
        finally:
            await direct.close()
        async with self.session("rdr:device:a") as mcp:
            await self.until(mcp, lambda devices: devices["a"]["ready"])
            reply = await mcp.call_tool("read_image", {"device": "a", "path": str(local)})
            self.assertFalse(reply.isError, reply)
            image, detail = reply.content
            self.assertEqual((image.type, image.mimeType), ("image", "image/png"))
            self.assertEqual(base64.b64decode(image.data), png)
            self.assertEqual(json.loads(detail.text)["bytes"], len(png))

    async def test_two_devices_isolation_readiness_reconnect_and_revocation(self) -> None:
        ready = lambda d: d["a"]["ready"] and d["b"]["ready"]  # noqa: E731
        marker = self.dir / "late-side-effect"
        async with self.session() as mcp:
            devices = await self.until(mcp, ready)
            self.assertEqual((await self.call(mcp, "get_config"))["rdr_package"], str(PACKAGE))
            self.assertEqual((devices["a"]["alias"], devices["b"]["alias"]), ("lab-a", "lab-b"))
            self.assertNotEqual(devices["a"]["epoch"], devices["b"]["epoch"])
            # Links stay up past three gateway heartbeats (1.5 s) though agents ask for 30 s.
            await asyncio.sleep(2)
            devices = await self.devices(mcp)
            self.assertEqual((devices["a"]["relay_sessions"], devices["b"]["relay_sessions"]), (1, 1))

            # Routing isolation: a process started on a exists only on a.
            await self.call(mcp, "start_process", device="a", command="echo from-a", execution_id="iso",
                            wait_seconds=0)
            self.assertEqual(await self.read_all(mcp, "a", "iso"), "from-a\n")
            self.assertIn("[not_found]", await self.call_error(mcp, "get_process", device="b", execution_id="iso"))
            self.assertNotIn("iso", [p["execution_id"] for p in
                                     (await self.call(mcp, "list_processes", device="b"))["processes"]])

            # Bulk bytes through the relay: atomic upload in, helper read out.
            blob = self.dir / "blob.txt"
            content = "".join(f"line {i:06d}\n" for i in range(25_000))
            await self.call(mcp, "write_file", device="b", path=str(blob), content=content)
            self.assertEqual((await self.call(mcp, "read_file", device="b", path=str(blob)))["text"], content)

            # Presence vs readiness: b's relay stays up while its runtime is down.
            self.stop("runtime-b")
            devices = await self.until(mcp, lambda d: d["b"]["online"] and not d["b"]["ready"])
            self.assertIn("[offline]", await self.call_error(mcp, "list_processes", device="b"))
            self.runtime_port["b"] = self.start_runtime("b", self.runtime_port["b"])
            await self.until(mcp, ready)
            self.assertEqual((await self.call(mcp, "list_processes", device="b"))["processes"], [])
            self.assertEqual((await self.devices(mcp))["b"]["channels"], 1)  # the dead channel is not counted

            # Relay loss: offline, then automatic reconnect after the agent restarts.
            self.stop("agent-a", signal.SIGKILL)
            await self.until(mcp, lambda d: not d["a"]["online"])
            self.assertIn("[offline]", await self.call_error(mcp, "list_processes", device="a"))
            self.start_agent("a")
            await self.until(mcp, ready)
            self.assertEqual(await self.read_all(mcp, "a", "iso"), "from-a\n")

            # Ambiguous start before a gateway restart.
            command = f"echo started >> {marker}; sleep 1; echo late; exit 7"
            await self.call(mcp, "start_process", device="a", command=command, execution_id="late",
                            wait_seconds=0)

        # Gateway restart: agents reconnect on their own; the late result is still on the device.
        self.stop("gateway")
        self.agent_port, self.mcp_url = self.start_gateway(self.agent_port, urlparse(self.mcp_url).port)
        async with self.session() as mcp:
            await self.until(mcp, ready)
            again = await self.call(mcp, "start_process", device="a", command=command, execution_id="late",
                                    wait_seconds=0)
            self.assertEqual(again["process"]["execution_id"], "late")
            self.assertTrue((await self.read_all(mcp, "a", "late")).endswith("late\n"))
            record = (await self.call(mcp, "get_process", device="a", execution_id="late"))["process"]
            self.assertEqual((record["state"], record["exit_code"]), ("exited", 7))
            self.assertEqual(marker.read_text(), "started\n")  # retry with the same id: one side effect

            # Device revocation closes the relay and refuses reconnects.
            self.device_cli("revoke", "b")
            self.assertEqual(await self.exit_code("agent-b"), 3)
            devices = await self.until(mcp, lambda d: d["b"]["revoked"] and not d["b"]["online"])
            self.assertIn("[denied]", await self.call_error(mcp, "list_processes", device="b"))
            self.start_agent("b")
            self.assertEqual(await self.exit_code("agent-b"), 3)
            self.assertTrue(devices["a"]["ready"])
            stats = await self.call(mcp, "get_usage_stats")
            self.assertGreaterEqual(stats["calls"]["list_devices"], 1)

        # Scope isolation: a token for device a cannot see or use device b.
        async with self.session("rdr:device:a") as mcp:
            self.assertEqual(list(await self.devices(mcp)), ["a"])
            self.assertIn("[denied]", await self.call_error(mcp, "list_processes", device="b"))
            self.assertEqual((await self.call(mcp, "get_config"))["devices"], ["a"])

        logs = "".join(p.read_text(errors="replace") for p in self.dir.glob("*.log"))
        self.assertIn("gateway.device_revoked", logs)
        for secret in (*self.device_token.values(), *RUNTIME_TOKEN.values()):
            self.assertNotIn(secret, logs)

    async def test_transport_and_token_checks(self) -> None:
        async with httpx.AsyncClient() as http:
            body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            headers = {"Accept": "application/json, text/event-stream"}
            missing = await http.post(self.mcp_url, json=body, headers=headers)
            self.assertEqual(missing.status_code, 401)
            self.assertIn("resource_metadata", missing.headers.get("www-authenticate", ""))
            other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            for bad in (
                self.issuer.token("rdr:device:*", audience="someone-else"),
                self.issuer.token("rdr:device:*", ttl=-120),
                self.issuer.token("rdr:device:*", key=other_key),
            ):
                response = await http.post(self.mcp_url, json=body,
                                           headers={**headers, "Authorization": f"Bearer {bad}"})
                self.assertEqual(response.status_code, 401)

        # The agent listener speaks TLS only; a plaintext hello gets no welcome.
        reader, writer = await asyncio.open_connection("127.0.0.1", self.agent_port)
        hello = json.dumps({"type": "relay.hello", "role": "control", "device": "a",
                            "token": self.device_token["a"], "payload_size": 0}).encode()
        writer.write(len(hello).to_bytes(4, "big") + hello)
        reply = await asyncio.wait_for(reader.read(4096), 5)
        self.assertNotIn(b"relay.welcome", reply)
        writer.close()

        # A wrong device token is denied and the agent stops instead of retrying.
        self.stop("agent-b")
        self.start_agent("b", token="not-the-token")
        self.assertEqual(await self.exit_code("agent-b"), 3)

        # A non-loopback MCP listener without TLS refuses to start.
        refused = subprocess.run(
            [sys.executable, "-m", "rdr.gateway", "serve", "--registry", str(self.registry),
             "--agent-listen", "127.0.0.1:0", "--tls-cert", str(self.cert), "--tls-key", str(self.key),
             "--http-listen", "0.0.0.0:0", "--no-auth"],
            capture_output=True, text=True, env=self.env(),
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("needs --http-tls-cert", refused.stderr)


    async def test_server_and_tool_icons_and_route(self) -> None:
        import xml.etree.ElementTree

        from rdr.mcp_tools import icon_bytes

        headers = {"Authorization": f"Bearer {self.issuer.token('rdr:device:*')}"}
        async with streamablehttp_client(self.mcp_url, headers=headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                tools = (await session.list_tools()).tools
        icons = init.serverInfo.icons
        self.assertEqual(len(icons), 1, init.serverInfo)
        self.assertEqual((icons[0].mimeType, icons[0].sizes), ("image/svg+xml", ["128x128"]))
        self.assertTrue(icons[0].src.endswith("/rdr-icon.svg"))
        self.assertTrue(tools)
        self.assertTrue(all(tool.icons and tool.icons[0].src == icons[0].src for tool in tools))

        base = self.mcp_url.rsplit("/mcp", 1)[0]
        async with httpx.AsyncClient() as http:
            response = await http.get(base + "/rdr-icon.svg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"].split(";")[0], "image/svg+xml")
        self.assertEqual(response.content, icon_bytes())
        root = xml.etree.ElementTree.fromstring(response.content)
        self.assertEqual((root.get("width"), root.get("height")), ("128", "128"))
        self.assertNotIn(b"href=", response.content)


class LoopbackGatewayTest(GatewayFixture):
    def gateway_auth(self) -> list[str]:
        return ["--no-auth"]

    async def test_legacy_loopback_without_account_routes(self) -> None:
        from mcp.client.streamable_http import streamable_http_client

        async with streamable_http_client(self.mcp_url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await self.until(session, lambda ds: ds["a"]["ready"])
                self.assertEqual(list(await self.devices(session)), ["a", "b"])
                self.assertEqual((await self.call(session, "doctor", device="a"))["device"], "a")
        async with httpx.AsyncClient() as http:
            root = self.mcp_url.removesuffix("/mcp")
            self.assertEqual((await http.get(root + "/account")).status_code, 404)
            self.assertEqual((await http.post(root + "/account/devices/enroll", json={})).status_code, 404)


class RegistryTest(unittest.TestCase):
    def test_broken_file_keeps_last_good_and_logs_once_per_version(self) -> None:
        from unittest import mock

        from rdr import gateway

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "devices.json"
            gateway._save_registry(path, {"a": {"token_sha256": "0" * 64}})
            registry = gateway.Registry(path)
            good = dict(registry.devices)
            self.assertIn("a", good)
            path.write_text("{ half-edited")
            with mock.patch.object(gateway, "event") as event:
                for _ in range(3):
                    self.assertFalse(registry.reload())
                self.assertEqual(event.call_count, 1)
                os.utime(path, ns=(time.time_ns() + 10**9,) * 2)
                registry.reload()
                self.assertEqual(event.call_count, 2)
            self.assertEqual(registry.devices, good)

    @unittest.skipIf(ClientSession is None, "RelayDevices needs the optional MCP dependency")
    def test_unauthenticated_connections_are_capped(self) -> None:
        from unittest import mock

        from rdr import gateway

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                devices = gateway.RelayDevices(gateway.Registry(Path(tmp) / "devices.json"), usage=None)
                devices._unauthenticated = gateway._MAX_UNAUTHENTICATED
                writer = mock.Mock()
                # Over the cap the connection is closed at once, not held for the hello timeout.
                await asyncio.wait_for(devices.handle_agent(asyncio.StreamReader(), writer), 1)
                writer.close.assert_called_once()
                self.assertEqual(devices._unauthenticated, gateway._MAX_UNAUTHENTICATED)

        asyncio.run(scenario())

    @unittest.skipIf(ClientSession is None, "RelayDevices needs the optional MCP dependency")
    def test_idle_liveness_skips_borrowed_client(self) -> None:
        from rdr import gateway, mcp_tools

        class ProbeClient:
            connected = True

            def __init__(self) -> None:
                self.identity_calls = 0

            async def get_identity(self) -> dict:
                self.identity_calls += 1
                return {}

            async def close(self) -> None:
                pass

        class FakeLink:
            def __init__(self) -> None:
                self.pending: dict = {}
                self.status: dict = {}
                self.channels: set = set()
                self.sent: list[dict] = []

            async def send(self, header: dict) -> None:
                self.sent.append(header)

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                registry = gateway.Registry(Path(tmp) / "devices.json")
                gateway._save_registry(registry.path, {"a": {"token_sha256": "0" * 64}})
                registry.reload()
                devices = gateway.RelayDevices(
                    registry, usage=mcp_tools.Usage(), liveness_idle=0.0, liveness_timeout=0.05
                )
                link, client = FakeLink(), ProbeClient()
                devices.links["a"] = link
                devices._clients["a"] = (link, client, 0.0, 0)

                devices.borrow("a", client)
                self.assertIs(await devices.client("a"), client)
                self.assertEqual(client.identity_calls, 0)

                devices.release("a", client)
                await asyncio.sleep(0.01)
                self.assertIs(await devices.client("a"), client)
                self.assertEqual(client.identity_calls, 1)

        asyncio.run(scenario())

    @unittest.skipIf(ClientSession is None, "RelayDevices needs the optional MCP dependency")
    def test_idle_liveness_failure_closes_failed_client_once(self) -> None:
        from rdr import gateway, mcp_tools
        from rdr.client import RDRClientError

        class FailingClient:
            connected = True

            def __init__(self) -> None:
                self.close_calls = 0

            async def get_identity(self) -> dict:
                raise RDRClientError("closed", "connection_closed")

            async def close(self) -> None:
                self.close_calls += 1

        class FakeLink:
            def __init__(self) -> None:
                self.pending: dict = {}
                self.status: dict = {}
                self.channels: set = set()

            async def send(self, header: dict) -> None:
                raise OSError("dial failed")

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                registry = gateway.Registry(Path(tmp) / "devices.json")
                gateway._save_registry(registry.path, {"a": {"token_sha256": "0" * 64}})
                registry.reload()
                devices = gateway.RelayDevices(
                    registry, usage=mcp_tools.Usage(), liveness_idle=0.0, liveness_timeout=0.05
                )
                link, client = FakeLink(), FailingClient()
                devices.links["a"] = link
                devices._clients["a"] = (link, client, 0.0, 0)

                with self.assertRaises(mcp_tools.DeviceOffline):
                    await devices.client("a")
                await asyncio.sleep(0.01)
                self.assertEqual(client.close_calls, 1)

        asyncio.run(scenario())

    @unittest.skipIf(ClientSession is None, "RelayDevices needs the optional MCP dependency")
    def test_client_dialed_on_a_replaced_link_is_not_reused(self) -> None:
        """After a NAT rebind the old data channel can look open; its control link is gone."""
        from rdr import gateway, mcp_tools

        class StaleClient:
            connected = True

            def __init__(self) -> None:
                self.closed = False

            async def close(self) -> None:
                self.closed = True

        class FakeLink:
            def __init__(self) -> None:
                self.sent: list[dict] = []
                self.pending: dict = {}
                self.channels: set = set()
                self.status: dict = {}

            async def send(self, header: dict) -> None:
                self.sent.append(header)

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                registry = gateway.Registry(Path(tmp) / "devices.json")
                gateway._save_registry(registry.path, {"a": {"token_sha256": "0" * 64}})
                registry.reload()
                devices = gateway.RelayDevices(registry, usage=mcp_tools.Usage(), dial_timeout=0.1)
                old, new = FakeLink(), FakeLink()
                stale = StaleClient()
                devices.links["a"] = new
                devices._clients["a"] = (old, stale, 0.0, 0)
                # Sanity: without the fix this client looks usable and the call would hang.
                with self.assertRaises(mcp_tools.DeviceOffline):
                    await devices.client("a")
                self.assertTrue(stale.closed, "the client of the replaced link must be closed")
                self.assertEqual([h["type"] for h in old.sent], [])
                self.assertEqual([h["type"] for h in new.sent], ["relay.dial"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
