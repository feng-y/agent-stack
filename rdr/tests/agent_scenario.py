"""One deterministic Agent tool workflow used on direct and relayed MCP."""

from __future__ import annotations

import difflib
import json
import os
import sys
from pathlib import Path

from test_platform import WINDOWS, shell


async def run_agent_scenario(session, root: Path, device: str, reconnect=None) -> None:
    root.mkdir()
    app = root / "app.py"
    before = 'def label():\n    return "before RDR marker"\n'
    after = before.replace("before", "after")
    app.write_bytes(before.encode())
    test = root / "test_app.py"
    test.write_bytes(
        b'import unittest\nfrom app import label\n\n'
        b'class FixtureTest(unittest.TestCase):\n'
        b'    def test_label(self):\n'
        b'        self.assertEqual(label(), "after RDR marker")\n'
    )
    transcript = []

    async def call(mcp, tool, **args):
        reply = await mcp.call_tool(tool, {"device": device, **args})
        raw = reply.content[0].text
        transcript.append({"tool": tool, "bytes": len(raw.encode()), "error": bool(reply.isError)})
        assert not reply.isError, (tool, raw)
        return json.loads(raw)

    async def discover(mcp):
        reply = await mcp.call_tool("list_devices")
        raw = reply.content[0].text
        transcript.append({"tool": "list_devices", "bytes": len(raw.encode()), "error": bool(reply.isError)})
        assert not reply.isError, raw
        found = next(row for row in json.loads(raw)["devices"] if row["device"] == device)
        assert found["ready"], found
        return found["epoch"]

    async def read_all(mcp, tool, identity):
        out, cursor = "", 0
        for _ in range(30):
            page = await call(mcp, tool, **identity, cursor=cursor, wait_seconds=1)
            assert not page["truncated"], page
            cursor = page["next"]
            out += page["text"]
            if page["eof"]:
                return page, out
        raise AssertionError(f"{tool} did not reach EOF")

    async with session() as mcp:
        epoch = await discover(mcp)
        page = await call(mcp, "start_search", path=str(root), pattern="before RDR marker", search_type="content")
        matches = list(page["results"])
        for _ in range(20):
            assert not page["truncated"], page
            if page["finished"]:
                break
            page = await call(mcp, "get_more_search_results", search_id=page["search_id"],
                              cursor=page["next_cursor"], epoch=page["epoch"])
            matches.extend(page["results"])
        assert page["finished"] and [(row["path"], row["line"]) for row in matches] == [(str(app), 2)], matches
        files = await call(mcp, "read_multiple_files", paths=[str(app), str(test)])
        assert [row["text"] for row in files["files"]] == [before, test.read_bytes().decode()]
        edited = await call(mcp, "edit_block", path=str(app), old_string="before", new_string="after")
        assert edited["replacements"] == 1
        gated_test = (
            "import subprocess, sys; input(); "
            "sys.exit(subprocess.call([sys.executable, '-m', 'unittest', 'discover']))"
        )
        started = await call(mcp, "start_process", execution_id="agent-test",
                             command=shell(sys.executable, "-c", gated_test), stdin=True,
                             cwd=str(root), wait_seconds=0, epoch=epoch)
        assert started["process"]["epoch"] == epoch
        pty = (await call(
            mcp, "create_terminal", terminal_id="agent-pty", epoch=epoch,
            command=shell(sys.executable, "-u", "-c", "import sys; print('ready'); print('got:' + input()); sys.exit(7)"),
        ))["terminal"]
        assert pty["attachments"] == 0

    if reconnect is not None:
        await reconnect()

    async with session() as mcp:
        assert await discover(mcp) == epoch
        run = (await call(mcp, "get_process", execution_id="agent-test", epoch=epoch))["process"]
        assert (run["execution_id"], run["state"]) == ("agent-test", "running")
        await call(mcp, "interact_with_process", execution_id="agent-test", epoch=epoch,
                   input="run\n", cursor=0, wait_seconds=0)
        page, output = await read_all(mcp, "read_process_output", {
            "execution_id": "agent-test", "epoch": epoch, "stream": "stderr",
        })
        assert page["exit_code"] == 0 and "Ran 1 test" in output and "OK" in output, (page, output)
        identity = {"terminal_id": "agent-pty", "epoch": epoch, "instance": pty["instance"]}
        same = (await call(mcp, "get_terminal", **identity))["terminal"]
        assert same["instance"] == pty["instance"] and same["attachments"] == 0
        await call(mcp, "resize_terminal", **identity, rows=30, cols=100)
        await call(mcp, "write_terminal", **identity, input="agent input\r" if WINDOWS else "agent input\n")
        page, output = await read_all(mcp, "read_terminal_output", identity)
        assert page["exit_code"] == 7 and "got:agent input" in output, (page, output)
        closed = await call(mcp, "close_terminal", **identity)
        assert closed["terminal"]["state"] == "exited"

    assert app.read_bytes() == after.encode()
    if destination := os.environ.get("RDR_SCENARIO_RESULTS"):
        record = {
            "transport": "relay" if reconnect else "direct", "success": True, "calls": transcript,
            "test_exit": 0, "pty_exit": 7, "diff": "".join(difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile="app.py", tofile="app.py",
            )),
        }
        with open(destination, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")
