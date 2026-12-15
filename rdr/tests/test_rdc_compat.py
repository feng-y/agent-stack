"""RDC compatibility surface over the real stdio MCP adapter and local runtime."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:  # optional extra
    ClientSession = None

import rdr
from rdr.server import RDRServer

PACKAGE = Path(rdr.__file__).resolve().parent


@unittest.skipIf(ClientSession is None, "optional MCP dependency not installed")
class RDCCompatTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = RDRServer("127.0.0.1", 0, ("compat-secret",))
        await self.server.set_enabled(True)
        self.port = self.server.listener.sockets[0].getsockname()[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = {
            **os.environ,
            "RDR_TOKEN": "compat-secret",
            "PYTHONPATH": str(PACKAGE.parent),
            "HOME": str(self.root),
            "XDG_STATE_HOME": str(self.root / "state"),
        }

    async def asyncTearDown(self) -> None:
        await self.server.close()
        self.tmp.cleanup()

    @asynccontextmanager
    async def session(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rdr.mcp_adapter", "--device", f"lab=127.0.0.1:{self.port}"],
            env=self.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    async def call(self, mcp, tool: str, **args):
        result = await mcp.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        if result.isError:
            raise AssertionError(f"{tool} failed: {text}")
        return json.loads(text)

    async def call_error(self, mcp, tool: str, **args) -> str:
        result = await mcp.call_tool(tool, args)
        self.assertTrue(result.isError, f"{tool} unexpectedly succeeded")
        return result.content[0].text

    async def test_all_rdc_tool_names_are_present(self) -> None:
        expected = {
            "list_devices", "who_am_i", "get_tool_result", "list_remote_tool_calls",
            "shutdown", "get_config", "set_config_value", "read_file",
            "read_multiple_files", "write_file", "write_pdf", "create_directory",
            "list_directory", "move_file", "start_search", "get_more_search_results",
            "stop_search", "list_searches", "get_file_info", "edit_block",
            "start_process", "read_process_output", "interact_with_process",
            "force_terminate", "list_sessions", "list_processes", "kill_process",
            "get_usage_stats", "get_recent_tool_calls", "review_device_call",
            "search_remote_support", "read_remote_support_article",
            "report_remote_support_outcome",
        }
        async with self.session() as mcp:
            listed = {tool.name for tool in (await mcp.list_tools()).tools}
            self.assertEqual(expected - listed, set())

    async def test_device_id_and_pid_aliases(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-proc",
                command="printf compat; sleep 30", wait_seconds=0, timeout_ms=1000,
            )
            pid = started["process"]["pid"]
            self.assertIsInstance(pid, int)
            output = await self.call(
                mcp, "read_process_output", deviceId="lab", pid=pid,
                cursor=0, max_bytes=1024, timeout_ms=500,
            )
            self.assertIn("compat", output["text"])
            line = await self.call(
                mcp, "read_process_output", deviceId="lab", pid=pid, offset=0, length=10,
            )
            self.assertEqual(line["text"], "compat")
            self.assertTrue(line["lines_complete"])
            system = await self.call(mcp, "list_processes", deviceId="lab")
            self.assertEqual((system["provider"], system["scope"]), ("rdr", "system"))
            self.assertTrue(system["processes"])
            managed = await self.call(mcp, "list_processes", device="lab")
            self.assertEqual((managed["provider"], managed["scope"]), ("rdr", "managed"))
            self.assertIn("compat-proc", [row["execution_id"] for row in managed["processes"]])
            terminated = await self.call(mcp, "force_terminate", deviceId="lab", pid=pid)
            self.assertIn(terminated["process"]["state"], ("cancelled", "exited"))

    async def test_kill_process_uses_observed_pid(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-kill",
                command="sleep 30", wait_seconds=0,
            )
            pid = started["process"]["pid"]
            killed = await self.call(mcp, "kill_process", deviceId="lab", pid=pid)
            self.assertEqual((killed["provider"], killed["mode"]), ("rdr", "managed"))
            self.assertIn(killed["process"]["state"], ("cancelled", "exited"))

    async def test_get_tool_result_checks_original_epoch(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-result",
                command="printf compat", wait_seconds=0,
            )
            process = started["process"]
            args = {"deviceId": "lab", "call_id": process["execution_id"]}
            for epoch in ({}, {"epoch": process["epoch"]}):
                result = await self.call(mcp, "get_tool_result", **args, **epoch)
                self.assertEqual(result["process"]["epoch"], process["epoch"])
                self.assertEqual(result["call_id"], process["execution_id"])
            self.assertIn("[stale]", await self.call_error(
                mcp, "get_tool_result", **args, epoch="original-runtime-epoch",
            ))

    async def test_file_aliases_and_unsupported_formats(self) -> None:
        async with self.session() as mcp:
            target = str(self.root / "compat.txt")
            written = await self.call(mcp, "write_file", deviceId="lab", path=target, content="hello")
            self.assertEqual(written["mode"], "rewrite")
            read = await self.call(mcp, "read_file", deviceId="lab", path=target)
            self.assertEqual(read["text"], "hello")
            edited = await self.call(
                mcp, "edit_block", deviceId="lab", file_path=target,
                old_string="hello", new_string="world",
            )
            self.assertEqual(edited["replacements"], 1)
            batch = await self.call(mcp, "read_multiple_files", deviceId="lab", paths=[target])
            self.assertEqual(batch["files"][0]["text"], "world")
            info = await self.call(mcp, "get_file_info", deviceId="lab", path=target)
            self.assertEqual(info["type"], "file")
            directory = str(self.root / "compat-dir")
            await self.call(mcp, "create_directory", deviceId="lab", path=directory)
            listing = await self.call(mcp, "list_directory", deviceId="lab", path=str(self.root), depth=1)
            self.assertIn("compat-dir", [row["path"] for row in listing["entries"]])
            moved = await self.call(
                mcp, "move_file", deviceId="lab", source=target,
                destination=str(self.root / "compat-moved.txt"),
            )
            self.assertEqual(moved["source"], target)
            self.assertIn("[invalid]", await self.call_error(
                mcp, "read_file", deviceId="lab", path="ftp://example.test/x", isUrl=True))
            self.assertIn("[unsupported]", await self.call_error(
                mcp, "read_file", deviceId="lab", path=target, options={"format": "pdf"}))

    async def test_search_aliases(self) -> None:
        async with self.session() as mcp:
            (self.root / "search.txt").write_text("needle\n")
            (self.root / "search2.txt").write_text("needle\n")
            page = await self.call(
                mcp, "start_search", deviceId="lab", path=str(self.root), pattern="needle",
                searchType="content", literalSearch=True, ignoreCase=True, maxResults=10,
                wait_seconds=1,
            )
            self.assertTrue(page["search_id"])
            self.assertTrue(page["results"])
            first = await self.call(
                mcp, "get_more_search_results", deviceId="lab",
                sessionId=page["search_id"], offset=0, length=1, wait_seconds=1,
            )
            self.assertEqual(len(first["results"]), 1)
            self.assertEqual(first["next_offset"], 1)
            self.assertIsNone(first["next_cursor"])
            self.assertGreaterEqual(first["total_results"], 2)
            self.assertFalse(first["finished"])
            rest = await self.call(
                mcp, "get_more_search_results", deviceId="lab",
                sessionId=page["search_id"], offset=1, length=1, wait_seconds=1,
            )
            self.assertEqual(len(rest["results"]), 1)
            self.assertEqual(rest["next_offset"], 2)
            self.assertIn("[invalid]", await self.call_error(
                mcp, "get_more_search_results", deviceId="lab",
                sessionId=page["search_id"], cursor=1, offset=0,
            ))
            listed = await self.call(mcp, "list_searches", deviceId="lab")
            self.assertIn(page["search_id"], [row["search_id"] for row in listed["searches"]])

    async def test_read_process_line_pagination_and_cursor_coexist(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-lines",
                command="printf 'one\\ntwo\\nthree\\n'", wait_seconds=2,
            )
            identity = {"deviceId": "lab", "execution_id": started["process"]["execution_id"]}
            middle = await self.call(mcp, "read_process_output", **identity, offset=1, length=2)
            self.assertEqual(middle["text"], "two\nthree\n")
            self.assertEqual((middle["total_lines"], middle["start_line"]), (3, 1))
            self.assertTrue(middle["lines_complete"])
            tail = await self.call(mcp, "read_process_output", **identity, offset=-1, length=1)
            self.assertEqual(tail["text"], "three\n")
            full = await self.call(mcp, "read_process_output", **identity, offset=0)
            self.assertEqual(full["text"], "one\ntwo\nthree\n")
            self.assertEqual(full["total_lines"], 3)
            first = await self.call(mcp, "read_process_output", **identity, offset=0, length=1)
            self.assertEqual(first["text"], "one\n")
            self.assertFalse(first["eof"])
            self.assertEqual((first["start"], first["next"]), (0, 4))
            continued = await self.call(
                mcp, "read_process_output", **identity, cursor=first["next"], max_bytes=1024,
            )
            self.assertEqual(continued["text"], "two\nthree\n")
            self.assertTrue(continued["eof"])
            rest = await self.call(
                mcp, "read_process_output", **identity, cursor=tail["next"], max_bytes=1024,
            )
            self.assertEqual(rest["text"], "")
            self.assertTrue(rest["eof"])
            self.assertIn("[invalid]", await self.call_error(
                mcp, "read_process_output", **identity, cursor=1, offset=0,
            ))

    async def test_line_pagination_invalid_utf8_keeps_byte_offsets(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-invalid-utf8",
                command="printf 'a\\377b\\nc\\n'", wait_seconds=2,
            )
            identity = {"deviceId": "lab", "execution_id": started["process"]["execution_id"]}
            first = await self.call(mcp, "read_process_output", **identity, offset=0, length=1)
            self.assertEqual(first["next"] - first["start"], 4)
            self.assertIn("a", first["text"])
            self.assertIn("b", first["text"])
            self.assertIn("epoch", first)
            rest = await self.call(
                mcp, "read_process_output", **identity, cursor=first["next"], max_bytes=1024,
            )
            self.assertEqual(rest["text"], "c\n")

    async def test_interact_with_process_waits_for_prompt(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-prompt",
                command="printf '$ '; read line; printf 'got:%s\\n' \"$line\"; printf '$ '",
                stdin=True, wait_seconds=0,
            )
            identity = {"deviceId": "lab", "execution_id": started["process"]["execution_id"]}
            page = await self.call(
                mcp, "interact_with_process", **identity, input="hello\n",
                wait_for_prompt=True, wait_seconds=1,
            )
            self.assertTrue(page["prompt_found"])
            self.assertIn("$ ", page["text"])
            self.assertEqual(page["execution_id"], started["process"]["execution_id"])
            self.assertIn("epoch", page)
            self.assertIn("state", page)
            no_prompt = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-no-prompt",
                command="read line; printf 'got:%s\\n' \"$line\"", stdin=True, wait_seconds=0,
            )
            identity = {"deviceId": "lab", "execution_id": no_prompt["process"]["execution_id"]}
            page = await self.call(
                mcp, "interact_with_process", **identity, input="hello\n",
                wait_for_prompt=True, wait_seconds=1,
            )
            self.assertFalse(page["prompt_found"])
            self.assertIn("got:hello", page["text"])

    async def test_compatibility_and_fail_closed_tools(self) -> None:
        async with self.session() as mcp:
            identity = await self.call(mcp, "who_am_i")
            self.assertEqual(identity["provider"], "rdr")
            self.assertEqual(identity["account"], {"mode": "direct"})
            sessions = await self.call(mcp, "list_sessions", deviceId="lab")
            self.assertEqual(sessions["provider"], "rdr")
            calls = await self.call(mcp, "list_remote_tool_calls", deviceId="lab", limit=5)
            self.assertEqual(calls["provider"], "rdr")
            recent = await self.call(mcp, "get_recent_tool_calls", maxResults=5, toolName="who_am_i")
            self.assertEqual(recent["provider"], "rdr")
            self.assertTrue(all(row["tool"] == "who_am_i" for row in recent["calls"]))

            found = await self.call(mcp, "search_remote_support", query="process", kind="problem")
            self.assertEqual(found["provider"], "rdr")
            self.assertTrue(found["articles"])
            article = await self.call(
                mcp, "read_remote_support_article", article_id=found["articles"][0]["article_id"],
            )
            self.assertEqual(article["provider"], "rdr")
            self.assertIn("body", article)
            outcome = await self.call(
                mcp, "report_remote_support_outcome", outcome="resolved",
                attempted_article_ids=[article["article_id"]],
            )
            self.assertTrue(outcome["recorded"])
            self.assertTrue(Path(outcome["path"]).exists())

            for tool, args in (
                ("review_device_call", {"tool_name": "start_process", "arguments": {}}),
                ("set_config_value", {"key": "defaultShell", "value": "/bin/sh"}),
                ("shutdown", {}),
                ("write_pdf", {"path": "x.pdf", "content": "# x"}),
            ):
                self.assertIn("[unsupported]", await self.call_error(mcp, tool, **args))

    async def test_start_process_shell_and_timeout_aliases(self) -> None:
        async with self.session() as mcp:
            started = await self.call(
                mcp, "start_process", deviceId="lab", execution_id="compat-shell",
                command="printf shell", shell="/bin/sh", timeout_ms=1000, wait_seconds=0,
            )
            page = await self.call(
                mcp, "read_process_output", deviceId="lab",
                execution_id=started["process"]["execution_id"],
                cursor=0, timeout_ms=1000,
            )
            self.assertIn("shell", page["text"])
            await self.call(mcp, "force_terminate", deviceId="lab",
                            execution_id=started["process"]["execution_id"],
                            epoch=started["process"]["epoch"])


if __name__ == "__main__":
    unittest.main()
