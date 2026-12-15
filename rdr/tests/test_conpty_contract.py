"""API contract check for the Windows ConPTY terminal backend, run on POSIX.

Run this test separately to check the retained ConPTY compatibility code.
A stand-in ``winpty`` module implements the pywinpty 3.1.2
``winpty.PTY`` surface (``_winpty.pyi``: ``PTY(cols, rows, backend)``,
``spawn(appname, cmdline, cwd, env)``, ``read(blocking) -> str``,
``write(str)``, ``set_size(cols, rows)``, ``isalive``, ``get_exitstatus``,
``iseof``, ``pid``) on top of a real POSIX PTY, and the real
``TerminalHandle`` lifecycle drives it through ``_ConPty``.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import select
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

from rdr import terminal
from rdr.terminal import TerminalHandle

CMD_PREFIX = ' /d /s /c "'


class StandInPTY:
    instances: list["StandInPTY"] = []

    def __init__(self, cols: int, rows: int, backend: int | None = None) -> None:
        self.size = [(cols, rows)]
        self.backend = backend
        self.writes: list[str] = []
        self._eof = False
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        StandInPTY.instances.append(self)

    def spawn(self, appname: str, cmdline: str | None = None, cwd: str | None = None,
              env: str | None = None) -> bool:
        assert cmdline and cmdline.startswith(CMD_PREFIX) and cmdline.endswith('"'), cmdline
        assert env and env.endswith("\0"), "env block must be NUL-terminated"
        self.appname, self.cmdline = appname, cmdline
        environment = dict(item.split("=", 1) for item in env.split("\0") if item)
        self.master, slave = os.openpty()
        self.proc = subprocess.Popen(
            ["/bin/sh", "-c", cmdline[len(CMD_PREFIX):-1]], stdin=slave, stdout=slave, stderr=slave,
            cwd=cwd, env=environment, start_new_session=True,
        )
        os.close(slave)
        self.pid = self.proc.pid
        return True

    def read(self, blocking: bool = False) -> str:
        if not select.select([self.master], [], [], 0.2 if blocking else 0)[0]:
            return ""
        try:
            data = os.read(self.master, 4096)
        except OSError:
            data = b""
        if not data:
            self._eof = True
            return ""
        return self._decoder.decode(data)

    def write(self, text: str) -> int:
        self.writes.append(text)
        return os.write(self.master, text.encode("utf-8"))

    def set_size(self, cols: int, rows: int) -> None:
        self.size.append((cols, rows))

    def isalive(self) -> bool:
        return self.proc.poll() is None

    def get_exitstatus(self) -> int | None:
        return self.proc.poll()

    def iseof(self) -> bool:
        return self._eof

    def cancel_io(self) -> bool:
        return True


winpty = types.SimpleNamespace(PTY=StandInPTY, Backend=types.SimpleNamespace(ConPTY=0, WinPTY=1))


@unittest.skipUnless(os.name == "posix", "stand-in PTY uses POSIX openpty")
class ConPtyContractTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        StandInPTY.instances.clear()
        patches = [mock.patch.dict(sys.modules, {"winpty": winpty}), mock.patch.object(terminal, "WINDOWS", True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    async def read_until(self, handle: TerminalHandle, needle: bytes) -> bytes:
        output = b""
        cursor = 0
        # A moving cursor makes each read wait for new bytes; reading from 0
        # would return the existing history at once and burn the budget in
        # milliseconds instead of waiting for the child.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            meta, data = await handle.read(cursor, 1 << 20, 0.1)
            cursor = meta["next"]
            output += data
            if needle in output or meta["eof"]:
                break
        return output

    async def test_lifecycle_through_conpty_surface(self) -> None:
        handle = await TerminalHandle.open(
            terminal_id="win", command='printf "ready\\n"; read line; echo "got:$line"; exit 5',
            cwd=None, env={"RDR_PROBE": "1"}, rows=30, cols=100,
        )
        pty = StandInPTY.instances[0]
        self.assertEqual((pty.backend, pty.size[0]), (0, (100, 30)))
        self.assertTrue(pty.appname.lower().endswith("cmd.exe") or pty.appname == os.environ.get("COMSPEC"))
        self.assertIn(b"ready", await self.read_until(handle, b"ready"))

        handle.resize(40, 120)
        self.assertEqual(pty.size[-1], (120, 40))
        # One UTF-8 character split across two writes must reach the console whole.
        await handle.write(b"h\xc3")
        await handle.write(b"\xa9llo\n")
        self.assertEqual("".join(pty.writes), "héllo\n")
        self.assertIn("got:héllo".encode(), await self.read_until(handle, "got:héllo".encode()))
        await asyncio.wait_for(handle.wait_task, 10)
        self.assertEqual((handle.closed, handle.exit_code, handle.exit_signal), (True, 5, None))
        meta, _ = await handle.read(0, 1 << 20, 0)
        self.assertTrue(meta["eof"])
        # The archived terminal keeps its history but not the pseudo console.
        self.assertIsNone(handle.device.pty)
        for late in (lambda: handle.resize(24, 80), lambda: handle.send_signal("INT")):
            with self.assertRaisesRegex(RuntimeError, "terminal is closed"):
                late()

    async def test_ctrl_c_is_input_and_term_ends_the_tree(self) -> None:
        handle = await TerminalHandle.open(
            terminal_id="win2", command="echo $RDR_PROBE; sleep 30", cwd=None, env={"RDR_PROBE": "env-ok"},
            rows=24, cols=80,
        )
        pty = StandInPTY.instances[0]
        self.assertIn(b"env-ok", await self.read_until(handle, b"env-ok"))
        handle.send_signal("INT")
        self.assertEqual(pty.writes[-1], "\x03")
        handle.send_signal("TERM")
        await asyncio.wait_for(handle.wait_task, 10)
        await handle.close()
        self.assertTrue(handle.closed)
        self.assertIsNotNone(pty.proc.poll())


if __name__ == "__main__":
    unittest.main()
