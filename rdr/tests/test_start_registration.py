"""Process-start registration windows: a dropped request vs a lost reply."""

from __future__ import annotations

import asyncio
import json
import shlex
import struct
import tempfile
import unittest
from pathlib import Path

from rdr.client import RDRClient, RDRClientError
from rdr.protocol import read_frame, write_frame
from rdr.server import RDRServer

TOKEN = "registration-secret"


class StartRegistrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = RDRServer("127.0.0.1", 0, (TOKEN,))
        await self.server.set_enabled(True)
        self.port = self.server.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        await self.server.close()

    async def raw_ready(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        await write_frame(writer, {"type": "auth", "token": TOKEN})
        ready, _ = await asyncio.wait_for(read_frame(reader), timeout=2)
        self.assertEqual(ready["type"], "ready")
        return reader, writer, ready["epoch"]

    async def client(self) -> RDRClient:
        client = RDRClient("127.0.0.1", self.port, TOKEN)
        await client.connect()
        return client

    async def test_dropped_before_registration_is_not_found(self) -> None:
        _, writer, epoch = await self.raw_ready()
        # The header declares one payload byte that is never sent; the runtime
        # cannot complete read_frame, so process.start is never dispatched.
        header = {
            "type": "process.start", "execution_id": "partial-start",
            "command": "printf partial", "epoch": epoch, "payload_size": 1,
        }
        raw = json.dumps(header, separators=(",", ":")).encode()
        writer.write(struct.pack("!I", len(raw)))
        writer.write(raw)
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.2)

        client = await self.client()
        try:
            with self.assertRaises(RDRClientError) as raised:
                await client.get_process("partial-start", epoch=epoch)
            self.assertEqual(raised.exception.code, "not_found")
        finally:
            await client.close()

    async def test_lost_reply_after_registration_is_recoverable(self) -> None:
        _, writer, epoch = await self.raw_ready()
        await write_frame(
            writer,
            {"type": "process.start", "execution_id": "registered-start",
             "command": "printf registered", "epoch": epoch},
        )
        writer.close()
        await writer.wait_closed()

        client = await self.client()
        try:
            record = None
            for _ in range(50):
                try:
                    record = await client.get_process("registered-start", epoch=epoch)
                    break
                except RDRClientError as exc:
                    if exc.code != "not_found":
                        raise
                    await asyncio.sleep(0.1)
            self.assertIsNotNone(record, "runtime did not register the complete start frame")
            self.assertEqual(record["execution_id"], "registered-start")
        finally:
            await client.close()


    async def test_retry_with_same_id_after_dropped_start_runs_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "side-effect"
            command = f"printf once >> {shlex.quote(str(marker))}"
            _, writer, epoch = await self.raw_ready()
            header = {
                "type": "process.start", "execution_id": "retry-start",
                "command": command, "epoch": epoch, "payload_size": 1,
            }
            raw = json.dumps(header, separators=(",", ":")).encode()
            writer.write(struct.pack("!I", len(raw)))
            writer.write(raw)
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            await asyncio.sleep(0.2)

            client = await self.client()
            try:
                with self.assertRaises(RDRClientError) as raised:
                    await client.get_process("retry-start", epoch=epoch)
                self.assertEqual(raised.exception.code, "not_found")

                record = await client.start_process(command, execution_id="retry-start", epoch=epoch)
                self.assertEqual(record["execution_id"], "retry-start")
                for _ in range(50):
                    if marker.exists():
                        break
                    await asyncio.sleep(0.1)
                self.assertEqual(marker.read_text(), "once")
            finally:
                await client.close()

    async def test_retry_after_lost_reply_does_not_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "side-effect"
            command = f"printf once >> {shlex.quote(str(marker))}"
            _, writer, epoch = await self.raw_ready()
            await write_frame(
                writer,
                {"type": "process.start", "execution_id": "retry-lost",
                 "command": command, "epoch": epoch},
            )
            writer.close()
            await writer.wait_closed()

            client = await self.client()
            try:
                record = None
                for _ in range(50):
                    try:
                        record = await client.get_process("retry-lost", epoch=epoch)
                        break
                    except RDRClientError as exc:
                        if exc.code != "not_found":
                            raise
                        await asyncio.sleep(0.1)
                self.assertIsNotNone(record)
                await client.start_process(command, execution_id="retry-lost", epoch=epoch)
                for _ in range(50):
                    if marker.exists():
                        break
                    await asyncio.sleep(0.1)
                self.assertEqual(marker.read_text(), "once")
            finally:
                await client.close()


    async def test_request_after_reader_end_fails_closed(self) -> None:
        client = await self.client()
        try:
            await self.server.close()
            with self.assertRaises(RDRClientError) as raised:
                await asyncio.wait_for(client.get_process("after-close", epoch=client.epoch), 2)
            self.assertEqual(raised.exception.code, "connection_closed")
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()
