"""Call history survives a gateway restart, stays bounded and skips bad lines."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from test_gateway import GatewayFixture

try:
    from rdr.mcp_tools import Usage
except ImportError:  # optional MCP dependency
    Usage = None


@unittest.skipIf(Usage is None, "optional MCP dependency not installed")
class UsageHistoryTest(unittest.TestCase):
    def entry(self, tool: str, at: float) -> dict:
        return {"tool": tool, "device": "a", "at": at, "ok": True, "error": None}

    def test_entries_survive_restart_and_stay_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            first = Usage(recent=2, path=path)
            for index in range(3):
                first.record(self.entry(f"t{index}", 100 + index))
            self.assertEqual([entry["tool"] for entry in first.recent], ["t1", "t2"])
            self.assertEqual(first.stats(lambda _: True)["calls"], {"t1": 1, "t2": 1})
            self.assertEqual(first.stats(lambda _: True)["since"], 101)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            second = Usage(recent=2, path=path)
            self.assertEqual([entry["tool"] for entry in second.recent], ["t1", "t2"])
            self.assertEqual(second.stats(lambda _: True)["calls"], {"t1": 1, "t2": 1})
            self.assertEqual(second.stats(lambda _: True)["since"], 101)
            self.assertLessEqual(len(path.read_text().splitlines()), 4)

            # The file compacts back to the retained window after enough appends.
            second.record(self.entry("t3", 103))
            second.record(self.entry("t4", 104))
            third = Usage(recent=2, path=path)
            self.assertEqual([entry["tool"] for entry in third.recent], ["t3", "t4"])

    def test_window_counts_and_failures_match_before_and_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            usage = Usage(recent=2, path=path)
            usage.record(self.entry("t0", 1))
            usage.record({"tool": "t1", "device": "a", "at": 2, "ok": False, "error": "offline"})
            usage.record(self.entry("t2", 3))
            expected = ({"t1": 1, "t2": 1}, {"t1:offline": 1}, 2)
            first = usage.stats(lambda _: True)
            self.assertEqual((first["calls"], first["failures"], first["since"]), expected)
            reloaded = Usage(recent=2, path=path).stats(lambda _: True)
            self.assertEqual((reloaded["calls"], reloaded["failures"], reloaded["since"]), expected)

    def test_malformed_and_scoped_lines_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            lines = [
                self.entry("kept", 10),
                {"tool": "missing-device", "at": 11, "ok": True, "error": None},
                {"tool": "missing-error", "device": "a", "at": 12, "ok": False},
                {"tool": "bad-ok", "device": "a", "at": 13, "ok": "yes", "error": None},
                {"tool": "bad-at", "device": "a", "at": "later", "ok": True, "error": None},
                {"tool": "denied", "device": "a", "at": 14, "ok": False, "error": "denied"},
                {"tool": "no-device", "device": None, "at": 15, "ok": True, "error": None},
            ]
            path.write_text("".join(json.dumps(line) + "\n" for line in lines))
            usage = Usage(recent=10, scoped=True, path=path)
            self.assertEqual([entry["tool"] for entry in usage.recent], ["kept"])
            self.assertEqual(usage.stats(lambda _: True)["calls"], {"kept": 1})

    def test_bad_lines_and_scoped_denials_are_not_kept(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            path.write_text(json.dumps(self.entry("kept", 10)) + "\nnot json\n")
            usage = Usage(recent=5, scoped=True, path=path)
            self.assertEqual([entry["tool"] for entry in usage.recent], ["kept"])
            usage.record({"tool": "denied", "device": "a", "at": 11, "ok": False, "error": "denied"})
            self.assertEqual([entry["tool"] for entry in usage.recent], ["kept"])
            reloaded = Usage(recent=5, scoped=True, path=path)
            self.assertEqual([entry["tool"] for entry in reloaded.recent], ["kept"])

    def test_write_failure_does_not_break_the_call(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            usage = Usage(recent=5, path=Path(directory) / "missing" / "usage.jsonl")
            usage.record(self.entry("still-counted", 1))
            self.assertEqual([entry["tool"] for entry in usage.recent], ["still-counted"])
            self.assertEqual(usage.stats(lambda _: True)["calls"], {"still-counted": 1})


class UsageHistoryGatewayTest(GatewayFixture):
    async def test_history_survives_gateway_restart(self) -> None:
        path = self.dir / "usage.jsonl"
        http_port = urlsplit(self.mcp_url).port
        self.stop("gateway")
        self.start_gateway(self.agent_port, http_port, "--usage-history", str(path))
        async with self.session() as mcp:
            await self.until(mcp, lambda devices: devices["a"]["ready"] and devices["b"]["ready"])
            await self.call(mcp, "list_devices")
        self.stop("gateway")
        self.start_gateway(self.agent_port, http_port, "--usage-history", str(path))
        async with self.session() as mcp:
            recent = await self.call(mcp, "get_recent_tool_calls", limit=10)
        self.assertIn("list_devices", [call["tool"] for call in recent["calls"]])
