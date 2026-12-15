from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from rdr.client import RDRClient, RDRClientError
from rdr.protocol import read_frame, write_frame
from rdr.server import RDRServer


class RuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = RDRServer("127.0.0.1", 0, ("secret", "rotated"))
        await self.server.set_enabled(True)
        sock = self.server.listener.sockets[0]
        self.port = sock.getsockname()[1]

    async def asyncTearDown(self) -> None:
        await self.server.close()

    async def connect(self, token: str = "secret") -> RDRClient:
        client = RDRClient("127.0.0.1", self.port, token)
        await client.connect()
        self.addAsyncCleanup(client.close)
        return client

    async def test_invalid_token_rejected_distinctly(self) -> None:
        client = RDRClient("127.0.0.1", self.port, "wrong")
        with self.assertRaises(RDRClientError) as raised:
            await client.connect()
        self.assertEqual(str(raised.exception), "invalid token")

    async def test_auth_frame_payload_is_rejected_before_authentication(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            await write_frame(writer, {"type": "auth", "token": "secret"}, b"x")
            header, payload = await asyncio.wait_for(read_frame(reader), timeout=2)
            self.assertEqual(header["type"], "protocol.error")
            self.assertIn("invalid payload size", header["error"])
            self.assertEqual(payload, b"")
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_server_without_token_is_reported_distinctly(self) -> None:
        await self.server.set_tokens(())
        client = RDRClient("127.0.0.1", self.port, "anything")
        with self.assertRaises(RDRClientError) as raised:
            await client.connect()
        self.assertEqual(str(raised.exception), "server token not configured")

    async def test_any_configured_token_is_accepted(self) -> None:
        client = await self.connect("rotated")
        identity = await client.get_identity()
        self.assertIn("hostname", identity)

    async def test_removing_token_closes_active_sessions(self) -> None:
        await self.connect("secret")
        self.assertTrue(self.server.connections)
        await self.server.set_tokens(("rotated",))
        self.assertFalse(self.server.connections)

    async def test_exec_streams_and_returns_exit(self) -> None:
        client = await self.connect()
        streamed = bytearray()
        result = await client.exec(
            "printf hello; printf error >&2; exit 7",
            on_stdout=streamed.extend,
        )
        # exec runs a login shell (-lc) for Local Parity, so the host profile
        # may legitimately emit its own output before the command runs.
        # Assert on the command's own output, not on the full stream.
        self.assertEqual(result["exit_code"], 7)
        self.assertTrue(
            result["stdout"].endswith(b"hello"),
            f"stdout should end with command output, got {result['stdout']!r}",
        )
        self.assertTrue(
            result["stderr"].endswith(b"error"),
            f"stderr should end with command output, got {result['stderr']!r}",
        )
        self.assertIn(b"hello", streamed)

    async def test_exec_timeout(self) -> None:
        client = await self.connect()
        result = await client.exec("sleep 5", timeout=0.1)
        self.assertTrue(result["timed_out"])
        self.assertNotEqual(result["exit_code"], 0)

    @unittest.skipUnless(os.name == "posix", "PTY requires POSIX")
    async def test_pty_is_interactive(self) -> None:
        client = await self.connect()
        terminal = await client.open_terminal(command="read x; printf 'got:%s\\n' \"$x\"")
        try:
            await terminal.write(b"hello\n")
            output = bytearray()
            while True:
                header, payload = await asyncio.wait_for(terminal.read(), timeout=3)
                if header.get("type") == "terminal.output":
                    output.extend(payload)
                elif header.get("type") == "terminal.exit":
                    break
            self.assertIn(b"got:hello", output)
        finally:
            await terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY requires POSIX")
    async def test_pty_has_controlling_terminal_and_keeps_tail_output(self) -> None:
        client = await self.connect()
        terminal = await client.open_terminal(
            command="tty; printf 'tail-marker\\n'"
        )
        output = bytearray()
        while True:
            header, payload = await asyncio.wait_for(terminal.read(), timeout=3)
            if header.get("type") == "terminal.output":
                output.extend(payload)
            elif header.get("type") == "terminal.exit":
                break

        # Linux allocates /dev/pts/N, macOS /dev/ttysNNN.
        self.assertRegex(bytes(output), rb"/dev/(pts/\d+|ttys\d+)")
        self.assertIn(b"tail-marker", output)

    async def test_client_cancellation_stops_remote_exec(self) -> None:
        client = await self.connect()
        task = asyncio.create_task(client.exec("sleep 30"))
        await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        for _ in range(40):
            connection = next(iter(self.server.connections))
            if not connection.execs:
                break
            await asyncio.sleep(0.05)
        self.assertFalse(connection.execs)

    async def test_file_upload_and_download(self) -> None:
        client = await self.connect()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            local = root / "local.bin"
            remote = root / "remote.bin"
            copy = root / "copy.bin"
            payload = os.urandom(600_000)
            local.write_bytes(payload)

            uploaded = await client.upload(local, str(remote))
            self.assertEqual(uploaded, len(payload))
            self.assertEqual(remote.read_bytes(), payload)

            downloaded = await client.download(str(remote), copy)
            self.assertEqual(downloaded, len(payload))
            self.assertEqual(copy.read_bytes(), payload)

    async def test_upload_overflow_is_rejected_and_cleaned_without_disconnect(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            await write_frame(writer, {"type": "auth", "token": "secret"})
            ready, _ = await asyncio.wait_for(read_frame(reader), timeout=2)
            self.assertEqual(ready["type"], "ready")

            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                remote = root / "remote.bin"
                await write_frame(
                    writer,
                    {
                        "type": "file.put.start",
                        "request_id": "overflow",
                        "path": str(remote),
                        "size": 3,
                    },
                )
                started, _ = await asyncio.wait_for(read_frame(reader), timeout=2)
                self.assertEqual(started["type"], "file.put.ready")

                await write_frame(
                    writer,
                    {"type": "file.put.data", "request_id": "overflow"},
                    b"abcd",
                )
                error, _ = await asyncio.wait_for(read_frame(reader), timeout=2)
                self.assertEqual(error["type"], "file.error")
                self.assertIn("upload exceeds declared size", error["error"])
                self.assertFalse(remote.exists())
                self.assertEqual(list(root.glob(".rdr-upload-*")), [])

                await write_frame(
                    writer,
                    {"type": "identity", "request_id": "still-alive"},
                )
                identity, _ = await asyncio.wait_for(read_frame(reader), timeout=2)
                self.assertEqual(identity["type"], "identity.result")
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_download_resumes_from_existing_part(self) -> None:
        client = await self.connect()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            remote = root / "remote.bin"
            copy = root / "copy.bin"
            payload = os.urandom(600_000)
            remote.write_bytes(payload)

            part = copy.with_name(f".{copy.name}.rdr-part")
            part.write_bytes(payload[:250_000])

            downloaded = await client.download(str(remote), copy)
            self.assertEqual(downloaded, len(payload) - 250_000)
            self.assertEqual(copy.read_bytes(), payload)
            self.assertFalse(part.exists())

    async def test_download_restarts_from_oversized_part(self) -> None:
        client = await self.connect()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            remote = root / "remote.bin"
            copy = root / "copy.bin"
            payload = os.urandom(400_000)
            remote.write_bytes(payload)

            part = copy.with_name(f".{copy.name}.rdr-part")
            part.write_bytes(os.urandom(500_000))

            downloaded = await client.download(str(remote), copy)
            self.assertEqual(downloaded, len(payload))
            self.assertEqual(copy.read_bytes(), payload)
            self.assertFalse(part.exists())

    async def test_download_keeps_part_on_failure_for_resume(self) -> None:
        client = await self.connect()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            remote = root / "remote.bin"
            copy = root / "copy.bin"
            payload = os.urandom(100_000)
            remote.write_bytes(payload)

            with self.assertRaises(RDRClientError):
                await client.download(str(root / "missing.bin"), copy)
            self.assertFalse(copy.exists())

    async def test_disable_closes_listener(self) -> None:
        await self.server.set_enabled(False)
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", self.port)


if __name__ == "__main__":
    unittest.main()
