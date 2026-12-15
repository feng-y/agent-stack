"""`rdr-mcp`: stdio MCP server that reaches RDR runtimes over direct TCP.

Optional: needs `pip install 'rdr-runtime[mcp]'`. Devices come from
`--device NAME=HOST:PORT` (token from RDR_TOKEN or the default access config)
or a `--devices-file` JSON with per-device `endpoint` and `access_config`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections import defaultdict
from typing import Any

from .cli import DEFAULT_ACCESS_CONFIG, parse_endpoint, resolve_access_config_path
from .client import RDRClient
from .config import ConfigError, resolve_access_token


class DirectDevices:
    def __init__(self, devices: dict[str, tuple[str, int, str]], usage: Any) -> None:
        from .mcp_tools import DeviceOffline

        self._offline = DeviceOffline
        self._spec = devices
        self._usage = usage
        self._clients: dict[str, RDRClient] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._seen: set[str] = set()

    def names(self) -> list[str]:
        return list(self._spec)

    async def client(self, name: str) -> RDRClient:
        async with self._locks[name]:
            current = self._clients.get(name)
            if current is not None and current.connected:
                return current
            host, port, token = self._spec[name]
            client = RDRClient(host, port, token)
            try:
                await asyncio.wait_for(client.connect(), 10)
            except (OSError, asyncio.TimeoutError) as exc:
                raise self._offline(f"{name} ({host}:{port}) unreachable: {exc}") from exc
            if name in self._seen:
                self._usage.reconnects[name] += 1
            self._seen.add(name)
            self._clients[name] = client
            return client

    async def status(self, name: str) -> dict[str, Any]:
        host, port, _ = self._spec[name]
        try:
            client = await self.client(name)
        except Exception as exc:
            return {"endpoint": f"{host}:{port}", "online": False, "ready": False, "error": str(exc)}
        return {
            "endpoint": f"{host}:{port}",
            "online": True,
            "ready": True,
            "epoch": client.epoch,
            "capabilities": sorted(client.capabilities),
            "identity": client.identity,
        }

    def drop(self, name: str, client: RDRClient) -> None:
        if self._clients.get(name) is client:
            del self._clients[name]
        asyncio.get_running_loop().create_task(client.close())


def load_devices(args: argparse.Namespace) -> dict[str, tuple[str, int, str]]:
    devices: dict[str, tuple[str, int, str]] = {}
    if args.devices_file:
        with open(os.path.expanduser(args.devices_file), encoding="utf-8") as f:
            entries = json.load(f).get("devices", {})
        for name, entry in entries.items():
            host, port = parse_endpoint(entry["endpoint"])
            access = entry.get("access_config")
            token = resolve_access_token(
                resolve_access_config_path(access), config_only=access is not None
            )
            devices[name] = (host, port, token)
    for spec in args.device or ():
        name, _, endpoint = spec.partition("=")
        if not name or not endpoint:
            raise SystemExit(f"--device expects NAME=HOST:PORT, got {spec!r}")
        host, port = parse_endpoint(endpoint)
        token = resolve_access_token(resolve_access_config_path(args.access_config))
        devices[name] = (host, port, token)
    if not devices:
        raise SystemExit("rdr-mcp: configure at least one --device or --devices-file")
    return devices


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RDR MCP adapter (stdio)")
    parser.add_argument("--device", action="append", metavar="NAME=HOST:PORT")
    parser.add_argument("--devices-file", help="JSON: {\"devices\": {NAME: {endpoint, access_config}}}")
    parser.add_argument(
        "--access-config",
        help=f"token for --device entries; default RDR_TOKEN or RDR_ACCESS_CONFIG or {DEFAULT_ACCESS_CONFIG}",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        from .mcp_tools import RDRTools, Usage, build_server
    except ImportError as exc:
        raise SystemExit(
            f"rdr-mcp needs the optional MCP dependency ({exc.name}): pip install 'rdr-runtime[mcp]'"
        ) from exc
    # stdout carries the MCP protocol; logs go to stderr.
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr)
    try:
        devices = load_devices(args)
    except ConfigError as exc:
        raise SystemExit(f"rdr-mcp: {exc}") from exc
    usage = Usage()
    tools = RDRTools(DirectDevices(devices, usage), usage=usage)
    build_server(tools).run("stdio")


if __name__ == "__main__":
    main()
