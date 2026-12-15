"""A data-channel blackhole must time out, keep control healthy, and recover."""

from __future__ import annotations

import asyncio
import shlex
import signal
import unittest
from pathlib import Path

from test_gateway import GatewayFixture
from rdr.protocol import read_frame, write_frame


class TcpProxy:
    def __init__(self, target_host: str, target_port: int) -> None:
        self.target = (target_host, target_port)
        self.blackhole = False
        self.stop_reading = False
        self.closed = False
        self.fault_first_only = False
        self.connection_count = 0
        self.server: asyncio.AbstractServer | None = None
        self.writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target_reader, target_writer = await asyncio.open_connection(*self.target)
        self.writers.update((writer, target_writer))
        self.connection_count += 1
        index = self.connection_count
        fault_this = not self.fault_first_only or index == 1

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            try:
                while True:
                    while self.blackhole and self.stop_reading and fault_this and not self.closed:
                        await asyncio.sleep(0.01)
                    if self.closed:
                        return
                    data = await source.read(65536)
                    if not data:
                        return
                    if self.blackhole and fault_this:
                        continue
                    sink.write(data)
                    await sink.drain()
            except OSError:
                pass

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
        self.closed = True
        self.blackhole = False
        self.stop_reading = False
        if self.server is not None:
            self.server.close()
        for writer in list(self.writers):
            writer.close()
        self.writers.clear()
        if self.server is not None:
            # Python 3.12 waits for active handlers; wake paused pumps and close
            # their writers first so this cannot hang in teardown.
            await self.server.wait_closed()

    async def disconnect(self) -> None:
        """FIN every data connection; the relay control link is untouched."""
        for writer in list(self.writers):
            writer.close()
        self.writers.clear()
        await asyncio.sleep(0.1)


