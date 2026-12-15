"""A confirmed start must survive a disconnect while reading its first output."""

from __future__ import annotations

import unittest

try:
    from mcp.server.fastmcp import FastMCP
    import rdr.mcp_tools as mcp_tools_module
    from rdr.mcp_tools import RDRTools, build_server
except ImportError:  # optional extra
    FastMCP = None
    mcp_tools_module = None
    RDRTools = build_server = None

from rdr.client import RDRClientError


class FakeClient:
    epoch = "epoch-1"

    def __init__(self) -> None:
        self.stderr_calls = 0

    async def start_process(self, command: str, **kwargs):
        return {
            "execution_id": kwargs["execution_id"],
            "epoch": self.epoch,
            "pid": 123,
            "state": "running",
        }

    async def read_process(self, execution_id: str, *, stream: str = "stdout", **kwargs):
        if stream == "stderr":
            self.stderr_calls += 1
            return (
                {"epoch": self.epoch, "start": 0, "next": 0, "eof": True,
                 "state": "exited", "exit_code": 0, "signal": None},
                b"",
            )
        raise RDRClientError("RDR connection closed", "connection_closed")


class FakeDevices:
    def __init__(self, client: FakeClient) -> None:
        self.client_obj = client

    def names(self) -> list[str]:
        return ["lab"]

    async def client(self, name: str) -> FakeClient:
        return self.client_obj

    async def status(self, name: str) -> dict:
        return {}

    def drop(self, name: str, client: FakeClient) -> None:
        pass


class RaisingDropDevices(FakeDevices):
    def drop(self, name: str, client: FakeClient) -> None:
        raise RuntimeError("close failed")


class StartFailClient(FakeClient):
    def __init__(self, code: str = "connection_closed") -> None:
        super().__init__()
        self.code = code
        self.start_calls = 0

    async def start_process(self, command: str, **kwargs):
        self.start_calls += 1
        raise RDRClientError("RDR connection closed", self.code)


class ProbeClient(FakeClient):
    def __init__(self, outcome) -> None:
        super().__init__()
        self.outcome = outcome
        self.get_calls = 0
        self.start_calls = 0

    async def start_process(self, command: str, **kwargs):
        self.start_calls += 1
        raise AssertionError("recovery must never resend process.start")

    async def get_process(self, execution_id: str, *, epoch=None):
        self.get_calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class RecoveryDevices(FakeDevices):
    def __init__(self, failed: StartFailClient, probe: ProbeClient) -> None:
        super().__init__(failed)
        self.failed = failed
        self.probe = probe
        self.client_calls = 0

    async def client(self, name: str):
        self.client_calls += 1
        return self.failed if self.client_calls == 1 else self.probe


class OutputClient(FakeClient):
    async def read_process(self, execution_id: str, *, stream: str = "stdout", **kwargs):
        if stream == "stderr":
            return (
                {"epoch": self.epoch, "start": 0, "next": 0, "eof": True,
                 "state": "exited", "exit_code": 0, "signal": None},
                b"",
            )
        return (
            {"epoch": self.epoch, "start": 0, "next": 1, "eof": True,
             "state": "exited", "exit_code": 0, "signal": None},
            b"x",
        )


