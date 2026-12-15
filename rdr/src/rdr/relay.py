"""`rdr-relay`: outbound TLS agent that connects one device runtime to an rdr-gateway.

The device opens every connection; nothing on the device listens beyond the
existing local RDR server. One control connection carries presence and
readiness heartbeats. For each ``relay.dial`` the agent authenticates to the
local runtime with the local token and opens a TLS data connection, then
splices bytes. The gateway never sees the runtime token and never holds
execution state: every frame on a data connection is the ordinary RDR protocol.

Wire (RDR framing, TLS only):
  control: agent → {relay.hello role=control device token} ← relay.welcome {heartbeat} | relay.denied
           agent → relay.status {ready, error, identity, epoch} every heartbeat ← relay.pong
           gateway → relay.dial {channel}
  data:    agent → {relay.hello role=data device token channel [error]} then raw RDR bytes
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import re
import ssl
import sys
import time
from typing import Any

from .client import RDRClient
from .config import ConfigError, resolve_access_token
from .protocol import ProtocolError, enable_keepalive, read_frame, write_frame

logger = logging.getLogger("rdr.relay")

DENIED_EXIT = 3
DEVICE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_CONNECT_TIMEOUT = 10.0
_CHUNK = 64 * 1024


class Denied(RuntimeError):
    pass


def event(name: str, **fields: Any) -> None:
    """One JSON log line per lifecycle event; callers never pass tokens."""
    logger.warning("%s", json.dumps({"event": name, "at": round(time.time(), 3), **fields}, sort_keys=True))


async def splice(
    a: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    b: tuple[asyncio.StreamReader, asyncio.StreamWriter],
) -> None:
    """Copy both directions until either side ends; drain() gives backpressure."""

    async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(_CHUNK):
            writer.write(data)
            await writer.drain()

    tasks = {asyncio.create_task(pump(a[0], b[1])), asyncio.create_task(pump(b[0], a[1]))}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for _, writer in (a, b):
            writer.close()


class RelayAgent:
    def __init__(
        self,
        *,
        gateway: tuple[str, int],
        tls: ssl.SSLContext,
        server_name: str,
        device: str,
        device_token: str,
        runtime: tuple[str, int],
        runtime_token: str,
        heartbeat: float = 5.0,
        max_backoff: float = 30.0,
    ) -> None:
        self.gateway = gateway
        self.tls = tls
        self.server_name = server_name
        self.device = device
        self.device_token = device_token
        self.runtime = runtime
        self.runtime_token = runtime_token
        self.heartbeat = heartbeat
        self.max_backoff = max_backoff

    async def _open_gateway(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(*self.gateway, ssl=self.tls, server_hostname=self.server_name),
            _CONNECT_TIMEOUT,
        )
        enable_keepalive(writer)
        return reader, writer

    def _hello(self, role: str, **extra: Any) -> dict[str, Any]:
        return {"type": "relay.hello", "role": role, "device": self.device, "token": self.device_token,
                "protocol": 1, **extra}

    async def probe(self) -> dict[str, Any]:
        """Readiness = the local runtime accepts our token and answers the handshake."""
        client = RDRClient(*self.runtime, self.runtime_token)
        try:
            identity = await asyncio.wait_for(client.connect(), _CONNECT_TIMEOUT)
            return {"ready": True, "error": None, "identity": identity, "epoch": client.epoch}
        except Exception as exc:
            return {"ready": False, "error": f"{type(exc).__name__}: {exc}", "identity": None, "epoch": None}
        finally:
            await client.close()

    async def run(self) -> None:
        backoff = 1.0
        while True:
            welcomed = False
            try:
                welcomed = await self._session()
            except Denied:
                raise
            except (OSError, EOFError, ProtocolError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
                event("relay.disconnected", device=self.device, error=f"{type(exc).__name__}: {exc}")
            if welcomed:
                backoff = 1.0
            delay = backoff * random.uniform(0.5, 1.0)
            backoff = min(backoff * 2, self.max_backoff)
            await asyncio.sleep(delay)

    async def _session(self) -> bool:
        reader, writer = await self._open_gateway()
        channels: set[asyncio.Task[None]] = set()
        beat: asyncio.Task[None] | None = None
        prober: asyncio.Task[None] | None = None
        started = time.time()
        status: dict[str, Any] = {"ready": False, "error": "no probe yet"}
        beats = 0
        last_beat: float | None = None
        max_gap = 0.0
        probes = 0
        probe_failures = 0
        max_probe = 0.0
        reason = "closed"
        try:
            await write_frame(writer, self._hello("control"))
            header, _ = await asyncio.wait_for(read_frame(reader, max_payload_bytes=0), _CONNECT_TIMEOUT)
            if header.get("type") == "relay.denied":
                raise Denied(header.get("error") or "denied")
            if header.get("type") != "relay.welcome":
                raise ProtocolError(f"unexpected gateway reply: {header.get('type')}")
            # The gateway drops a device silent for three of *its* heartbeats; never beat slower.
            interval = self.heartbeat
            announced = header.get("heartbeat")
            if isinstance(announced, (int, float)) and announced > 0:
                interval = min(interval, float(announced))
            event("relay.connected", device=self.device, gateway=f"{self.gateway[0]}:{self.gateway[1]}",
                  heartbeat=interval)

            first_probe = asyncio.Event()

            async def probe_loop() -> None:
                nonlocal status, probes, probe_failures, max_probe
                while True:
                    probe_started = time.monotonic()
                    status = await self.probe()
                    elapsed = time.monotonic() - probe_started
                    probes += 1
                    max_probe = max(max_probe, elapsed)
                    if not status.get("ready"):
                        probe_failures += 1
                    if elapsed >= 1.0:
                        event("relay.probe_slow", device=self.device, seconds=round(elapsed, 3),
                              ready=bool(status.get("ready")),
                              error=str(status.get("error"))[:200] if status.get("error") else None)
                    first_probe.set()
                    await asyncio.sleep(interval)

            async def heartbeat() -> None:
                # Presence must not wait on the local handshake: a slow probe can
                # outlive the gateway's silence window and flap the device offline.
                nonlocal beats, last_beat, max_gap
                try:
                    await asyncio.wait_for(first_probe.wait(), interval)
                except asyncio.TimeoutError:
                    pass
                last_send = time.time()
                while True:
                    now = time.time()
                    if now - last_send > interval * 2:
                        max_gap = max(max_gap, now - last_send)
                        event("relay.heartbeat_gap", device=self.device,
                              gap_seconds=round(now - last_send, 3))
                    await write_frame(writer, {"type": "relay.status", **status})
                    beats += 1
                    last_beat = time.monotonic()
                    last_send = now
                    await asyncio.sleep(interval)

            beat = asyncio.create_task(heartbeat())
            prober = asyncio.create_task(probe_loop())
            while True:
                read = asyncio.create_task(read_frame(reader, max_payload_bytes=0))
                done, _ = await asyncio.wait({read, beat}, timeout=interval * 3,
                                             return_when=asyncio.FIRST_COMPLETED)
                if beat in done:
                    read.cancel()
                    beat.result()
                if read not in done:
                    read.cancel()
                    raise asyncio.TimeoutError("gateway silent for three heartbeats")
                header, _ = read.result()
                kind = header.get("type")
                if kind == "relay.dial":
                    task = asyncio.create_task(self._channel(str(header.get("channel"))))
                    channels.add(task)
                    task.add_done_callback(channels.discard)
                elif kind == "relay.denied":
                    raise Denied(header.get("error") or "revoked")
        except asyncio.IncompleteReadError:
            # Clean close after the welcome: reconnect from the base delay.
            reason = "gateway closed"
            return beat is not None
        except asyncio.CancelledError:
            reason = "cancelled"
            raise
        except BaseException as exc:
            reason = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            tasks = (*channels, *([beat] if beat else []), *([prober] if prober else []))
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            event("relay.session_closed", device=self.device, reason=reason,
                  welcomed=beat is not None,
                  session_seconds=round(time.time() - started, 3),
                  beats=beats,
                  last_beat_age_seconds=(round(time.monotonic() - last_beat, 3)
                                         if last_beat is not None else None),
                  max_gap_seconds=round(max_gap, 3),
                  probes=probes, probe_failures=probe_failures,
                  max_probe_ms=int(max_probe * 1000) if max_probe else None,
                  last_ready=bool(status.get("ready")),
                  last_error=status.get("error"))

    async def _channel(self, channel: str) -> None:
        local: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        error = None
        try:
            local = await asyncio.wait_for(asyncio.open_connection(*self.runtime), _CONNECT_TIMEOUT)
            await write_frame(local[1], {"type": "auth", "token": self.runtime_token, "protocol": 1})
        except (OSError, asyncio.TimeoutError) as exc:
            error = f"local runtime unreachable: {type(exc).__name__}: {exc}"
        try:
            remote = await self._open_gateway()
            await write_frame(remote[1], self._hello("data", channel=channel, error=error))
        except (OSError, asyncio.TimeoutError) as exc:
            event("relay.channel_failed", device=self.device, channel=channel, error=str(exc))
            if local:
                local[1].close()
            return
        if local is None:
            remote[1].close()
            return
        event("relay.channel_open", device=self.device, channel=channel)
        try:
            await splice(local, remote)
        finally:
            event("relay.channel_closed", device=self.device, channel=channel)


def tls_client_context(ca_file: str | None) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _endpoint(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not host.strip("[]") or not port.isascii() or not port.isdigit() or not 0 < int(port) < 65536:
        raise SystemExit(f"expected HOST:PORT, got {value!r}")
    return host.strip("[]"), int(port)


def _secret_from(file: str | None, env: str, what: str) -> str:
    if file:
        with open(os.path.expanduser(file), encoding="utf-8") as f:
            value = f.read().strip()
    else:
        value = os.environ.get(env, "").strip()
    if not value:
        raise SystemExit(f"rdr-relay: {what} missing: pass a file or set {env}")
    return value


def build_parser(*, add_help: bool = True, pairing: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Connect this device's RDR runtime to an rdr-gateway over outbound TLS.", add_help=add_help,
    )
    parser.add_argument("--gateway", required=True, metavar="HOST:PORT", help="gateway agent listener (TLS)")
    parser.add_argument("--ca", help="CA bundle that signs the gateway certificate (default: system trust)")
    parser.add_argument("--server-name", help="TLS name to verify (default: the --gateway host)")
    parser.add_argument("--device", required=True,
                        help="device ID to enroll" if pairing else "device ID registered on the gateway")
    parser.add_argument("--device-token-file",
                        help="new Relay token file in a private directory" if pairing else
                        "device token file (default: RDR_DEVICE_TOKEN)")
    parser.add_argument("--runtime", default="127.0.0.1:19090", metavar="HOST:PORT", help="local RDR server")
    parser.add_argument("--access-config", default=os.environ.get("RDR_ACCESS_CONFIG", "/etc/rdr/access.json"),
                        help="local runtime token (default: RDR_TOKEN, else this access config)")
    parser.add_argument("--heartbeat", type=float, default=5.0, help="seconds between readiness reports")
    parser.add_argument("--max-backoff", type=float, default=30.0, help="reconnect backoff ceiling, seconds")
    return parser


def build_agent(args: argparse.Namespace, *, device_token: str | None = None) -> RelayAgent:
    gateway = _endpoint(args.gateway)
    runtime_token = resolve_access_token(args.access_config)
    if device_token is None:
        device_token = _secret_from(args.device_token_file, "RDR_DEVICE_TOKEN", "device token")
    return RelayAgent(
        gateway=gateway,
        tls=tls_client_context(args.ca),
        server_name=args.server_name or gateway[0],
        device=args.device,
        device_token=device_token,
        runtime=_endpoint(args.runtime),
        runtime_token=runtime_token,
        heartbeat=args.heartbeat,
        max_backoff=args.max_backoff,
    )


async def run_agent(agent: RelayAgent) -> int:
    try:
        await agent.run()
    except Denied as exc:
        event("relay.denied", device=agent.device, error=str(exc))
        return DENIED_EXIT
    return 0


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(message)s")
    try:
        agent = build_agent(args)
    except ConfigError as exc:
        raise SystemExit(f"rdr-relay: {exc}") from exc
    try:
        raise SystemExit(asyncio.run(run_agent(agent)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
