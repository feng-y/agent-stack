"""Measure DesktopCommanderMCP (RDC) and RDR on the same real tasks, via MCP stdio.

RDC: the pinned upstream commit d8a8b119 (`Release v0.3.5`), built with
`npm ci && npm run build`; point RDC_JS at its dist/index.js. Both servers run
on this host; the client is the official MCP Python client.

  bulk_process  200,000 stdout lines read to completion; line count and tail
  search        2,000 files, content search for one token, read to completion
  file_read     one 500-line file in a single call

Each row reports wall time from the first call to the complete result, what was
verified, and one peak-RSS sample of the MCP server process. Single host,
loopback, one run: treat the numbers as an order-of-magnitude check, not a
benchmark of production latency.

Run: RDC_JS=/path/to/DesktopCommanderMCP/dist/index.js python3 rdr/validation/e2e/rdc_cmp.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SRC = Path(__file__).resolve().parents[2] / "src"
RDC_JS = os.environ.get("RDC_JS", "")
PY = sys.executable


def process_pid(comm: str, fragment: bytes) -> int:
    """pid of a process whose executable is `comm` and whose cmdline contains `fragment`."""
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_text().strip() == comm and fragment in (entry / "cmdline").read_bytes():
                    return int(entry.name)
            except OSError:
                continue
    return 0


def peak_rss_kb(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return None


class RDR:
    name = "rdr"

    def __init__(self, work: Path) -> None:
        self.work = work

    async def start(self) -> "RDR":
        access = self.work / "access.json"
        access.write_text(json.dumps({"tokens": ["bench-token"]}))
        server = subprocess.Popen(
            [PY, "-m", "rdr.server", "--host", "127.0.0.1", "--port", "0", "--access-config", str(access),
             "--global-access-config", str(self.work / "absent.json")],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "PYTHONPATH": str(SRC)})
        self.server = server
        port = int(re.search(r"', (\d+)\)", server.stdout.readline().decode()).group(1))
        env = {**os.environ, "RDR_TOKEN": "bench-token", "PYTHONPATH": str(SRC)}
        self.cm = stdio_client(StdioServerParameters(
            command=PY, args=["-m", "rdr.mcp_adapter", "--device", f"lab=127.0.0.1:{port}"], env=env))
        self.session = await ClientSession(*await self.cm.__aenter__()).__aenter__()
        await self.session.initialize()
        return self

    async def call(self, tool: str, **args):
        args.setdefault("device", "lab")
        reply = await self.session.call_tool(tool, args)
        if reply.isError:
            raise RuntimeError(f"{tool}: {reply.content[0].text}")
        return json.loads(reply.content[0].text)

    def pid(self) -> int:
        return process_pid("python3", b"rdr.mcp_adapter")

    async def stop(self) -> None:
        await self.session.__aexit__(None, None, None)
        await self.cm.__aexit__(None, None, None)
        self.server.kill()
        self.server.wait()


class RDC:
    name = "rdc"

    def __init__(self, work: Path) -> None:
        self.work = work

    async def start(self) -> "RDC":
        home = self.work / "home"
        home.mkdir(exist_ok=True)
        params = StdioServerParameters(command="node", args=[RDC_JS, "--no-onboarding"],
                                       env={**os.environ, "HOME": str(home)})
        self.cm = stdio_client(params)
        self.session = await ClientSession(*await self.cm.__aenter__()).__aenter__()
        await self.session.initialize()
        return self

    async def call(self, tool: str, args: dict | None = None, **kwargs):
        return await self.session.call_tool(tool, args or kwargs)

    def pid(self) -> int:
        return process_pid("node", b"DesktopCommanderMCP/dist/index.js")

    async def stop(self) -> None:
        await self.session.__aexit__(None, None, None)
        await self.cm.__aexit__(None, None, None)


async def bulk_process(server) -> dict:
    """RDC pages by line (1,000 default); RDR pages by byte cursor."""
    started = time.monotonic()
    code = f"{PY} -c \"for i in range(1,200001): print(i)\""
    if server.name == "rdr":
        await server.call("start_process", execution_id="bench", command=code, wait_seconds=0)
        text, cursor = "", 0
        while True:
            page = await server.call("read_process_output", execution_id="bench", cursor=cursor, wait_seconds=5)
            text, cursor = text + page["text"], page["next"]
            if page["eof"]:
                break
    else:
        reply = await server.call("start_process", {"command": code, "timeout_ms": 60000})
        pid = int(re.search(r"PID (\d+)", reply.content[0].text).group(1))
        text, done = "", False
        while not done:
            reply = await server.call("read_process_output",
                                      {"pid": pid, "offset": 0, "length": 10000, "timeout_ms": 5000})
            page = reply.content[0].text
            status, _, body = page.partition("\n\n")
            text += body + "\n"  # RDC joins lines without a trailing newline
            done = "Process completed with exit code" in page and not re.search(r"(\d+) remaining", status)
    numbers = [line.strip() for line in text.splitlines() if line.strip().isdigit()]
    return {"seconds": round(time.monotonic() - started, 2), "lines": len(numbers),
            "correct": len(numbers) == 200000 and numbers[-1] == "200000"}


async def search(server, root: Path) -> dict:
    started = time.monotonic()
    if server.name == "rdr":
        page = await server.call("start_search", path=str(root), pattern="needle-token", search_type="content")
        search_id, total = page["search_id"], len(page["results"])
        while not page["finished"]:
            page = await server.call("get_more_search_results", search_id=search_id,
                                     cursor=page["next_cursor"], wait_seconds=5)
            total += len(page["results"])
    else:
        reply = await server.call("start_search", {"path": str(root), "pattern": "needle-token",
                                                   "searchType": "content"})
        if reply.isError:
            raise RuntimeError(f"start_search: {reply.content[0].text}")
        text = reply.content[0].text
        session = re.search(r"session: (\S+)", text).group(1)
        while "Status: COMPLETED" not in text:
            await asyncio.sleep(0.2)
            reply = await server.session.call_tool("get_more_search_results",
                                                   {"sessionId": session, "offset": 0, "length": 1000})
            text = reply.content[0].text
        total = int(re.search(r"Total results: (\d+) match", text).group(1))
    return {"seconds": round(time.monotonic() - started, 2), "results": total, "correct": total == 20}


async def file_read(server, target: Path) -> dict:
    started = time.monotonic()
    if server.name == "rdr":
        text = (await server.call("read_file", path=str(target)))["text"]
    else:
        text = (await server.call("read_file", {"path": str(target)})).content[0].text
    return {"seconds": round(time.monotonic() - started, 2), "chars": len(text),
            "correct": "line-00499" in text}


async def main() -> None:
    if not RDC_JS:
        raise SystemExit("set RDC_JS to the built DesktopCommanderMCP dist/index.js")
    work = Path(tempfile.mkdtemp(prefix="rdc-bench-"))
    tree = work / "tree"
    tree.mkdir()
    for i in range(2000):
        (tree / f"f{i}.txt").write_text("hay\n" * 20 + ("needle-token\n" if i % 100 == 0 else ""))
    target = work / "single.txt"
    target.write_text("".join(f"line-{i:05d}\n" for i in range(500)))

    out: dict = {"tasks": {}, "server_peak_rss_kb": {}}
    for cls in (RDR, RDC):
        server = await cls(work).start()
        try:
            out["tasks"][server.name] = {
                "bulk_process": await bulk_process(server),
                "search": await search(server, tree),
                "file_read": await file_read(server, target),
            }
            out["server_peak_rss_kb"][server.name] = peak_rss_kb(server.pid())
        finally:
            await server.stop()
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
