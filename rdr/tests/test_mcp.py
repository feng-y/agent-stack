from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:  # optional extra
    ClientSession = None

import rdr
from rdr.client import RDRClient
from rdr.server import RDRServer

from agent_scenario import run_agent_scenario
from test_platform import shell

# Children import the same rdr as this process: src in a dev run, site-packages in build.sh.
PACKAGE = Path(rdr.__file__).resolve().parent
PACKAGE_ROOT = str(PACKAGE.parent)


@unittest.skipIf(ClientSession is None, "optional MCP dependency not installed")
class StdioMCPTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = RDRServer("127.0.0.1", 0, ("mcp-secret",))
        await self.server.set_enabled(True)
        self.port = self.server.listener.sockets[0].getsockname()[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    async def asyncTearDown(self) -> None:
        await self.server.close()
        self.tmp.cleanup()

    @asynccontextmanager
    async def session(self, *devices: str):
        env = {**os.environ, "RDR_TOKEN": "mcp-secret", "PYTHONPATH": PACKAGE_ROOT}
        argv = ["-m", "rdr.mcp_adapter"]
        for device in devices or (f"lab=127.0.0.1:{self.port}",):
            argv += ["--device", device]
        params = StdioServerParameters(command=sys.executable, args=argv, env=env)
        async with stdio_client(params) as (read, write):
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

    async def test_agent_scenario(self) -> None:
        await run_agent_scenario(self.session, self.root / "agent fixture", "lab")

    PNG = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAQAAAADAQAAAACcj5NrAAAABGdBTUEAALGPC/xhBQAAACBjSFJN"
        "AAB6JgAAgIQAAPoAAACA6AAAdTAAAOpgAAA6mAAAF3CculE8AAAAAmJLR0QAAd2KE6QAAAAHdElN"
        "RQfqDAsPOwPHHQH7AAAADElEQVQI12P4wACEAAh2AtHUhx4MAAAAJXRFWHRkYXRlOmNyZWF0ZQAy"
        "MDI2LTEyLTExVDE1OjU5OjAzKzAwOjAwevqUZwAAACV0RVh0ZGF0ZTptb2RpZnkAMjAyNi0xMi0x"
        "MVQxNTo1OTowMyswMDowMAunLNsAAAAASUVORK5CYII="
    )
    JPEG = base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkI"
        "CQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAADAAQBAREA/8QAFAABAAAAAAAA"
        "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="
    )

    async def test_read_image_returns_image_content_and_keeps_text_reads(self) -> None:
        (self.root / "shot.png").write_bytes(self.PNG)
        (self.root / "shot.jpg").write_bytes(self.JPEG)

        async with self.session() as mcp:
            for name, mime, fmt, data in (
                ("shot.png", "image/png", "png", self.PNG),
                ("shot.jpg", "image/jpeg", "jpeg", self.JPEG),
            ):
                reply = await mcp.call_tool(
                    "read_image", {"device": "lab", "path": str(self.root / name)}
                )
                self.assertFalse(reply.isError, reply)
                image, detail = reply.content
                self.assertEqual((image.type, image.mimeType), ("image", mime))
                self.assertEqual(base64.b64decode(image.data), data)
                meta = json.loads(detail.text)
                self.assertEqual((meta["format"], meta["bytes"]), (fmt, len(data)))
            reply = await mcp.call_tool(
                "read_file", {"device": "lab", "path": str(self.root / "shot.png")}
            )
            self.assertFalse(reply.isError, reply)
            image, detail = reply.content
            self.assertEqual((image.type, image.mimeType), ("image", "image/png"))
            self.assertEqual(base64.b64decode(image.data), self.PNG)
            meta = json.loads(detail.text)
            self.assertEqual((meta["source"], meta["format"]), ("file", "png"))
            (self.root / "note.txt").write_text("hello")
            read = await self.call(mcp, "read_file", device="lab", path=str(self.root / "note.txt"))
            self.assertEqual((read["text"], read["start_line"]), ("hello", 0))
            self.assertIn("[unsupported]", await self.call_error(
                mcp, "read_image", device="lab", path=str(self.root / "note.txt")))
            (self.root / "huge.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * (8 << 20))
            self.assertIn("[limit]", await self.call_error(
                mcp, "read_image", device="lab", path=str(self.root / "huge.png")))

    async def test_read_file_url_text_html_json_image_and_limits(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        png = self.PNG

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/text")
                    self.end_headers()
                    return
                if self.path == "/text":
                    body, content_type = b"hello\nworld\n", "text/plain"
                elif self.path == "/html":
                    body, content_type = b"<h1>hello</h1>\n", "text/html"
                elif self.path == "/json":
                    body, content_type = b'{"ok": true}\n', "application/json"
                elif self.path == "/image.png":
                    body, content_type = png, "image/png"
                elif self.path == "/binary":
                    body, content_type = b"a\0b", "application/octet-stream"
                elif self.path == "/large":
                    body, content_type = b"x" * ((8 << 20) + 1), "text/plain"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"

        async with self.session() as mcp:
            for route, expected in (
                ("/text", "hello\nworld\n"),
                ("/html", "<h1>hello</h1>\n"),
                ("/json", '{"ok": true}\n'),
            ):
                result = await self.call(
                    mcp, "read_file", device="lab", path=base + route, isUrl=True,
                )
                self.assertEqual(result["text"], expected)
                self.assertEqual((result["source"], result["status"]), ("url", 200))
                self.assertIsNone(result["next_cursor"])
            redirected = await self.call(
                mcp, "read_file", device="lab", path=base + "/redirect", isUrl=True,
            )
            self.assertEqual(redirected["text"], "hello\nworld\n")
            sliced = await self.call(
                mcp, "read_file", device="lab", path=base + "/text", isUrl=True,
                offset=1, length=1,
            )
            self.assertEqual(sliced["text"], "world\n")
            reply = await mcp.call_tool(
                "read_file", {"device": "lab", "path": base + "/image.png", "isUrl": True}
            )
            self.assertFalse(reply.isError, reply)
            image, detail = reply.content
            self.assertEqual((image.type, image.mimeType), ("image", "image/png"))
            self.assertEqual(base64.b64decode(image.data), png)
            self.assertEqual(json.loads(detail.text)["source"], "url")
            self.assertIn("[limit]", await self.call_error(
                mcp, "read_file", device="lab", path=base + "/large", isUrl=True))
            self.assertIn("[unsupported]", await self.call_error(
                mcp, "read_file", device="lab", path=base + "/binary", isUrl=True))
            self.assertIn("[unavailable]", await self.call_error(
                mcp, "read_file", device="lab", path=base + "/missing", isUrl=True))
            self.assertIn("[invalid]", await self.call_error(
                mcp, "read_file", device="lab", path="ftp://example.test/x", isUrl=True))
            self.assertIn("[invalid]", await self.call_error(
                mcp, "read_file", device="lab", path=base + "/text", isUrl=True, cursor=1))

    async def test_tool_metadata_for_direct_adapter(self) -> None:
        async with self.session() as mcp:
            listed = (await mcp.list_tools()).tools
            by_name = {tool.name: tool for tool in listed}
            self.assertIn("read_image", by_name)
            self.assertTrue(by_name["list_agents"].annotations.readOnlyHint)
            self.assertTrue(by_name["inspect_agent"].annotations.readOnlyHint)
            self.assertFalse(by_name["send_agent_message"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_card"].annotations.readOnlyHint)
            self.assertFalse(by_name["approve_agent_request"].annotations.readOnlyHint)
            self.assertFalse(by_name["answer_agent_question"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_history"].annotations.readOnlyHint)
            self.assertTrue(by_name["search_agent_history"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_glance"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_resources"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_status"].annotations.readOnlyHint)
            self.assertTrue(by_name["list_agent_commands"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_helper_version"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_picture"].annotations.readOnlyHint)
            self.assertTrue(by_name["check_agent_resource"].annotations.readOnlyHint)
            self.assertFalse(by_name["prepare_agent_attachments"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_queue"].annotations.readOnlyHint)
            self.assertFalse(by_name["pull_agent_queue"].annotations.readOnlyHint)
            self.assertTrue(by_name["get_agent_queue_receipt"].annotations.readOnlyHint)
            self.assertTrue(all(tool.meta is None for tool in listed))
            self.assertTrue(by_name["read_image"].annotations.readOnlyHint)
            self.assertTrue(by_name["write_file"].annotations.destructiveHint)
            self.assertFalse(by_name["write_file"].annotations.readOnlyHint)
            self.assertEqual(await self.call(mcp, "get_account"), {"mode": "direct"})

    async def test_shared_herdr_remote_helper_and_device_scope(self) -> None:
        from unittest.mock import AsyncMock
        from rdr.mcp_tools import herdr_call, local_herdr_address
        from rdr.client import RDRClientError
        from mcp.server.fastmcp.exceptions import ToolError
        client = AsyncMock()
        client.exec.return_value = {"stdout": b'{"protocol":1,"ok":true,"result":{"agents":[]}}\n',
                                    "exit_code": 0}
        self.assertEqual(await herdr_call(client, ["list", "--local"]), {"agents": []})
        self.assertIn('"${RDR_HERDR_TOOLS:-herdr-tools}" list --local', client.exec.call_args.args[0])
        with self.assertRaises(ToolError):
            local_herdr_address("other/t1")
        client.exec.return_value = {"stdout": b'{"protocol":1,"ok":false,"error":{"code":"changed","message":"changed"}}\n',
                                    "exit_code": 1}
        with self.assertRaises(RDRClientError) as exc:
            await herdr_call(client, ["inspect", "t1"])
        self.assertEqual(exc.exception.code, "changed")

    @unittest.skipUnless(os.environ.get("RDR_RUN_HC") == "1" and shutil.which("hc"), "opt-in hc fixture")
    async def test_real_hc_fixture(self) -> None:
        hc = shutil.which("hc")
        name = f"rdr-test-{uuid.uuid4().hex[:10]}"
        fixture = "print('rdr-hc-ready', flush=True); print('answer:' + input(), flush=True)"
        calls = []

        async def run(mcp, *argv):
            execution_id = f"hc-{uuid.uuid4().hex}"
            started = await self.call(
                mcp, "start_process", device="lab", execution_id=execution_id,
                command=shell(hc, *argv), cwd=str(self.root), timeout_seconds=15, wait_seconds=0,
            )
            calls.append(argv[0])
            cursor, stdout = 0, ""
            for _ in range(30):
                page = await self.call(
                    mcp, "read_process_output", device="lab", execution_id=execution_id,
                    cursor=cursor, epoch=started["process"]["epoch"], wait_seconds=1,
                )
                calls.append("read_process_output")
                cursor, stdout = page["next"], stdout + page["text"]
                if page["eof"]:
                    self.assertEqual(page["exit_code"], 0, (argv, page, stdout))
                    return stdout
            self.fail(f"hc {argv[0]} did not finish")

        async with self.session() as mcp:
            try:
                await run(mcp, "run", "--bg", "--no-parent", "--name", name, "--cwd", str(self.root),
                          "--", sys.executable, "-u", "-c", fixture)
                self.assertIn(name, await run(mcp, "get", name))
                await run(mcp, "send", name, "rdr-hc-value")
                await run(mcp, "wait", name, "--timeout", "10")
                self.assertIn("answer:rdr-hc-value", await run(mcp, "read", name))
                self.assertIn('"exit_code":0', (await run(mcp, "get", name)).replace(" ", ""))
            finally:
                # Only this fixture's unique terminal can be removed.
                import subprocess
                for action in ("kill", "rm"):
                    subprocess.run([hc, action, name], capture_output=True, timeout=10)
        if destination := os.environ.get("RDR_SCENARIO_RESULTS"):
            with open(destination, "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"fixture": "hc", "success": True, "calls": calls}) + "\n")

    @unittest.skipIf(os.name == "nt", "legacy POSIX shell test")
    async def test_fresh_client_edits_searches_and_resumes_process(self) -> None:
        note = self.root / "notes" / "a.txt"
        async with self.session() as mcp:
            names = {tool.name for tool in (await mcp.list_tools()).tools}
            self.assertLessEqual(
                {"start_process", "read_process_output", "force_terminate", "edit_block", "start_search"},
                names,
            )
            config = await self.call(mcp, "get_config")
            self.assertEqual(config["rdr_package"], str(PACKAGE))  # the adapter runs the artifact under test
            devices = (await self.call(mcp, "list_devices"))["devices"]
            self.assertEqual(
                [(d["device"], d["online"], d["ready"]) for d in devices], [("lab", True, True)]
            )

            await self.call(mcp, "create_directory", device="lab", path=str(note.parent))
            await self.call(mcp, "write_file", device="lab", path=str(note), content="hello world\nsecond line\n")
            await self.call(mcp, "write_file", device="lab", path=str(note), content="third\n", mode="append")
            read = await self.call(mcp, "read_file", device="lab", path=str(note), offset=1)
            self.assertEqual(read["text"], "second line\nthird\n")
            self.assertEqual(read["total_lines"], 3)

            edited = await self.call(
                mcp, "edit_block", device="lab", path=str(note), old_string="world", new_string="rdr"
            )
            self.assertEqual(edited["replacements"], 1)
            refused = await self.call_error(
                mcp, "edit_block", device="lab", path=str(note), old_string="line", new_string="x",
                expected_replacements=3,
            )
            self.assertIn("[conflict]", refused)
            self.assertEqual(note.read_text(), "hello rdr\nsecond line\nthird\n")

            info = await self.call(mcp, "get_file_info", device="lab", path=str(note))
            self.assertEqual((info["type"], info["lines"]), ("file", 3))
            moved = self.root / "notes" / "b.txt"
            await self.call(mcp, "move_file", device="lab", source=str(note), destination=str(moved))
            listing = await self.call(mcp, "list_directory", device="lab", path=str(self.root))
            self.assertIn(os.path.join("notes", "b.txt"), [entry["path"] for entry in listing["entries"]])

            search = await self.call(
                mcp, "start_search", device="lab", path=str(self.root), pattern="RDR",
                search_type="content", wait_seconds=5,
            )
            search_id, results = search["search_id"], list(search["results"])
            while not search["finished"]:
                search = await self.call(
                    mcp, "get_more_search_results", device="lab", search_id=search_id,
                    cursor=search["next_cursor"],
                )
                results += search["results"]
            self.assertEqual([(r["path"], r["line"]) for r in results], [(str(moved), 1)])

            started = await self.call(
                mcp, "start_process", device="lab",
                command="sleep 0.5; echo compiled; echo warn >&2; exit 3",
                execution_id="mcp-build", wait_seconds=0,
            )
            self.assertEqual(started["process"]["state"], "running")
            doomed = await self.call(mcp, "start_process", device="lab", command="sleep 30", wait_seconds=0)
            stopped = await self.call(
                mcp, "force_terminate", device="lab", execution_id=doomed["process"]["execution_id"]
            )
            self.assertEqual(stopped["process"]["state"], "cancelled")

        # A new adapter process and MCP session resume by execution id.
        async with self.session() as mcp:
            output = await self.call(
                mcp, "read_process_output", device="lab", execution_id="mcp-build", wait_seconds=5
            )
            while not output["eof"]:
                output = await self.call(
                    mcp, "read_process_output", device="lab", execution_id="mcp-build",
                    cursor=output["next"], wait_seconds=5,
                )
            record = (await self.call(mcp, "get_process", device="lab", execution_id="mcp-build"))["process"]
            self.assertEqual((record["state"], record["exit_code"]), ("exited", 3))
            self.assertTrue(
                (await self.call(mcp, "read_process_output", device="lab", execution_id="mcp-build"))["text"]
                .endswith("compiled\n")
            )
            usage = await self.call(mcp, "get_usage_stats")
            self.assertEqual(usage["calls"]["read_process_output"], 2 + (output["start"] > 0))
            recent = (await self.call(mcp, "get_recent_tool_calls"))["calls"]
            self.assertTrue(all("elapsed_ms" in call and "content" not in call for call in recent))

    @unittest.skipIf(os.name == "nt", "legacy POSIX shell test")
    async def test_interactive_stdin_and_error_categories(self) -> None:
        async with self.session(f"lab=127.0.0.1:{self.port}", "gone=127.0.0.1:1") as mcp:
            started = await self.call(
                mcp, "start_process", device="lab", command="cat", stdin=True, wait_seconds=0
            )
            execution_id = started["process"]["execution_id"]
            echoed = await self.call(
                mcp, "interact_with_process", device="lab", execution_id=execution_id,
                input="ping\n", cursor=0, wait_seconds=5,
            )
            self.assertEqual(echoed["text"], "ping\n")
            await self.call(mcp, "close_process_stdin", device="lab", execution_id=execution_id)

            devices = {d["device"]: d for d in (await self.call(mcp, "list_devices"))["devices"]}
            self.assertEqual((devices["gone"]["online"], devices["lab"]["online"]), (False, True))
            offline = await self.call_error(mcp, "read_file", device="gone", path="/etc/hostname")
            self.assertIn("[offline]", offline)
            missing = await self.call_error(mcp, "get_process", device="lab", execution_id="never")
            self.assertIn("[not_found]", missing)
            unknown = await self.call_error(mcp, "list_processes", device="nowhere")
            self.assertIn("[not_found]", unknown)

    @unittest.skipIf(os.name == "nt", "legacy POSIX shell test")
    async def test_stopped_search_finishes_and_pages_keep_characters_whole(self) -> None:
        client = RDRClient("127.0.0.1", self.port, "mcp-secret")
        await client.connect()
        try:
            # A search process that never prints its summary line: cancelled mid-line.
            await client.start_process("printf '{\"path\": \"a\"}\\n{\"pa'; sleep 30", execution_id="search-stuck")
            await client.start_process("printf '\\303\\251\\303\\251'", execution_id="utf8")
        finally:
            await client.close()
        async with self.session() as mcp:
            page = await self.call(
                mcp, "get_more_search_results", device="lab", search_id="search-stuck", cursor=0, wait_seconds=5
            )
            self.assertEqual((page["results"], page["finished"]), ([{"path": "a"}], False))
            pending = await self.call(
                mcp, "get_more_search_results", device="lab", search_id="search-stuck",
                cursor=page["next_cursor"], wait_seconds=0,
            )
            self.assertEqual((pending["results"], pending["next_cursor"], pending["finished"]),
                             ([], page["next_cursor"], False))
            stopped = await self.call(mcp, "stop_search", device="lab", search_id="search-stuck")
            self.assertEqual(stopped["state"], "cancelled")
            page = await self.call(
                mcp, "get_more_search_results", device="lab", search_id="search-stuck",
                cursor=page["next_cursor"], wait_seconds=5,
            )
            self.assertEqual((page["finished"], page["summary"], page["state"]), (True, None, "cancelled"))
            self.assertTrue(page["truncated"])

            # "éé" is 4 bytes; a 3-byte page ends inside the second character.
            first = await self.call(
                mcp, "read_process_output", device="lab", execution_id="utf8", max_bytes=3, wait_seconds=5
            )
            self.assertEqual((first["text"], first["next"], first["replaced_invalid_utf8"]), ("é", 2, False))
            rest = await self.call(
                mcp, "read_process_output", device="lab", execution_id="utf8", cursor=first["next"], wait_seconds=5
            )
            self.assertEqual((rest["text"], rest["eof"]), ("é", True))
            # A page that is one unfinished character returns nothing, not a replacement.
            tiny = await self.call(
                mcp, "read_process_output", device="lab", execution_id="utf8", cursor=2, max_bytes=1, wait_seconds=5
            )
            self.assertEqual((tiny["text"], tiny["next"], tiny["replaced_invalid_utf8"]), ("", 2, False))

    async def test_search_paging_signals_oversize_records_and_evicted_prefixes(self) -> None:
        async def publish(search_id: str, script: str):
            handle, _ = await self.server.start_process(search_id, {"argv": [sys.executable, "-c", script]})
            await asyncio.wait_for(handle.done.wait(), 5)

        await publish("search-oversize", 'print("x" * (256 * 1024))')
        suffix = b'{"path":"fragment"}\n{"path":"full"}\n{"done":true}\n'
        self.server.limits["process_history_bytes"] = len(suffix)
        await publish("search-evicted", f"import sys; sys.stdout.buffer.write({b'prefix' + suffix!r})")
        await publish("search-malformed", 'print("null"); print(\'{"done":true}\')')
        async with self.session() as mcp:
            error = await self.call_error(
                mcp, "get_more_search_results", device="lab", search_id="search-oversize", cursor=0
            )
            self.assertIn("[limit]", error)
            page = await self.call(mcp, "get_more_search_results", device="lab", search_id="search-evicted", cursor=0)
            self.assertEqual((page["results"], page["next_cursor"]), ([{"path": "full"}], len(b"prefix" + suffix)))
            self.assertEqual((page["truncated"], page["finished"]), (True, True))
            page = await self.call(mcp, "get_more_search_results", device="lab", search_id="search-malformed", cursor=0)
            self.assertEqual((page["results"], page["truncated"], page["finished"]), ([], True, True))

    def test_epoch_bindings_are_bounded(self) -> None:
        from rdr import mcp_tools

        tools = mcp_tools.RDRTools(devices=None)
        for i in range(mcp_tools._MAX_EPOCHS + 1):
            tools.remember("lab", {"execution_id": f"run-{i}", "epoch": "e"})
        self.assertEqual(len(tools.epochs), mcp_tools._MAX_EPOCHS)
        self.assertIsNone(tools.epoch_for("lab", "run-0", None))
        self.assertEqual(tools.epoch_for("lab", f"run-{mcp_tools._MAX_EPOCHS}", None), "e")



if __name__ == "__main__":
    unittest.main()