class StartFaultProxy:
    """Frame-aware data proxy: drop the start before dispatch or its reply after dispatch."""

    def __init__(self, target_host: str, target_port: int, mode: str) -> None:
        self.target = (target_host, target_port)
        self.mode = mode
        self.server: asyncio.AbstractServer | None = None
        self.writers: set[asyncio.StreamWriter] = set()
        self.closed = False

    async def start(self) -> int:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target_reader, target_writer = await asyncio.open_connection(*self.target)
        self.writers.update((writer, target_writer))
        drop_replies = asyncio.Event()

        async def client_pump() -> None:
            while True:
                header, payload = await read_frame(reader)
                if header.get("type") == "process.start" and self.mode == "before":
                    writer.close()
                    target_writer.close()
                    return
                await write_frame(target_writer, header, payload)
                await target_writer.drain()
                if header.get("type") == "process.start" and self.mode == "after":
                    drop_replies.set()
                    await asyncio.sleep(0.2)
                    writer.close()
                    target_writer.close()
                    return

        async def server_pump() -> None:
            while True:
                data = await target_reader.read(65536)
                if not data:
                    return
                if drop_replies.is_set():
                    continue
                writer.write(data)
                await writer.drain()

        tasks = [asyncio.create_task(client_pump()), asyncio.create_task(server_pump())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            target_writer.close()
            self.writers.discard(writer)
            self.writers.discard(target_writer)

    async def close(self) -> None:
        self.closed = True
        if self.server is not None:
            self.server.close()
        for writer in list(self.writers):
            writer.close()
        self.writers.clear()
        if self.server is not None:
            await self.server.wait_closed()


class DataChannelFaultTest(GatewayFixture):
    def env(self, **extra: str) -> dict[str, str]:
        return {**super().env(), "RDR_RPC_TIMEOUT_SECONDS": "0.5", **extra}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.stop("agent-a", signal.SIGKILL)
        self.proxy = TcpProxy("127.0.0.1", self.runtime_port["a"])
        port = await self.proxy.start()
        self.start_agent("a", runtime_port=port)
        async with self.session("rdr:device:a") as mcp:
            await self.until(mcp, lambda devices: devices["a"]["ready"])

    async def asyncTearDown(self) -> None:
        if hasattr(self, "proxy"):
            await self.proxy.close()
        await super().asyncTearDown()

    async def test_blackhole_times_out_keeps_control_and_recovers(self) -> None:
        marker = Path(self.dir) / "fault-marker"
        command = f"printf once >> {shlex.quote(str(marker))}; sleep 1"
        async with self.session("rdr:device:a") as mcp:
            started = await self.call(
                mcp, "start_process", device="a", execution_id="fault",
                command=command, wait_seconds=0,
            )
            self.assertEqual(started["process"]["execution_id"], "fault")

            self.proxy.blackhole = True
            error = await self.call_error(mcp, "get_process", device="a", execution_id="fault")
            self.assertIn("[timeout]", error)

            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

            self.proxy.blackhole = False
            record = await self.call(mcp, "get_process", device="a", execution_id="fault")
            self.assertEqual(record["process"]["execution_id"], "fault")

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")


    async def test_concurrent_inflight_reads_fail_bounded_and_recover(self) -> None:
        marker = Path(self.dir) / "concurrent-marker"
        command = f"printf once >> {shlex.quote(str(marker))}; sleep 1"
        async with self.session("rdr:device:a") as mcp:
            started = await self.call(
                mcp, "start_process", device="a", execution_id="concurrent",
                command=command, wait_seconds=0,
            )
            epoch = started["process"]["epoch"]
            self.proxy.blackhole = True
            started_at = asyncio.get_running_loop().time()
            errors = await asyncio.gather(*(
                self.call_error(
                    mcp, "read_process_output", device="a", execution_id="concurrent",
                    cursor=0, wait_seconds=5, epoch=epoch,
                )
                for _ in range(2)
            ))
            elapsed = asyncio.get_running_loop().time() - started_at
            self.assertLess(elapsed, 2)
            for error in errors:
                self.assertTrue("[timeout]" in error or "[offline]" in error, error)

            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

            self.proxy.blackhole = False
            record = await self.call(mcp, "get_process", device="a", execution_id="concurrent")
            self.assertEqual(record["process"]["execution_id"], "concurrent")

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")

    async def test_large_write_send_times_out_and_recovers(self) -> None:
        target = Path(self.dir) / "big-write.txt"
        async with self.session("rdr:device:a") as mcp:
            await self.call(mcp, "list_processes", device="a")  # establish the data client
            self.proxy.stop_reading = True
            self.proxy.blackhole = True
            started = asyncio.get_running_loop().time()
            error = await self.call_error(
                mcp, "write_file", device="a", path=str(target), content="x" * (3 << 20),
            )
            elapsed = asyncio.get_running_loop().time() - started
            self.assertIn("[timeout]", error)
            self.assertLess(elapsed, 5)

            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

            self.proxy.blackhole = False
            self.proxy.stop_reading = False
            await self.call(mcp, "write_file", device="a", path=str(target), content="ok")
        self.assertEqual(target.read_text(), "ok")

    async def test_data_fin_recovers_without_duplicate_side_effect(self) -> None:
        marker = Path(self.dir) / "fin-marker"
        command = f"printf once >> {shlex.quote(str(marker))}"
        async with self.session("rdr:device:a") as mcp:
            await self.call(
                mcp, "start_process", device="a", execution_id="fin",
                command=command, wait_seconds=0,
            )
            await self.proxy.disconnect()
            record = None
            for _ in range(3):
                try:
                    record = await self.call(mcp, "get_process", device="a", execution_id="fin")
                    break
                except AssertionError as exc:
                    self.assertIn("[offline]", str(exc))
                    await asyncio.sleep(0.2)
            self.assertIsNotNone(record, "gateway did not redial after a data-only FIN")
            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")


class DataLivenessTest(GatewayFixture):
    def env(self, **extra: str) -> dict[str, str]:
        return {
            **super().env(),
            "RDR_RPC_TIMEOUT_SECONDS": "0.5",
            "RDR_DATA_LIVENESS_IDLE_SECONDS": "0.5",
            "RDR_DATA_LIVENESS_TIMEOUT_SECONDS": "0.5",
            **extra,
        }

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.stop("agent-a", signal.SIGKILL)
        self.proxy = TcpProxy("127.0.0.1", self.runtime_port["a"])
        port = await self.proxy.start()
        self.start_agent("a", runtime_port=port)
        async with self.session("rdr:device:a") as mcp:
            await self.until(mcp, lambda devices: devices["a"]["ready"])

    async def asyncTearDown(self) -> None:
        if hasattr(self, "proxy"):
            await self.proxy.close()
        await super().asyncTearDown()

    async def test_idle_cached_channel_is_probed_and_redialed(self) -> None:
        marker = Path(self.dir) / "idle-marker"
        async with self.session("rdr:device:a") as mcp:
            await self.call(mcp, "list_processes", device="a")  # cache the data client
            self.proxy.fault_first_only = True
            self.proxy.blackhole = True
            self.proxy.stop_reading = True
            # Do not probe during the idle window; let the cached channel go stale.
            await asyncio.sleep(0.7)
            result = await self.call(
                mcp, "start_process", device="a", execution_id="idle-redial",
                command=f"printf once >> {shlex.quote(str(marker))}", wait_seconds=0,
            )
            self.assertTrue(result["start_confirmed"])
            self.assertEqual(result["process"]["execution_id"], "idle-redial")
            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")


class StartFaultTest(GatewayFixture):
    def env(self, **extra: str) -> dict[str, str]:
        return {**super().env(), "RDR_RPC_TIMEOUT_SECONDS": "0.5", **extra}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.stop("agent-a", signal.SIGKILL)
        self.proxy = StartFaultProxy("127.0.0.1", self.runtime_port["a"], "before")
        port = await self.proxy.start()
        self.start_agent("a", runtime_port=port)
        async with self.session("rdr:device:a") as mcp:
            await self.until(mcp, lambda devices: devices["a"]["ready"])

    async def asyncTearDown(self) -> None:
        if hasattr(self, "proxy"):
            await self.proxy.close()
        await super().asyncTearDown()

    async def test_lost_before_dispatch_is_definite_and_retry_runs_once(self) -> None:
        marker = Path(self.dir) / "start-fault-before"
        async with self.session("rdr:device:a") as mcp:
            epoch = (await self.call(mcp, "list_processes", device="a"))["epoch"]
            error = await self.call_error(
                mcp, "start_process", device="a", execution_id="fault-before",
                command=f"printf once >> {shlex.quote(str(marker))}", epoch=epoch,
                wait_seconds=0,
            )
            self.assertTrue("[offline]" in error or "[timeout]" in error, error)
            self.assertIn("query time", error)
            self.assertIn("does not prove the start was not executed", error)
            self.assertFalse(marker.exists())
            not_found = await self.call_error(
                mcp, "get_process", device="a", execution_id="fault-before", epoch=epoch,
            )
            self.assertIn("[not_found]", not_found)

            self.proxy.mode = None  # the first start was never dispatched; retry is explicit
            result = await self.call(
                mcp, "start_process", device="a", execution_id="fault-before",
                command=f"printf once >> {shlex.quote(str(marker))}", epoch=epoch,
                wait_seconds=0,
            )
            self.assertTrue(result["start_confirmed"])
            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")

    async def test_lost_after_dispatch_recovers_once(self) -> None:
        marker = Path(self.dir) / "start-fault-after"
        self.proxy.mode = "after"
        async with self.session("rdr:device:a") as mcp:
            epoch = (await self.call(mcp, "list_processes", device="a"))["epoch"]
            result = await self.call(
                mcp, "start_process", device="a", execution_id="fault-after",
                command=f"printf once >> {shlex.quote(str(marker))}", epoch=epoch,
                wait_seconds=0,
            )
            self.assertTrue(result["start_confirmed"])
            self.assertTrue(result["recovered"])
            self.assertEqual(result["process"]["execution_id"], "fault-after")
            devices = await self.devices(mcp)
            self.assertTrue(devices["a"]["online"] and devices["a"]["ready"])

        for _ in range(50):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        self.assertEqual(marker.read_text(), "once")


if __name__ == "__main__":
    unittest.main()