@unittest.skipIf(FastMCP is None, "optional MCP dependency not installed")
class StartRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_start_survives_stdout_disconnect(self) -> None:
        fake = FakeClient()
        tools = RDRTools(FakeDevices(fake))
        mcp = build_server(tools)
        tool = mcp._tool_manager.get_tool("start_process")
        result = await tool.fn(
            command="printf x", device="lab", execution_id="confirmed", wait_seconds=0,
        )
        self.assertTrue(result["start_confirmed"])
        self.assertEqual(
            (result["process"]["execution_id"], result["process"]["epoch"]),
            ("confirmed", "epoch-1"),
        )
        self.assertEqual(result["stdout"]["error"], "offline")
        self.assertTrue(result["stderr"]["eof"])
        # The two stream reads are issued together; after stdout is known offline
        # no additional stderr request is made.
        self.assertEqual(fake.stderr_calls, 1)
        self.assertGreaterEqual(result["timings"]["tool_ms"], 0)

    async def test_confirmed_start_survives_close_failure(self) -> None:
        tools = RDRTools(RaisingDropDevices(FakeClient()))
        mcp = build_server(tools)
        tool = mcp._tool_manager.get_tool("start_process")
        result = await tool.fn(
            command="printf x", device="lab", execution_id="close-fail", wait_seconds=0,
        )
        self.assertTrue(result["start_confirmed"])
        self.assertEqual(result["stdout"]["error"], "offline")
        self.assertIn("output_errors", result)

    async def test_connection_closed_recovers_committed_start(self) -> None:
        previous_seconds = mcp_tools_module._START_RECOVERY_SECONDS
        previous_query = mcp_tools_module._START_RECOVERY_QUERY_SECONDS
        mcp_tools_module._START_RECOVERY_SECONDS = 0.5
        mcp_tools_module._START_RECOVERY_QUERY_SECONDS = 0.2
        try:
            failed = StartFailClient()
            probe = ProbeClient(
                {"execution_id": "recover", "epoch": "epoch-1", "pid": 7, "state": "running"}
            )
            tools = RDRTools(RecoveryDevices(failed, probe))
            tool = build_server(tools)._tool_manager.get_tool("start_process")
            result = await tool.fn(
                command="printf x", device="lab", execution_id="recover", wait_seconds=0,
            )
            self.assertTrue(result["start_confirmed"])
            self.assertTrue(result["recovered"])
            self.assertEqual(result["process"]["execution_id"], "recover")
            self.assertEqual(failed.start_calls, 1)
            self.assertEqual(probe.start_calls, 0)
            self.assertGreaterEqual(probe.get_calls, 1)
        finally:
            mcp_tools_module._START_RECOVERY_SECONDS = previous_seconds
            mcp_tools_module._START_RECOVERY_QUERY_SECONDS = previous_query

    async def test_connection_closed_not_found_is_query_time_only(self) -> None:
        previous_seconds = mcp_tools_module._START_RECOVERY_SECONDS
        previous_query = mcp_tools_module._START_RECOVERY_QUERY_SECONDS
        mcp_tools_module._START_RECOVERY_SECONDS = 0.3
        mcp_tools_module._START_RECOVERY_QUERY_SECONDS = 0.1
        try:
            failed = StartFailClient()
            probe = ProbeClient(RDRClientError("unknown execution", "not_found"))
            tools = RDRTools(RecoveryDevices(failed, probe))
            tool = build_server(tools)._tool_manager.get_tool("start_process")
            with self.assertRaises(Exception) as raised:
                await tool.fn(
                    command="printf x", device="lab", execution_id="missing", wait_seconds=0,
                )
            message = str(raised.exception)
            self.assertIn("not_found", message)
            self.assertIn("query time", message)
            self.assertIn("does not prove the start was not executed", message)
            self.assertEqual(failed.start_calls, 1)
            self.assertEqual(probe.start_calls, 0)
        finally:
            mcp_tools_module._START_RECOVERY_SECONDS = previous_seconds
            mcp_tools_module._START_RECOVERY_QUERY_SECONDS = previous_query

    async def test_connection_closed_epoch_change_is_stale(self) -> None:
        previous_seconds = mcp_tools_module._START_RECOVERY_SECONDS
        previous_query = mcp_tools_module._START_RECOVERY_QUERY_SECONDS
        mcp_tools_module._START_RECOVERY_SECONDS = 0.5
        mcp_tools_module._START_RECOVERY_QUERY_SECONDS = 0.2
        try:
            failed = StartFailClient("timeout")
            probe = ProbeClient(RDRClientError("runtime restarted", "epoch_mismatch"))
            tools = RDRTools(RecoveryDevices(failed, probe))
            tool = build_server(tools)._tool_manager.get_tool("start_process")
            with self.assertRaises(Exception) as raised:
                await tool.fn(
                    command="printf x", device="lab", execution_id="stale", wait_seconds=0,
                )
            message = str(raised.exception)
            self.assertIn("[stale]", message)
            self.assertIn("epoch changed", message)
            self.assertEqual(failed.start_calls, 1)
            self.assertEqual(probe.start_calls, 0)
        finally:
            mcp_tools_module._START_RECOVERY_SECONDS = previous_seconds
            mcp_tools_module._START_RECOVERY_QUERY_SECONDS = previous_query

    async def test_first_output_excludes_start_ack_and_connect(self) -> None:
        tools = RDRTools(FakeDevices(OutputClient()))
        mcp = build_server(tools)
        tool = mcp._tool_manager.get_tool("start_process")
        result = await tool.fn(
            command="printf x", device="lab", execution_id="timed", wait_seconds=0,
        )
        timings = result["timings"]
        self.assertIsNotNone(timings["first_output_ms"])
        self.assertEqual(
            timings["first_output_total_ms"],
            (timings["connect_ms"] or 0) + timings["start_ack_ms"] + timings["first_output_ms"],
        )
        self.assertLessEqual(timings["first_output_ms"], timings["tool_ms"])


if __name__ == "__main__":
    unittest.main()
