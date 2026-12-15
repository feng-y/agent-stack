#!/usr/bin/env python3
"""Local HC workload benchmark over the RDR tool path.

The HC CLI and its server are existing native programs. This script does not
add an HC MCP tool or change the caller's commands; it measures the same
`hc run/ls/get/read/send/wait/label/kill/rm` workload directly and through
RDR `start_process`/`read_process_output`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import rdr
from rdr.server import RDRServer

PACKAGE = Path(rdr.__file__).resolve().parent
PACKAGE_ROOT = str(PACKAGE.parent)
TOKEN = "hc-bench-secret"
FIXTURE = "print('ready', flush=True); print('answer:'+input(), flush=True)"


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return round(ordered[index], 3)


def summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50_ms": pct(values, 50),
        "p95_ms": pct(values, 95),
        "p99_ms": pct(values, 99) if len(values) >= 100 else None,
        "mean_ms": round(statistics.fmean(values), 3) if values else None,
    }


class RDRBench:
    def __init__(self, port: int, hc: str, cwd: Path) -> None:
        self.port = port
        self.hc_bin = hc
        self.cwd = cwd
        self.calls = 0
        self.tool_calls: dict[str, int] = {}
        self.bytes = 0
        self.commands: list[str] = []

    @asynccontextmanager
    async def session(self):
        env = {**os.environ, "RDR_TOKEN": TOKEN, "PYTHONPATH": PACKAGE_ROOT}
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rdr.mcp_adapter", "--device", f"lab=127.0.0.1:{self.port}"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    async def call(self, session, tool: str, **args):
        self.calls += 1
        self.tool_calls[tool] = self.tool_calls.get(tool, 0) + 1
        result = await session.call_tool(tool, args)
        if result.isError:
            raise AssertionError(f"{tool}: {result.content[0].text if result.content else ''}")
        text = result.content[0].text if result.content else "{}"
        self.bytes += len(text.encode())
        return json.loads(text)

    async def run_hc(self, session, *argv: str) -> str:
        self.commands.append(argv[0])
        execution_id = f"hcbench-{uuid.uuid4().hex}"
        started = await self.call(
            session, "start_process", device="lab", execution_id=execution_id,
            command=shlex.join([self.hc_bin, *argv]),
            cwd=str(self.cwd), timeout_seconds=60, wait_seconds=0,
        )
        page = started["stdout"]
        output = page["text"]
        cursor = page["next"]
        stderr = started.get("stderr", {}).get("text", "")
        for _ in range(60):
            if page["eof"]:
                if page.get("exit_code") != 0:
                    raise AssertionError(f"hc {argv}: {output}{stderr}")
                return output
            page = await self.call(
                session, "read_process_output", device="lab", execution_id=execution_id,
                cursor=cursor, epoch=started["process"]["epoch"], wait_seconds=1,
            )
            output += page["text"]
            cursor = page["next"]
        raise AssertionError(f"hc {argv} did not finish")


async def rdr_round(bench: RDRBench, agents: int) -> None:
    names = [f"rdrbench-{uuid.uuid4().hex[:12]}-{i}" for i in range(agents)]
    async with bench.session() as session:
        try:
            for name in names:
                await bench.run_hc(
                    session, "run", "--bg", "--no-parent", "--name", name,
                    "--cwd", str(bench.cwd), "--", sys.executable, "-u", "-c", FIXTURE,
                )
            await bench.run_hc(session, "ls", "--all", "--table")
            for name in names:
                await bench.run_hc(session, "get", name)
                await bench.run_hc(session, "read", name)
                await bench.run_hc(session, "label", name, "round=1")
                await bench.run_hc(session, "send", name, "value")
                await bench.run_hc(session, "wait", name, "--timeout", "10")
                assert "answer:value" in await bench.run_hc(session, "read", name)
        finally:
            for name in names:
                for action in ("kill", "rm"):
                    try:
                        await bench.run_hc(session, action, name)
                    except AssertionError:
                        pass


def native_round(hc: str, cwd: Path, agents: int) -> None:
    names = [f"rdrbench-{uuid.uuid4().hex[:12]}-{i}" for i in range(agents)]

    def run(*argv: str) -> str:
        result = subprocess.run([hc, *argv], cwd=str(cwd), capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise AssertionError(f"hc {argv}: {result.stderr or result.stdout}")
        return result.stdout

    try:
        for name in names:
            run("run", "--bg", "--no-parent", "--name", name, "--cwd", str(cwd),
                "--", sys.executable, "-u", "-c", FIXTURE)
        run("ls", "--all", "--table")
        for name in names:
            run("get", name)
            run("read", name)
            run("label", name, "round=1")
            run("send", name, "value")
            run("wait", name, "--timeout", "10")
            assert "answer:value" in run("read", name)
    finally:
        for name in names:
            for action in ("kill", "rm"):
                subprocess.run([hc, action, name], cwd=str(cwd), capture_output=True, timeout=20)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--agents", default="1,5,20")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--mode", choices=("rdr", "native"), required=True)
    parser.add_argument("--hc", default=shutil.which("hc"))
    parser.add_argument("--cache", action="store_true", help="set RDR_LOGIN_SHELL_CACHE=1 for the runtime")
    args = parser.parse_args()
    if not args.hc:
        raise SystemExit("hc not found; add it to PATH")
    status = subprocess.run([args.hc, "server", "status"], capture_output=True, text=True, timeout=10)
    if status.returncode != 0:
        raise SystemExit("hc server is not running; this benchmark never starts or stops it")
    if args.cache:
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1"

    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        results = {"label": args.label, "mode": args.mode, "cache": args.cache,
                   "version": rdr.__version__, "agents": {}}
        if args.mode == "native":
            for agents in [int(value) for value in args.agents.split(",")]:
                walls = []
                for _ in range(args.reps):
                    started = time.monotonic()
                    native_round(args.hc, cwd, agents)
                    walls.append((time.monotonic() - started) * 1000)
                results["agents"][str(agents)] = {"wall": summary(walls)}
        else:
            server = RDRServer("127.0.0.1", 0, (TOKEN,))
            await server.set_enabled(True)
            port = server.listener.sockets[0].getsockname()[1]
            try:
                for agents in [int(value) for value in args.agents.split(",")]:
                    walls, calls, byte_counts, tool_counts = [], [], [], []
                    for _ in range(args.reps):
                        bench = RDRBench(port, args.hc, cwd)
                        started = time.monotonic()
                        await rdr_round(bench, agents)
                        walls.append((time.monotonic() - started) * 1000)
                        calls.append(bench.calls)
                        byte_counts.append(bench.bytes)
                        tool_counts.append(bench.tool_calls)
                    results["agents"][str(agents)] = {
                        "wall": summary(walls), "calls": calls, "bytes": byte_counts,
                        "tool_calls": tool_counts,
                    }
            finally:
                await server.close()
        Path(args.out).write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
