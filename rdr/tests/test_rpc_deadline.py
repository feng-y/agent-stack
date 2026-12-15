"""A half-open data channel must fail the pending RPC within a bounded deadline."""

from __future__ import annotations

import asyncio
import socket
import time
import unittest

import rdr.client as client_module
from rdr.client import RDRClient, RDRClientError
from rdr.protocol import read_frame, write_frame


class RpcDeadlineTest(unittest.IsolatedAsyncioTestCase):
    async def test_pending_rpc_times_out_instead_of_hanging(self) -> None:
        release = asyncio.Event()

        async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                header, _ = await read_frame(reader)
                if header.get("type") != "auth":
                    return
                await write_frame(
                    writer,
                    {"type": "ready", "protocol": 1, "identity": {}, "capabilities": ["process.v1"],
                     "epoch": "epoch-1", "limits": {}},
                )
                await read_frame(reader)  # the request that will never be answered
                await release.wait()
            finally:
                writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        previous = client_module._RPC_TIMEOUT
        client_module._RPC_TIMEOUT = 0.2
        client = RDRClient("127.0.0.1", port, "token")
        try:
            await client.connect()
            started = time.monotonic()
            with self.assertRaises(RDRClientError) as raised:
                await client.get_process("missing", epoch="epoch-1")
            elapsed = time.monotonic() - started
            self.assertEqual(raised.exception.code, "timeout")
            self.assertLess(elapsed, 2)
        finally:
            client_module._RPC_TIMEOUT = previous
            await client.close()
            release.set()
            server.close()
            await server.wait_closed()


class SendDeadlineTest(unittest.IsolatedAsyncioTestCase):
    async def test_send_deadline_covers_blocked_drain(self) -> None:
        release = asyncio.Event()

        async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                header, _ = await read_frame(reader)
                if header.get("type") != "auth":
                    return
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
                await write_frame(
                    writer,
                    {"type": "ready", "protocol": 1, "identity": {}, "capabilities": ["fs.v1"],
                     "epoch": "epoch-1", "limits": {}},
                )
                await release.wait()  # stop reading: the peer can no longer drain the client
            finally:
                writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        previous = client_module._RPC_TIMEOUT
        client_module._RPC_TIMEOUT = 0.2
        client = RDRClient("127.0.0.1", port, "token")
        try:
            await client.connect()
            sock = client.writer.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            started = time.monotonic()
            with self.assertRaises(RDRClientError) as raised:
                await client._send({"type": "file.put.data"}, b"x" * (8 << 20))
            self.assertEqual(raised.exception.code, "timeout")
            self.assertLess(time.monotonic() - started, 2)
        finally:
            client_module._RPC_TIMEOUT = previous
            await client.close()
            release.set()
            server.close()
            await server.wait_closed()


class BlockingSender:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.blocked = asyncio.Event()

    async def send(self, header: dict, payload: bytes = b"") -> None:
        async with self.lock:
            self.blocked.set()
            await asyncio.Event().wait()


class SendLockDeadlineTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_send_lock_wait_is_bounded(self) -> None:
        previous = client_module._RPC_TIMEOUT
        client_module._RPC_TIMEOUT = 0.2
        client = RDRClient("127.0.0.1", 0, "token")
        sender = BlockingSender()
        client.sender = sender
        try:
            first = asyncio.create_task(client._send({"type": "one"}))
            await asyncio.wait_for(sender.blocked.wait(), 1)
            second = asyncio.create_task(client._send({"type": "two"}))
            results = await asyncio.wait_for(
                asyncio.gather(first, second, return_exceptions=True), 2
            )
            for result in results:
                self.assertIsInstance(result, RDRClientError)
                self.assertEqual(result.code, "timeout")
        finally:
            client_module._RPC_TIMEOUT = previous


class HangingWriter:
    def __init__(self) -> None:
        self.aborted = False

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        await asyncio.Event().wait()

    @property
    def transport(self) -> "HangingWriter":
        return self

    def abort(self) -> None:
        self.aborted = True


class CloseDeadlineTest(unittest.IsolatedAsyncioTestCase):
    async def test_close_bounds_wait_closed(self) -> None:
        previous = client_module._CLOSE_TIMEOUT
        client_module._CLOSE_TIMEOUT = 0.1
        client = RDRClient("127.0.0.1", 0, "token")
        writer = HangingWriter()
        client.writer = writer
        try:
            started = time.monotonic()
            await asyncio.wait_for(client.close(), 1)
            self.assertLess(time.monotonic() - started, 1)
            self.assertTrue(writer.aborted)
        finally:
            client_module._CLOSE_TIMEOUT = previous


class KeepaliveTest(unittest.IsolatedAsyncioTestCase):
    async def test_enable_keepalive_sets_socket_options(self) -> None:
        import socket

        from rdr.protocol import enable_keepalive

        async def close(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.close()

        server = await asyncio.start_server(close, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            enable_keepalive(writer)
            sock = writer.get_extra_info("socket")
            # Darwin returns the SO_KEEPALIVE bit (8) rather than 1; any non-zero is enabled.
            self.assertNotEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
            if hasattr(socket, "TCP_KEEPIDLE"):
                self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE), 60)
            elif hasattr(socket, "TCP_KEEPALIVE"):
                self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE), 60)
        finally:
            writer.close()
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
