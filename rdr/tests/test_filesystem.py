from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from rdr import connection
from rdr.client import RDRClient, RDRClientError
from rdr.runtime import RDRServer


class FilesystemTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.server = RDRServer("127.0.0.1", 0, ("fs-test",))
        await self.server.set_enabled(True)
        self.addAsyncCleanup(self.server.close)
        self.client = RDRClient("127.0.0.1", self.server.listener.sockets[0].getsockname()[1], "fs-test")
        await self.client.connect()
        self.addAsyncCleanup(self.client.close)

    async def test_large_file_line_offset_tail_and_lossless_cursor(self):
        path = self.root / "空 格 & % file.txt"
        prefix = b"0123456789\r\n" * 100_000
        suffix = "a💡é\n最後\nno newline".encode("utf-8")
        path.write_bytes(prefix + suffix)
        read = self.client.filesystem
        page = await read("read", path=str(path), offset=100_000, max_bytes=4)
        self.assertEqual((page["start_cursor"], page["text"], page["truncated"]), (len(prefix), "a", True))
        chunks = [page["text"]]
        while page["next_cursor"] is not None:
            page = await read("read", path=str(path), cursor=page["next_cursor"], revision=page["revision"], max_bytes=4)
            chunks.append(page["text"])
        self.assertEqual("".join(chunks).encode("utf-8"), suffix)
        tail = await read("read", path=str(path), offset=-2, length=1)
        self.assertEqual((tail["start_line"], tail["total_lines"], tail["text"]), (100_001, 100_003, "最後\n"))
        eof = await read("read", path=str(path), cursor=len(prefix) + len(suffix))
        self.assertEqual((eof["bytes"], eof["next_cursor"]), (0, None))
        for cursor in (len(prefix) + len(suffix) + 1, 1 << 70):
            with self.assertRaises(RDRClientError) as error:
                await read("read", path=str(path), cursor=cursor)
            self.assertEqual(error.exception.code, "invalid_cursor")
        path.write_bytes(prefix)
        with self.assertRaisesRegex(RDRClientError, "changed") as conflict:
            await read("read", path=str(path), cursor=5, revision=page["revision"])
        self.assertEqual(conflict.exception.code, "conflict")

    async def test_read_length_and_eof_cursor_boundaries(self):
        path = self.root / "lines"
        path.write_bytes(b"abc\nsecond\n")

        async def read(**args):
            return await self.client.filesystem("read", path=str(path), **args)

        first = await read(length=1, max_bytes=4)
        self.assertEqual((first["text"], first["truncated"], first["next_cursor"]), ("abc\n", False, 4))
        empty = await read(length=0)
        self.assertEqual((empty["bytes"], empty["next_cursor"]), (0, None))
        eof = await read(cursor=11)
        self.assertEqual((eof["text"], eof["truncated"], eof["next_cursor"]), ("", False, None))
        with self.assertRaises(RDRClientError) as error:
            await read(cursor=12)
        self.assertEqual(error.exception.code, "invalid_cursor")

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux procfs and sysfs")
    async def test_virtual_files_page_to_actual_eof_without_process(self):
        for filename, budget in (
            ("/proc/version", 16),
            ("/proc/sys/kernel/pid_max", 4),
            ("/sys/devices/system/cpu/online", 4),
        ):
            path = Path(filename)
            with self.subTest(path=path):
                if not path.is_file():
                    self.skipTest(f"{path} is unavailable")
                expected = path.read_bytes()
                self.assertNotEqual(len(expected), path.stat().st_size)
                cursor, revision, data = None, None, b""
                for _ in range(len(expected) + 1):
                    page = await self.client.filesystem(
                        "read", path=str(path), cursor=cursor, revision=revision, max_bytes=budget
                    )
                    data += page["text"].encode("utf-8")
                    self.assertEqual(page["start_cursor"], cursor or 0)
                    self.assertEqual(page["bytes"], len(page["text"].encode("utf-8")))
                    if page["next_cursor"] is None:
                        self.assertFalse(page["truncated"])
                        break
                    self.assertGreater(page["next_cursor"], cursor or 0)
                    self.assertLessEqual(page["bytes"], budget)
                    cursor, revision = page["next_cursor"], page["revision"]
                self.assertEqual(data, expected)
                eof = await self.client.filesystem("read", path=str(path), cursor=len(expected))
                self.assertEqual((eof["bytes"], eof["next_cursor"]), (0, None))
                with self.assertRaises(RDRClientError) as error:
                    await self.client.filesystem("read", path=str(path), cursor=len(expected) + 1)
                self.assertEqual(error.exception.code, "invalid_cursor")
                info = await self.client.filesystem("stat", path=str(path))
                self.assertEqual((info["lines"], info["lines_complete"]), (expected.count(b"\n"), True))
        self.assertEqual(await self.client.list_processes(), [])

    async def test_stat_line_count_reports_completeness(self):
        path = self.root / "data"
        limit = 1 << 20
        exact = b"a\n" * (limit // 2)
        for data, complete in ((exact, True), (exact + b"b", False), (b"\0", False)):
            path.write_bytes(data)
            info = await self.client.filesystem("stat", path=str(path))
            self.assertEqual((info["type"], info["size"], info["lines_complete"]), ("file", len(data), complete))
            self.assertEqual(info.get("lines"), limit // 2 if complete else None)
        with patch("rdr.filesystem.regular_file", side_effect=PermissionError):
            info = await self.client.filesystem("stat", path=str(path))
        self.assertEqual((info["type"], info["size"], info["lines_complete"]), ("file", 1, False))
        self.assertNotIn("lines", info)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux procfs")
    async def test_size_zero_virtual_file_still_has_a_stat_inspection_limit(self):
        path = Path("/proc/kallsyms")
        try:
            with path.open("rb") as src:
                if path.stat().st_size != 0 or len(src.read((1 << 20) + 1)) <= 1 << 20:
                    self.skipTest("procfs has no sufficiently large size-zero fixture")
        except OSError:
            self.skipTest(f"{path} is unavailable")
        info = await self.client.filesystem("stat", path=str(path))
        self.assertFalse(info["lines_complete"])
        self.assertNotIn("lines", info)
        page = await self.client.filesystem("read", path=str(path), max_bytes=128)
        self.assertIsNone(page["total_lines"])
        self.assertEqual((page["bytes"], page["next_cursor"]), (128, 128))

    async def test_batch_listing_binary_and_atomic_integrity(self):
        root = self.root / "test dir"
        await self.client.filesystem("mkdir", path=str(root))
        path = str(root / "a")
        await self.client.write_file(path, b"before\n")
        await self.client.write_file(path, b"\0after", mode="append")
        batch = await self.client.filesystem("read_many", paths=[path, str(root / "missing")])
        self.assertTrue(batch["files"][0]["binary"])
        self.assertEqual(batch["files"][1]["code"], "not_found")
        with self.assertRaises(RDRClientError) as error:
            await self.client._call("fs.v1", {"type": "fs.write", "args": {
                "path": path, "size": 7, "sha256": hashlib.sha256(b"different").hexdigest(),
            }}, b"corrupt")
        self.assertEqual(error.exception.code, "integrity")
        self.assertEqual(Path(path).read_bytes(), b"before\n\0after")
        self.assertEqual([f.name for f in root.iterdir()], ["a"])
        with self.assertRaises(RDRClientError) as error:
            await self.client.filesystem("read", path=str(root))
        self.assertEqual(error.exception.code, "invalid")
        dest = str(root / "b")
        await self.client.filesystem("move", source=path, destination=dest)
        await self.client.write_file(path, b"same same")
        with self.assertRaises(RDRClientError) as error:
            await self.client.filesystem("edit", path=path, old="same", new="new")
        self.assertEqual(error.exception.code, "conflict")
        self.assertEqual(Path(path).read_bytes(), b"same same")
        first = await self.client.filesystem("list", path=str(root), max_entries=1)
        second = await self.client.filesystem("list", path=str(root), max_entries=1, cursor=first["next_cursor"])
        self.assertEqual({item["path"] for item in first["entries"] + second["entries"]}, {"a", "b"})
        self.assertFalse(second["truncated"])
        self.assertIsNone(second["next_cursor"])

    async def test_search_uses_argv_and_retained_output(self):
        directory = self.root / "含 空格 % &"
        directory.mkdir()
        path = directory / "résumé.py"
        path.write_text("prefix\nmarker é value\n", encoding="utf-8")
        (directory / "skipped.py").write_bytes(b"x" * (1 << 20) + b"\nmarker \xc3\xa9 after long line\n")
        record = await self.client.start_search(
            "search-test", path=str(directory), pattern="marker é", search_type="content"
        )
        self.assertEqual(record["command"], "fs.search")
        found, cursor = b"", 0
        for _ in range(10):
            meta, data = await self.client.read_process("search-test", cursor=cursor, wait=2, epoch=record["epoch"])
            found += data
            cursor = meta["next"]
            if meta["eof"]:
                break
        self.assertTrue(meta["eof"])
        self.assertEqual(meta["exit_code"], 0)
        match, summary = map(json.loads, found.splitlines())
        self.assertEqual((match["path"], match["line"], match["text"]), (str(path), 2, "marker é value"))
        self.assertEqual((summary["count"], summary["skipped"]), (1, 1))

    async def test_slow_fs_admission_does_not_block_runtime_and_disconnect_cancels(self):
        release = threading.Event()
        started = threading.Event()
        cancelled = threading.Event()
        remaining = connection.FS_CONCURRENCY
        count_lock = threading.Lock()

        def slow_read(op, args, data, stop):
            nonlocal remaining
            with count_lock:
                remaining -= 1
                if not remaining:
                    started.set()
            while not release.wait(0.01):
                if stop.is_set():
                    cancelled.set()
                    break
            return b"{}"

        with patch.object(connection, "dispatch_fs", slow_read):
            tasks = [
                asyncio.create_task(self.client.filesystem("read", path=str(self.root)))
                for _ in range(connection.FS_CONCURRENCY)
            ]
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                await asyncio.wait_for(self.client.get_identity(), 1)
                with self.assertRaises(RDRClientError) as error:
                    await self.client.filesystem("read", path=str(self.root))
                self.assertEqual(error.exception.code, "busy")
                await self.client.close()
                self.assertTrue(await asyncio.to_thread(cancelled.wait, 3))
            finally:
                release.set()
                await asyncio.gather(*tasks, return_exceptions=True)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX named pipes")
    async def test_fifo_is_refused_without_blocking(self):
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(RDRClientError) as error:
            await asyncio.wait_for(self.client.filesystem("read", path=str(fifo)), 1)
        self.assertEqual(error.exception.code, "invalid")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX named pipes")
    def test_stat_does_not_open_an_unwritten_fifo(self):
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        script = (
            "import sys, threading; from rdr.filesystem import dispatch_fs; "
            "sys.stdout.buffer.write(dispatch_fs('stat', {'path': sys.argv[1]}, b'', threading.Event()))"
        )
        info = json.loads(subprocess.check_output([sys.executable, "-c", script, str(fifo)], timeout=5))
        self.assertEqual(info["type"], "fifo")
        self.assertNotIn("lines", info)
        self.assertNotIn("lines_complete", info)

    async def test_fresh_cli_processes_share_native_api(self):
        access = self.root / "device.json"
        access.write_text(json.dumps({"tokens": [self.client.token]}), encoding="utf-8")
        endpoint = f"{self.client.host}:{self.client.port}"
        path = self.root / "旧 文件.txt"
        executable = Path(sysconfig.get_path("scripts")) / ("rdr.exe" if os.name == "nt" else "rdr")
        command = [str(executable)] if os.environ.get("RDR_EXPECT_INSTALLED") == "1" else [sys.executable, "-m", "rdr.cli"]

        async def cli(*args: str, input: bytes | None = None):
            proc = await asyncio.create_subprocess_exec(
                *command, *args, "--access-config", str(access),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(input), 10)
            self.assertEqual(proc.returncode, 0, stderr)
            return json.loads(stdout)

        doctor = await cli("doctor", endpoint)
        self.assertIn("fs.v1", doctor["capabilities"])
        self.assertEqual(doctor["epoch"], self.client.epoch)
        await cli("fs", "write", endpoint, str(path), input="旧值\n".encode())
        await cli("fs", "edit", endpoint, str(path), "旧值", "新值")
        result = await cli("fs", "read", endpoint, str(path))
        self.assertEqual(result["text"], "新值\n")
        self.assertEqual(path.read_bytes(), "新值\n".encode())

    async def test_missing_capability_is_explicit(self):
        self.client.capabilities = self.client.capabilities - {"fs.v1"}
        with self.assertRaises(RDRClientError) as error:
            await self.client.filesystem("stat", path=str(self.root))
        self.assertEqual(error.exception.code, "unsupported")
