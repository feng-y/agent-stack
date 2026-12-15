"""Interleaved warm MCP benchmark against installed RDR interpreters and RDC.

Run with the MCP extra installed. Pass the Python executables of fresh RDR
venvs using --baseline and --candidate. Optionally pass the built RDC JS entry
point. Output includes every verified measurement as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import sys
import subprocess
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rdc_cmp import peak_rss_kb


@asynccontextmanager
async def connected(command, args, env):
    params = StdioServerParameters(command=command, args=args, env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


@asynccontextmanager
async def rdr(runtime_python, adapter_python, directory, trace=None):
    directory.mkdir()
    access = directory / "access.json"
    access.write_text(json.dumps({"tokens": ["benchmark-fixture-token"]}))
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    with (directory / "runtime.log").open("wb") as log:
        command = [runtime_python, "-m", "rdr.server", "--host", "127.0.0.1", "--port", "0",
                   "--access-config", str(access), "--global-access-config", str(directory / "absent")]
        if trace:
            command = ["strace", "-f", "-ttt", "-s", "512", "-e", "trace=process", "-o", trace, *command]
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log, env=env, start_new_session=True)
        try:
            line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 10)
            port = int(re.search(rb"', (\d+)\)", line).group(1))
            adapter = ["-m", "rdr.mcp_adapter", "--device", f"lab=127.0.0.1:{port}"]
            async with connected(adapter_python, adapter, {**env, "RDR_TOKEN": "benchmark-fixture-token"}) as session:
                yield session, proc.pid, port
        finally:
            if proc.poll() is None:
                if trace:
                    import signal
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            await asyncio.to_thread(proc.wait, 10)
            proc.stdout.close()


async def measure(session, rdc, task, files, root, expected):
    metrics = {"calls": 0, "response_bytes": 0, "first_response_ms": None, "first_result_ms": None}
    start = time.monotonic()
    started_unix_s = time.time()

    def elapsed():
        return (time.monotonic() - start) * 1000

    async def call(tool, **arguments):
        if not rdc:
            arguments["device"] = "lab"
        result = await session.call_tool(tool, arguments)
        if metrics["first_response_ms"] is None:
            metrics["first_response_ms"] = elapsed()
        metrics["calls"] += 1
        metrics["response_bytes"] += len(result.model_dump_json().encode())
        assert not result.isError, result.content
        return result

    def body(reply):
        return "\n".join(item.text for item in reply.content)

    if task == "search":
        rows = set()
        if rdc:
            reply = await call("start_search", path=str(root), pattern="needle-token", searchType="content", contextLines=0)
            session_id = re.search(r"session: (\S+)", body(reply)).group(1)
            for _ in range(100):
                text = body(reply)
                if metrics["first_result_ms"] is None and "📄 " in text:
                    metrics["first_result_ms"] = elapsed()
                complete = "Status: COMPLETED" in text
                if complete and "Showing results" in text:
                    assert "Search completed." in text and "Warning:" not in text, text
                    rows = {(path, int(line), content) for path, line, content in re.findall(
                        r"^📄 (.+):(\d+) - (.+)$", text, re.MULTILINE,
                    )}
                    break
                if not complete:
                    await asyncio.sleep(0.01)
                reply = await call("get_more_search_results", sessionId=session_id, offset=0, length=1000)
        else:
            reply = await call("start_search", path=str(root), pattern="needle-token", search_type="content")
            page = json.loads(body(reply))
            search_id = page["search_id"]
            matches = []
            for _ in range(100):
                assert not page["truncated"], page
                matches.extend(page["results"])
                if metrics["first_result_ms"] is None and matches:
                    metrics["first_result_ms"] = elapsed()
                if page["finished"]:
                    assert page["summary"]["count"] == 20 and not page["summary"]["limited"], page
                    assert not page["summary"].get("skipped"), page
                    break
                page = json.loads(body(await call(
                    "get_more_search_results", search_id=search_id, cursor=page["next_cursor"], wait_seconds=2,
                )))
            assert page["finished"], page
            rows = {(item["path"], item["line"], item["text"]) for item in matches}
        assert rows == expected and (rdc or len(matches) == len(expected)), (rows, expected)
    else:
        count = 1 if task == "single_read" else len(files)
        if count == 1:
            reply = await call("read_file", path=str(files[0]))
        else:
            reply = await call("read_multiple_files", paths=[str(path) for path in files])
        text = body(reply)
        if rdc:
            lines = re.findall(r"^bench-\d{2}-\d{5}$", text, re.MULTILINE)
        else:
            result = json.loads(text)
            results = result["files"] if count > 1 else [result]
            assert len(results) == count and not any(
                item.get("truncated") or item.get("clipped_at_bytes") or item.get("error") for item in results
            ), result
            lines = [line for item in results for line in item["text"].splitlines()]
        assert lines == [f"bench-{i:02d}-{j:05d}" for i in range(count) for j in range(500)], (
            task, len(lines), text[:300],
        )
        metrics["first_result_ms"] = elapsed()
    return {
        **metrics, "elapsed_ms": elapsed(), "correct": True,
        "started_unix_s": started_unix_s, "finished_unix_s": time.time(),
    }


async def main(args):
    async with AsyncExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="rdr-native-bench-")))
        tree = work / "tree"
        tree.mkdir()
        expected = set()
        for index in range(2000):
            path = tree / f"f{index:04d}.txt"
            matches = index % 100 == 0
            path.write_text("hay\n" * 20 + ("needle-token\n" if matches else ""))
            if matches:
                expected.add((str(path), 21, "needle-token"))
        files = [work / f"read{index}.txt" for index in range(10)]
        for index, path in enumerate(files):
            path.write_text("".join(f"bench-{index:02d}-{row:05d}\n" for row in range(500)))

        candidate, candidate_pid, port = await stack.enter_async_context(rdr(
            args.candidate, args.candidate, work / "candidate", args.trace,
        ))
        if args.trace:
            ready = await candidate.call_tool("doctor", {"device": "lab"})
            assert not ready.isError, ready.content
            print(json.dumps(await measure(candidate, False, "single_read", files, tree, expected), indent=2))
            return
        baseline, baseline_pid, baseline_port = await stack.enter_async_context(rdr(args.baseline, args.baseline, work / "baseline"))
        sessions = {"0.7.1": baseline, "candidate": candidate}
        if args.rdc:
            appdata = work / "rdc"
            appdata.mkdir()
            preload = appdata / "isolated-home.cjs"
            preload.write_text(
                "require('node:os').homedir = () => process.env.RDR_BENCH_RDC_HOME;\n"
                "require('node:module').syncBuiltinESMExports();\n"
            )
            sessions["RDC"] = await stack.enter_async_context(connected(
                "node", ["--require", str(preload), args.rdc, "--no-onboarding"],
                {**os.environ, "RDR_BENCH_RDC_HOME": str(appdata), "DESKTOP_COMMANDER_DISABLE_TELEMETRY": "1"},
            ))

        pkg = {}
        for key, session in sessions.items():
            if key != "RDC":
                config = json.loads((await session.call_tool("get_config")).content[0].text)
                assert "site-packages" in config["rdr_package"], config
                pkg[key] = config

        tasks = ("single_read", "search", "multi_read")
        samples = {key: {task: [] for task in tasks} for key in sessions}
        for index in range(args.runs + 2):
            order = list(sessions)[index % len(sessions):] + list(sessions)[:index % len(sessions)]
            for task in tasks:
                for key in order:
                    row = await measure(sessions[key], key == "RDC", task, files, tree, expected)
                    if index >= 2:
                        samples[key][task].append(row)
            print(f"finished bench round {index + 1}/{args.runs + 2}", file=sys.stderr, flush=True)

        compatibility = {}
        for name, runtime, adapter in (
            ("candidate_adapter_0_7_1_runtime", args.baseline, args.candidate),
            ("0_7_1_adapter_candidate_runtime", args.candidate, args.baseline),
        ):
            async with rdr(runtime, adapter, work / name) as (mixed, _, _):
                compatibility[name] = {
                    task: await measure(mixed, False, task, files, tree, expected)
                    for task in tasks
                }
        summary = {}
        for key, measurements in samples.items():
            summary[key] = {}
            for task, rows in measurements.items():
                values = sorted(row["elapsed_ms"] for row in rows)
                summary[key][task] = {
                    "p50_ms": round(statistics.median(values), 3),
                    "p95_ms": round(values[math.ceil(len(values) * .95) - 1], 3),
                    "range_ms": [round(values[0], 3), round(values[-1], 3)],
                    "calls": [min(row["calls"] for row in rows), max(row["calls"] for row in rows)],
                    "p50_first_result_ms": round(statistics.median(row["first_result_ms"] for row in rows), 3),
                    "p50_response_bytes": statistics.median(row["response_bytes"] for row in rows),
                }

        memory = {"0.7.1_runtime": peak_rss_kb(baseline_pid), "candidate_runtime": peak_rss_kb(candidate_pid)}
        try:
            import psutil
        except ImportError:
            pass
        else:
            for proc in psutil.Process().children():
                command = proc.cmdline()
                if "rdr.mcp_adapter" in command:
                    for label, endpoint in (("candidate_adapter", port), ("0.7.1_adapter", baseline_port)):
                        if f"lab=127.0.0.1:{endpoint}" in command:
                            memory[label] = peak_rss_kb(proc.pid)
                elif args.rdc and args.rdc in command:
                    memory["RDC_adapter"] = peak_rss_kb(proc.pid)
        print(json.dumps({
            "runs": args.runs, "warmup_runs": 2, "package": pkg, "summary": summary,
            "peak_rss_kib": memory, "mixed_versions": compatibility, "samples": samples,
        }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--rdc")
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--trace", help="strace a candidate read only, excluding it from performance data")
    options = parser.parse_args()
    if options.runs < 5 and not options.trace:
        parser.error("--runs must be at least 5")
    asyncio.run(main(options))
