#!/usr/bin/env python3
"""Local RDR tool-path benchmark.

Runs the official MCP stdio client against a real local RDRServer. Intended for
same-host before/after comparisons, not as a production performance claim.

Usage:
  PYTHONPATH=<rdr-src> python3 rdr/validation/e2e/rdr_perf.py --label rc3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import rdr
from rdr.server import RDRServer

PACKAGE = Path(rdr.__file__).resolve().parent
PACKAGE_ROOT = str(PACKAGE.parent)
TOKEN = "perf-secret"


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return round(ordered[index], 3)


def summary(values: list[float], *, allow_p99: bool) -> dict:
    return {
        "n": len(values),
        "p50_ms": pct(values, 50),
        "p95_ms": pct(values, 95),
        "p99_ms": pct(values, 99) if allow_p99 else None,
        "mean_ms": round(statistics.fmean(values), 3) if values else None,
        "min_ms": round(min(values), 3) if values else None,
        "max_ms": round(max(values), 3) if values else None,
    }


class DelayProxy:
    """One-way delay proxy so a loopback runtime can emulate a controlled RTT."""

    def __init__(self, target_host: str, target_port: int, delay_ms: float) -> None:
        self.target = (target_host, target_port)
        self.one_way = delay_ms / 2000.0
        self.server: asyncio.AbstractServer | None = None
        self.writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target_reader, target_writer = await asyncio.open_connection(*self.target)
        self.writers.update((writer, target_writer))

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            # Delay each chunk by one-way latency but keep chunks pipelined;
            # sleeping inside the read loop would serialize independent responses.
            pending: asyncio.Queue[tuple[bytes, float] | None] = asyncio.Queue()

            async def forward() -> None:
                while (item := await pending.get()) is not None:
                    data, ready_at = item
                    delay = ready_at - asyncio.get_running_loop().time()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    sink.write(data)
                    await sink.drain()

            forward_task = asyncio.create_task(forward())
            try:
                while data := await source.read(65536):
                    ready_at = asyncio.get_running_loop().time() + self.one_way
                    await pending.put((data, ready_at))
            except OSError:
                pass
            finally:
                await pending.put(None)
                await forward_task

        tasks = [
            asyncio.create_task(pump(reader, target_writer)),
            asyncio.create_task(pump(target_reader, writer)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            target_writer.close()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        for writer in list(self.writers):
            writer.close()
        self.writers.clear()


class Bench:
    def __init__(self, port: int) -> None:
        self.port = port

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

    @staticmethod
    async def call(session, tool: str, **args):
        started = time.monotonic()
        result = await session.call_tool(tool, args)
        elapsed = (time.monotonic() - started) * 1000
        if result.isError:
            raise AssertionError(f"{tool}: {result.content[0].text if result.content else ''}")
        payload = json.loads(result.content[0].text) if result.content else {}
        return elapsed, payload

    @staticmethod
    async def read_all(
        session, execution_id: str, epoch: str, *,
        cursor: int = 0, start_bytes: int = 0,
        max_bytes: int = 65536, wait_seconds: float = 0.5,
    ) -> tuple[float, int]:
        total, started = start_bytes, time.monotonic()
        for _ in range(1000):
            _, page = await Bench.call(
                session, "read_process_output", device="lab", execution_id=execution_id,
                cursor=cursor, max_bytes=max_bytes, epoch=epoch, wait_seconds=wait_seconds,
            )
            total += len(page.get("text", "").encode())
            cursor = page["next"]
            if page["eof"]:
                return (time.monotonic() - started) * 1000, total
        raise AssertionError("read did not reach EOF")

    async def first(self, samples: int) -> dict:
        """start_process that waits for the first output, so no follow-up read is needed."""
        walls, timings = [], []
        async with self.session() as session:
            for _ in range(samples):
                elapsed, payload = await self.call(
                    session, "start_process", device="lab", command="printf x",
                    wait_seconds=2,
                )
                assert payload["stdout"]["text"], payload
                walls.append(elapsed)
                if isinstance(payload.get("timings"), dict):
                    timings.append(payload["timings"])
        result = {"start": summary(walls, allow_p99=len(walls) >= 100)}
        if timings:
            result["timings"] = {
                key: summary(
                    [row[key] for row in timings if isinstance(row.get(key), (int, float))],
                    allow_p99=len(timings) >= 100,
                )
                for key in ("connect_ms", "start_ack_ms", "stdout_ms", "stderr_ms",
                            "first_output_ms", "first_output_total_ms", "tool_ms", "tool_total_ms")
            }
        return result

    async def short(self, samples: int) -> dict:
        starts, totals, timings = [], [], []
        async with self.session() as session:
            for _ in range(samples):
                started = time.monotonic()
                elapsed, payload = await self.call(
                    session, "start_process", device="lab", command="printf x",
                    wait_seconds=0, execution_id=None,
                )
                stdout = payload["stdout"]
                size = len(stdout["text"].encode())
                if not stdout["eof"]:
                    _, size = await self.read_all(
                        session, payload["process"]["execution_id"], payload["process"]["epoch"],
                        cursor=stdout["next"], start_bytes=size,
                    )
                starts.append(elapsed)
                totals.append((time.monotonic() - started) * 1000)
                if isinstance(payload.get("timings"), dict):
                    timings.append(payload["timings"])
                assert size >= 1
        result = {"start": summary(starts, allow_p99=len(starts) >= 100), "total": summary(totals, allow_p99=len(totals) >= 100)}
        if timings:
            result["timings"] = {
                key: summary(
                    [row[key] for row in timings if isinstance(row.get(key), (int, float))],
                    allow_p99=len(timings) >= 100,
                )
                for key in ("connect_ms", "start_ack_ms", "stdout_ms", "stderr_ms",
                            "first_output_ms", "first_output_total_ms", "tool_ms", "tool_total_ms")
            }
        return result

    async def long(self, samples: int) -> dict:
        starts, reads, totals, sizes = [], [], [], []
        async with self.session() as session:
            for _ in range(samples):
                started = time.monotonic()
                elapsed, payload = await self.call(
                    session, "start_process", device="lab", command="seq 1 200000",
                    wait_seconds=0,
                )
                stdout = payload["stdout"]
                size = len(stdout["text"].encode())
                if stdout["eof"]:
                    read_ms = 0.0
                else:
                    read_ms, size = await self.read_all(
                        session, payload["process"]["execution_id"], payload["process"]["epoch"],
                        cursor=stdout["next"], start_bytes=size,
                    )
                starts.append(elapsed)
                reads.append(read_ms)
                totals.append((time.monotonic() - started) * 1000)
                sizes.append(size)
        return {
            "start": summary(starts, allow_p99=False),
            "read": summary(reads, allow_p99=False),
            "total": summary(totals, allow_p99=False),
            "bytes": sizes,
        }

    async def files(self, root: Path, samples: int) -> dict:
        target = root / "big.txt"
        target.write_bytes(b"x" * (1 << 20))
        walls, sizes = [], []
        async with self.session() as session:
            for _ in range(samples):
                elapsed, payload = await self.call(
                    session, "read_file", device="lab", path=str(target),
                )
                walls.append(elapsed)
                sizes.append(payload.get("bytes"))
        return {"read": summary(walls, allow_p99=False), "bytes": sizes}

    async def search(self, root: Path, samples: int) -> dict:
        root.mkdir(parents=True, exist_ok=True)
        for index in range(100):
            (root / f"f{index:03d}.txt").write_text("needle\n" * 5)
        walls = []
        async with self.session() as session:
            for _ in range(samples):
                started = time.monotonic()
                _, page = await self.call(
                    session, "start_search", device="lab", path=str(root),
                    pattern="needle", search_type="content", max_results=1000,
                    wait_seconds=0.5,
                )
                while not page["finished"]:
                    _, page = await self.call(
                        session, "get_more_search_results", device="lab",
                        search_id=page["search_id"], cursor=page["next_cursor"],
                        epoch=page["epoch"], wait_seconds=0.5,
                    )
                walls.append((time.monotonic() - started) * 1000)
        return {"search": summary(walls, allow_p99=False)}

    async def concurrent(self, samples: int, width: int = 8) -> dict:
        walls = []
        async with self.session() as session:
            for sample in range(samples):
                started = time.monotonic()

                async def one(index: int) -> None:
                    _, payload = await self.call(
                        session, "start_process", device="lab",
                        command="printf c", wait_seconds=0,
                        execution_id=f"perf-{sample}-{index}",
                    )
                    stdout = payload["stdout"]
                    if not stdout["eof"]:
                        await self.call(
                            session, "read_process_output", device="lab",
                            execution_id=payload["process"]["execution_id"],
                            cursor=stdout["next"], wait_seconds=0.5,
                            epoch=payload["process"]["epoch"],
                        )

                await asyncio.gather(*(one(index) for index in range(width)))
                walls.append((time.monotonic() - started) * 1000)
        return {"batch": summary(walls, allow_p99=False), "width": width}

    async def warm_list(self, samples: int) -> dict:
        walls = []
        async with self.session() as session:
            for _ in range(samples):
                elapsed, _ = await self.call(session, "list_devices")
                walls.append(elapsed)
        return {"list_devices": summary(walls, allow_p99=len(walls) >= 100)}

    async def cold_list(self, samples: int) -> dict:
        walls = []
        for _ in range(samples):
            started = time.monotonic()
            async with self.session() as session:
                await self.call(session, "list_devices")
            walls.append((time.monotonic() - started) * 1000)
        return {"list_devices": summary(walls, allow_p99=False)}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--scenario", default="all",
                        choices=("all", "first", "short", "long", "files", "search", "concurrent",
                                 "warm_list", "cold_list"))
    parser.add_argument("--delay-ms", type=float, default=0.0,
                        help="one-way proxy delay is half of this RTT")
    parser.add_argument("--samples", type=int, default=100)
    args = parser.parse_args()

    server = RDRServer("127.0.0.1", 0, (TOKEN,))
    await server.set_enabled(True)
    runtime_port = server.listener.sockets[0].getsockname()[1]
    proxy = None
    port = runtime_port
    if args.delay_ms > 0:
        proxy = DelayProxy("127.0.0.1", runtime_port, args.delay_ms)
        port = await proxy.start()
    bench = Bench(port)
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results = {
                "label": args.label,
                "version": rdr.__version__,
                "package": str(PACKAGE),
                "delay_ms": args.delay_ms,
                "samples": args.samples,
            }
            selected = {args.scenario} if args.scenario != "all" else {
                "first", "short", "long", "files", "search", "concurrent", "warm_list", "cold_list",
            }
            if "first" in selected:
                results["first"] = await bench.first(args.samples)
            if "short" in selected:
                results["short"] = await bench.short(args.samples)
            if "long" in selected:
                results["long"] = await bench.long(max(5, args.samples // 5))
            if "files" in selected:
                results["files"] = await bench.files(root, max(5, args.samples // 5))
            if "search" in selected:
                results["search"] = await bench.search(root / "search", max(5, args.samples // 10))
            if "concurrent" in selected:
                results["concurrent"] = await bench.concurrent(max(5, args.samples // 10))
            if "warm_list" in selected:
                results["warm_list"] = await bench.warm_list(args.samples)
            if "cold_list" in selected:
                results["cold_list"] = await bench.cold_list(max(5, args.samples // 10))
    finally:
        if proxy is not None:
            await proxy.close()
        await server.close()
    Path(args.out).write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
