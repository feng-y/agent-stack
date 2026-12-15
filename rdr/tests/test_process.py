from __future__ import annotations

import asyncio
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from rdr import cli
from rdr.client import RDRClient, RDRClientError, RemoteTerminal
from rdr.history import OutputHistory
from rdr.protocol import read_frame, write_frame
from rdr.server import RDRServer


class OutputHistoryTest(unittest.TestCase):
    def test_small_writes_are_exact_bounded_and_coalesced(self) -> None:
        limit = 256 * 1024
        history = OutputHistory(limit)
        expected = b"".join(b"line %06d\n" % i for i in range(100_000))
        for i in range(0, len(expected), 12):
            history.append(expected[i : i + 12])
        self.assertEqual((history.earliest, history.latest), (len(expected) - limit, len(expected)))
        start, data = history.read(0, 1 << 20)
        self.assertEqual((start, data), (len(expected) - limit, expected[-limit:]))
        start, data = history.read(len(expected) - 5, 100)
        self.assertEqual(data, expected[-5:])
        self.assertLessEqual(len(history._chunks), limit // (64 * 1024) + 2)


@unittest.skipUnless(os.name == "posix" and hasattr(os, "posix_spawn"), "POSIX PTY")
class PtySetsidFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_child_leads_its_own_session_on_the_pty(self) -> None:
        from rdr import terminal as terminal_module
        from rdr.terminal import TerminalHandle

        real_spawn = os.posix_spawn

        def spawn_without_setsid(*args: object, **kwargs: object) -> int:
            if kwargs.get("setsid"):
                raise NotImplementedError("posix_spawn: setsid unavailable on this platform")
            return real_spawn(*args, **kwargs)  # type: ignore[arg-type]

        # The child reports its own ids: getsid(pid) is not portable from
        # another session. tcgetpgrp(0) gives the terminal's foreground group;
        # ttyname(0) avoids `tty`, whose newline depends on its own stdout.
        report = (
            f"{shlex.quote(sys.executable)} -I -c "
            '"import os; print(\'SESSION\', os.getpgid(0), os.getsid(0), '
            'os.tcgetpgrp(0), os.ttyname(0))"'
        )
        with patch.object(terminal_module.os, "posix_spawn", spawn_without_setsid):
            handle = await TerminalHandle.open(
                terminal_id="fallback",
                command=f"{report}; yes | head -n 1; echo PIPE-DONE; sleep 30",
                cwd=None,
                env={"SHELL": "/bin/bash"},
                rows=24,
                cols=80,
            )
        try:
            if sys.platform.startswith("linux"):
                # spawn returns only after setsid; without the handshake the
                # helper is still in the parent's process group here.
                self.assertEqual(os.getpgid(handle.pid), handle.pid)

            output = b""
            cursor = 0

            async def collect() -> bytes:
                nonlocal output, cursor
                while b"PIPE-DONE" not in output:
                    meta, data = await handle.read(cursor, 65536, 0)
                    output += data
                    cursor = int(meta["next"])
                    await asyncio.sleep(0.01)
                return output

            output = await asyncio.wait_for(collect(), 5)
            session = next(line for line in output.splitlines() if line.startswith(b"SESSION "))
            _, pgid, sid, foreground, tty_name = session.split()
            self.assertEqual((int(pgid), int(sid), int(foreground)), (handle.pid,) * 3)
            self.assertRegex(tty_name, rb"^/dev/(pts/\d+|ttys\d+|tty\w+)$")
            self.assertNotIn(b"Broken pipe", output)  # SIGPIPE is default after exec
        finally:
            await handle.close()
        # close() kills the process group and reaps it.
        with self.assertRaises(ProcessLookupError):
            os.kill(handle.pid, 0)

    async def test_helper_failure_closes_fds_and_reaps_the_child(self) -> None:
        from rdr import terminal as terminal_module
        from rdr.terminal import TerminalHandle

        real_spawn = os.posix_spawn

        def spawn_failing_helper(*args: object, **kwargs: object) -> int:
            if kwargs.get("setsid"):
                raise NotImplementedError("posix_spawn: setsid unavailable on this platform")
            command, argv, env = args  # type: ignore[misc]
            if list(argv)[1:2] == ["-I"]:  # the helper dies before reporting setsid
                # Portable exit-before-ready child: /bin/true does not exist on macOS.
                exit_early = [sys.executable, "-I", "-c", "raise SystemExit(0)"]
                return real_spawn(sys.executable, exit_early, {}, **kwargs)  # type: ignore[arg-type]
            return real_spawn(command, argv, env, **kwargs)  # type: ignore[arg-type]

        def fd_count() -> int:
            return len(os.listdir("/dev/fd"))

        before = fd_count()
        with patch.object(terminal_module.os, "posix_spawn", spawn_failing_helper):
            for _ in range(3):
                with self.assertRaisesRegex(RuntimeError, "creating its session"):
                    await TerminalHandle.open(
                        terminal_id="broken",
                        command="sleep 30",
                        cwd=None,
                        env={"SHELL": "/bin/bash"},
                        rows=24,
                        cols=80,
                    )
        self.assertLessEqual(fd_count() - before, 1)
        if sys.platform.startswith("linux"):
            children = Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children").read_text().split()
            zombies = [pid for pid in children if Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z"]
            self.assertEqual(zombies, [])


def live_group_members(pgid: int) -> list[int]:
    """Non-zombie processes in a process group (zombies hold no resources)."""
    if not Path("/proc/self").exists():  # macOS/BSD
        out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True).stdout
        rows = (line.split() for line in out.splitlines())
        return [int(pid) for pid, group, state in rows if int(group) == pgid and not state.startswith("Z")]
    members = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2 :].split()
        if int(fields[2]) == pgid and fields[0] != "Z":
            members.append(int(entry.name))
    return members


@unittest.skipUnless(os.name == "posix", "runtime processes require POSIX")
class ProcessRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.clients: list[RDRClient] = []
        await self.start_server()

    async def start_server(self, **limits: object) -> None:
        self.server = RDRServer("127.0.0.1", 0, ("secret", "rotated"), **limits)
        await self.server.set_enabled(True)
        self.port = self.server.listener.sockets[0].getsockname()[1]

    async def restart_server(self, **limits: object) -> None:
        await self.server.close()
        await self.start_server(**limits)

    async def asyncTearDown(self) -> None:
        for client in self.clients:
            await client.close()
        await self.server.close()

    async def connect(self, token: str = "secret") -> RDRClient:
        client = RDRClient("127.0.0.1", self.port, token)
        await client.connect()
        self.clients.append(client)
        return client

    async def wait_done(self, client: RDRClient, execution_id: str, timeout: float = 10) -> dict:
        async def poll() -> dict:
            while True:
                record = await client.get_process(execution_id)
                if record["state"] != "running":
                    return record
                await asyncio.sleep(0.02)

        return await asyncio.wait_for(poll(), timeout)

    async def read_all(
        self, client: RDRClient, execution_id: str, stream: str, max_bytes: int | None = None
    ) -> tuple[bytes, dict]:
        out = bytearray()
        cursor = 0
        while True:
            meta, data = await client.read_process(
                execution_id, stream=stream, cursor=cursor, max_bytes=max_bytes, wait=2
            )
            self.assertEqual(meta["start"], cursor, "unexpected gap")
            out.extend(data)
            cursor = meta["next"]
            if meta["eof"]:
                return bytes(out), meta

    async def read_terminal_until(
        self, client: RDRClient, terminal_id: str, marker: bytes, cursor: int
    ) -> tuple[bytes, int]:
        out = bytearray()

        async def collect() -> int:
            position = cursor
            while marker not in out:
                meta, data = await client.read_terminal(terminal_id, cursor=position, wait=1)
                out.extend(data)
                position = meta["next"]
            return position

        position = await asyncio.wait_for(collect(), 5)
        return bytes(out), position

    async def read_attached_until(self, terminal: RemoteTerminal, marker: bytes) -> bytes:
        out = bytearray()

        async def collect() -> None:
            while marker not in out:
                header, payload = await terminal.read()
                if header.get("type") != "terminal.output":
                    self.fail(f"unexpected frame {header} before {marker!r}: {bytes(out)!r}")
                out.extend(payload)

        await asyncio.wait_for(collect(), 5)
        return bytes(out)

    async def assert_group_gone(self, pgid: int) -> None:
        for _ in range(100):
            if not live_group_members(pgid):
                return
            await asyncio.sleep(0.02)
        self.fail(f"process group {pgid} leaked: {live_group_members(pgid)}")

    # A1: old synchronous exec keeps its disconnect-kills-child contract.
    async def test_old_exec_disconnect_still_kills_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "pid"
            client = await self.connect()
            task = asyncio.create_task(client.exec(f"echo $$ > {pid_file}; sleep 30"))
            for _ in range(200):
                if pid_file.exists() and pid_file.read_text().strip():
                    break
                await asyncio.sleep(0.02)
            pgid = int(pid_file.read_text())
            client.writer.transport.abort()  # transport loss, not a graceful cancel
            with self.assertRaises(RDRClientError):
                await task
            await self.assert_group_gone(pgid)

    # A2: compiler-like output survives the starting client's disconnect.
    async def test_fresh_client_reads_final_output_after_disconnect(self) -> None:
        command = (
            "sleep 0.3; for i in $(seq 1 300); do echo \"cc -c file$i.c\"; "
            "echo \"file$i.c: warning: unused\" >&2; done; exit 3"
        )
        starter = await self.connect()
        record = await starter.start_process(command, execution_id="build-1")
        self.assertEqual(record["state"], "running")
        self.assertFalse(record["reused"])
        await starter.close()

        fresh = await self.connect()
        self.assertIn("build-1", [item["execution_id"] for item in await fresh.list_processes()])
        stdout, stdout_meta = await self.read_all(fresh, "build-1", "stdout", max_bytes=1000)
        stderr, _ = await self.read_all(fresh, "build-1", "stderr")
        final = await fresh.get_process("build-1")

        self.assertEqual(
            stdout, b"".join(b"cc -c file%d.c\n" % i for i in range(1, 301))
        )
        # `bash -lc` profiles may print notices to stderr before the command.
        self.assertTrue(
            stderr.endswith(b"".join(b"file%d.c: warning: unused\n" % i for i in range(1, 301)))
        )
        self.assertEqual(stdout_meta["state"], "exited")
        self.assertEqual(final["state"], "exited")
        self.assertEqual(final["exit_code"], 3)
        self.assertEqual(final["streams"]["stdout"]["latest"], len(stdout))

    # A2: ACK loss -> query by id; same id + params never runs twice.
    async def test_start_ack_loss_is_recovered_by_id_without_second_side_effect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "side-effect"
            command = f"echo ran >> {marker}; sleep 0.3"

            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            await write_frame(writer, {"type": "auth", "token": "secret"})
            ready, _ = await read_frame(reader)
            self.assertEqual(ready["type"], "ready")
            await write_frame(
                writer,
                {
                    "type": "process.start",
                    "request_id": "lost",
                    "execution_id": "once",
                    "command": command,
                    "stdin": False,
                },
            )
            writer.close()  # the start ACK is never read
            await writer.wait_closed()

            client = await self.connect()
            for _ in range(100):
                try:
                    found = await client.get_process("once")
                    break
                except RDRClientError as exc:
                    self.assertEqual(exc.code, "not_found")
                    await asyncio.sleep(0.02)
            self.assertEqual(found["command"], command)

            retried = await client.start_process(command, execution_id="once")
            self.assertTrue(retried["reused"])
            with self.assertRaises(RDRClientError) as conflict:
                await client.start_process("echo other", execution_id="once")
            self.assertEqual(conflict.exception.code, "conflict")

            await self.wait_done(client, "once")
            self.assertEqual(marker.read_text(), "ran\n")

    # A2: restart is not falsely recovered.
    async def test_restart_reports_new_epoch_and_not_found(self) -> None:
        client = await self.connect()
        await client.start_process("sleep 30", execution_id="survivor")
        old_epoch = client.epoch
        pgid = (await client.get_process("survivor"))["pid"]

        await self.restart_server()
        await self.assert_group_gone(pgid)
        fresh = await self.connect()
        self.assertNotEqual(fresh.epoch, old_epoch)
        with self.assertRaises(RDRClientError) as missing:
            await fresh.get_process("survivor")
        self.assertEqual(missing.exception.code, "not_found")
        with self.assertRaises(RDRClientError) as stale:
            await fresh.get_process("survivor", epoch=old_epoch)
        self.assertEqual(stale.exception.code, "epoch_mismatch")

    # A3: interactive python on one PTY, independent cursors, partial disconnect, reattach.
    async def test_python_pty_independent_readers_and_reattach(self) -> None:
        first = await self.connect()
        primary = await first.open_terminal(command="python3 -q -i -u", terminal_id="py")
        second = await self.connect()
        observer = await second.attach_terminal("py")
        reader = await self.connect()

        await primary.write(b"x = 41\n")
        await primary.write(b"print(x + 1)\n")
        _, cursor_a = await self.read_terminal_until(reader, "py", b"42", 0)
        await self.read_attached_until(observer, b"42")

        # Reader B starts later; its reads never move reader A or the attachments.
        await primary.write(b"print('b-only', x)\n")
        tail, cursor_b = await self.read_terminal_until(reader, "py", b"b-only 41", cursor_a)
        _, again = await reader.read_terminal("py", cursor=0, max_bytes=1 << 20)
        self.assertIn(b"42", again)
        self.assertIn(b"b-only 41", again)
        self.assertGreater(cursor_b, cursor_a)

        await first.close()  # one attachment disconnects, the other stays
        await observer.write(b"x += 100\nprint(x)\n")
        await self.read_attached_until(observer, b"141")
        await second.close()
        for _ in range(100):
            handle = self.server.get_terminal("py")
            if handle is not None and handle.attachment_count == 0:
                break
            await asyncio.sleep(0.01)

        third = await self.connect()
        returned = await third.attach_terminal("py")
        await returned.write(b"print('state', x)\n")
        await self.read_attached_until(returned, b"state 141")
        await returned.close()

    @unittest.skipUnless(shutil.which("gdb"), "gdb not installed")
    async def test_gdb_pty_survives_reconnect(self) -> None:
        client = await self.connect()
        await client.open_terminal(command="gdb -q -nx", terminal_id="gdb")
        reader = await self.connect()
        _, cursor = await self.read_terminal_until(reader, "gdb", b"(gdb)", 0)
        await client.close()

        again = await self.connect()
        terminal = await again.attach_terminal("gdb")
        await terminal.write(b"set $v = 6\nprint $v * 7\n")
        await self.read_attached_until(terminal, b"= 42")
        text, _ = await self.read_terminal_until(reader, "gdb", b"= 42", cursor)
        self.assertIn(b"= 42", text)
        await terminal.close()

    # A3: a stalled attachment cannot block the PTY producer or its exit.
    async def test_stalled_attachment_does_not_block_terminal(self) -> None:
        await self.restart_server(terminal_history_bytes=256 * 1024)
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        await write_frame(writer, {"type": "auth", "token": "secret"})
        await read_frame(reader)
        total = 8_000_000
        await write_frame(
            writer,
            {
                "type": "terminal.open",
                "request_id": "slow",
                "terminal_id": "flood",
                "command": f"stty -opost; head -c {total} /dev/zero | tr '\\0' a; printf END",
            },
        )
        # The raw client never reads again while the terminal floods.
        observer = await self.connect()

        async def finished() -> dict:
            while True:
                try:
                    record = await observer.get_terminal("flood")
                except RDRClientError:
                    record = {"state": "missing"}
                if record["state"] == "exited":
                    return record
                await asyncio.sleep(0.05)

        record = await asyncio.wait_for(finished(), 15)
        self.assertEqual(record["output"]["latest"], total + 3)
        self.assertLessEqual(
            record["output"]["latest"] - record["output"]["earliest"], 256 * 1024
        )
        _, tail = await observer.read_terminal("flood", cursor=record["output"]["latest"] - 3)
        self.assertEqual(tail, b"END")

        # Once it reads, the stalled client sees an explicit gap, then exit.
        frames = []
        while True:
            header, _ = await asyncio.wait_for(read_frame(reader), 5)
            frames.append(header)
            if header["type"] == "terminal.exit":
                break
        self.assertTrue(any(frame.get("truncated") for frame in frames))
        writer.close()
        await writer.wait_closed()

    # A3: cancel / revoke / shutdown leave no process groups behind.
    async def test_cancel_kills_whole_process_group(self) -> None:
        client = await self.connect()
        script = (
            "import subprocess, sys\n"
            "argv = [sys.executable, '-I', '-c', 'import time; time.sleep(30)']\n"
            "children = [subprocess.Popen(argv) for _ in range(2)]\n"
            "print('CHILDREN', *(child.pid for child in children), flush=True)\n"
            "for child in children:\n"
            "    child.wait()\n"
        )
        record = await client.start_process(
            f"exec {shlex.quote(sys.executable)} -I -c {shlex.quote(script)}", execution_id="grp"
        )

        async def child_pids() -> tuple[int, int]:
            cursor, output = 0, b""
            while True:
                page, data = await client.read_process("grp", cursor=cursor, wait=1)
                cursor = page["next"]
                output += data
                for line in output.split(b"\n")[:-1]:
                    if line.startswith(b"CHILDREN "):
                        _, first, second = line.split()
                        return int(first), int(second)
                if page["eof"]:
                    stderr, _ = await self.read_all(client, "grp", "stderr")
                    self.fail(f"process exited before reporting its children: {stderr!r}")

        first, second = await asyncio.wait_for(child_pids(), timeout=10)
        group = live_group_members(record["pid"])
        self.assertTrue({record["pid"], first, second}.issubset(group), (first, second, group))
        cancelled = await client.cancel_process("grp")
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(cancelled["cancel_reason"], "client")
        await self.assert_group_gone(record["pid"])

    async def test_cancel_kills_members_that_ignore_sigterm_after_leader_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            child_pid = Path(tmp) / "child"
            script = (
                "import os, signal, sys, time\n"
                "if os.fork() == 0:\n"
                "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "    fd = os.open(os.devnull, os.O_RDWR)\n"
                "    os.dup2(fd, 1); os.dup2(fd, 2)\n"
                f"    open({str(child_pid)!r}, 'w').write(str(os.getpid()))\n"
                "    time.sleep(30)\n"
                "    sys.exit(0)\n"
                "time.sleep(30)\n"
            )
            client = await self.connect()
            record = await client.start_process(
                "exec python3 -c \"$SCRIPT\"", execution_id="stubborn", env={"SCRIPT": script}
            )
            for _ in range(200):
                if child_pid.exists() and child_pid.read_text():
                    break
                await asyncio.sleep(0.02)
            child = int(child_pid.read_text())
            self.assertIn(child, live_group_members(record["pid"]))

            cancelled = await client.cancel_process("stubborn")
            self.assertEqual(cancelled["state"], "cancelled")
            self.assertEqual(live_group_members(record["pid"]), [])

    async def test_stale_epoch_cannot_write_or_cancel_a_reused_id(self) -> None:
        client = await self.connect()
        await client.start_process("cat", execution_id="reused", stdin=True)
        old_epoch = client.epoch
        await self.restart_server()

        fresh = await self.connect()
        await fresh.start_process("cat", execution_id="reused", stdin=True)
        for call in (
            fresh.write_process("reused", b"x", epoch=old_epoch),
            fresh.cancel_process("reused", epoch=old_epoch),
        ):
            with self.assertRaises(RDRClientError) as stale:
                await call
            self.assertEqual(stale.exception.code, "epoch_mismatch")
        self.assertEqual((await fresh.get_process("reused"))["state"], "running")
        await fresh.cancel_process("reused", epoch=fresh.epoch)

    async def test_close_fails_pending_exec_instead_of_hanging(self) -> None:
        client = await self.connect()
        task = asyncio.create_task(client.exec("sleep 30"))
        await asyncio.sleep(0.2)
        await client.close()
        with self.assertRaisesRegex(RDRClientError, "connection closed"):
            await asyncio.wait_for(task, 5)

    def test_limit_flags_and_env(self) -> None:
        from rdr.server import build_parser, runtime_limits

        with patch.dict(os.environ, {"RDR_TERMINAL_HISTORY_BYTES": "1M", "RDR_MAX_TERMINALS": "8"}):
            limits = runtime_limits(build_parser().parse_args(["--max-active-processes", "2"]))
        self.assertEqual(
            (limits["terminal_history_bytes"], limits["max_terminals"], limits["max_active_processes"]),
            (1 << 20, 8, 2),
        )
        with patch.dict(os.environ, {"RDR_PROCESS_HISTORY_BYTES": "0"}):
            with self.assertRaises(SystemExit):
                build_parser()
        server = RDRServer("127.0.0.1", 0, ())
        self.assertEqual(server.limits["worst_case_output_bytes"], 224 << 20)

    async def test_revoke_ends_processes_and_terminals(self) -> None:
        client = await self.connect("secret")
        record = await client.start_process("sleep 30 & wait", execution_id="revoked")
        await client.open_terminal(command="sleep 30", terminal_id="revoked-pty")
        terminal_pid = self.server.get_terminal("revoked-pty").pid
        await client.close()

        await self.server.set_tokens(("rotated",))
        await self.assert_group_gone(record["pid"])
        await self.assert_group_gone(terminal_pid)
        survivor = await self.connect("rotated")
        self.assertEqual(await survivor.list_processes(), [])
        self.assertEqual(await survivor.list_terminals(), [])

    async def test_shutdown_ends_processes(self) -> None:
        client = await self.connect()
        record = await client.start_process("sleep 30 & wait", execution_id="shutdown")
        await self.server.close()
        await self.assert_group_gone(record["pid"])

    # A4: bounded memory, record caps, TTL, active limit.
    async def test_history_and_record_limits_are_enforced(self) -> None:
        limit = 64 * 1024
        await self.restart_server(
            process_history_bytes=limit, max_finished_records=2, max_active_processes=1
        )
        client = await self.connect()
        await client.start_process("sleep 30", execution_id="busy")
        with self.assertRaises(RDRClientError) as full:
            await client.start_process("true", execution_id="second")
        self.assertEqual(full.exception.code, "limit")
        await client.cancel_process("busy")

        for name in ("big-1", "big-2", "big-3"):
            await client.start_process("head -c 1000000 /dev/zero", execution_id=name)
            record = await self.wait_done(client, name)
            bounds = record["streams"]["stdout"]
            self.assertEqual(bounds["latest"], 1_000_000)
            self.assertEqual(bounds["latest"] - bounds["earliest"], limit)

        retained = [item["execution_id"] for item in await client.list_processes()]
        self.assertEqual(retained, ["big-2", "big-3"])
        with self.assertRaises(RDRClientError) as evicted:
            await client.get_process("big-1")
        self.assertEqual(evicted.exception.code, "not_found")

        meta, data = await client.read_process("big-3", cursor=0, max_bytes=10)
        self.assertTrue(meta["truncated"])
        self.assertEqual(meta["start"], 1_000_000 - limit)
        self.assertEqual(len(data), 10)

        await self.restart_server(finished_ttl_seconds=0.2)
        client = await self.connect()
        await client.start_process("true", execution_id="short-lived")
        await self.wait_done(client, "short-lived")
        await asyncio.sleep(0.3)
        self.assertEqual(await client.list_processes(), [])

    # A4: exact bytes, exit ordering, independent re-read, invalid cursors.
    async def test_cursor_reads_are_exact_and_validated(self) -> None:
        client = await self.connect()
        expected = b"".join(b"%d\n" % i for i in range(1, 50001))
        await client.start_process("seq 1 50000", execution_id="seq")

        # Final state is published only after the output is fully drained.
        record = await self.wait_done(client, "seq")
        self.assertEqual(record["streams"]["stdout"]["latest"], len(expected))

        first, meta = await self.read_all(client, "seq", "stdout", max_bytes=7000)
        second, _ = await self.read_all(client, "seq", "stdout")
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)
        self.assertEqual((meta["state"], meta["exit_code"]), ("exited", 0))

        for cursor in (-1, len(expected) + 1, "0", True):
            with self.assertRaises(RDRClientError) as invalid:
                await client.read_process("seq", cursor=cursor)  # type: ignore[arg-type]
            self.assertEqual(invalid.exception.code, "invalid_cursor")
        with self.assertRaises(RDRClientError) as bad_stream:
            await client.read_process("seq", stream="stdall")
        self.assertEqual(bad_stream.exception.code, "invalid")
        with self.assertRaises(RDRClientError) as unknown:
            await client.read_process("nope")
        self.assertEqual(unknown.exception.code, "not_found")

    async def test_stdin_eof_and_timeout(self) -> None:
        client = await self.connect()
        await client.start_process("cat", execution_id="cat", stdin=True)
        self.assertEqual(await client.write_process("cat", b"abc"), 3)
        await client.write_process("cat", b"", eof=True)
        record = await self.wait_done(client, "cat")
        out, _ = await self.read_all(client, "cat", "stdout")
        self.assertEqual((out, record["exit_code"], record["stdin"]), (b"abc", 0, "closed"))
        with self.assertRaises(RDRClientError) as closed:
            await client.write_process("cat", b"late")
        self.assertEqual(closed.exception.code, "invalid_state")

        await client.start_process("sleep 30", execution_id="slow", timeout=0.2)
        record = await self.wait_done(client, "slow")
        self.assertEqual((record["state"], record["signal"]), ("timed_out", 15))

    async def test_finished_terminal_remains_queryable(self) -> None:
        client = await self.connect()
        await client.open_terminal(command="printf done-marker; exit 5", terminal_id="short")
        for _ in range(200):
            if "short" not in self.server.terminals:
                break
            await asyncio.sleep(0.01)
        record = await client.get_terminal("short")
        self.assertEqual((record["state"], record["exit_code"]), ("exited", 5))
        meta, data = await client.read_terminal("short")
        self.assertIn(b"done-marker", data)
        self.assertTrue(meta["eof"])
        other = await self.connect()
        with self.assertRaisesRegex(RDRClientError, "unknown terminal"):
            await other.attach_terminal("short")
        reopened = await other.open_terminal(command="sleep 30", terminal_id="short")
        self.assertEqual((await client.get_terminal("short"))["state"], "running")
        await reopened.close()

    # Mixed versions: old client on new server; new client on old server.
    async def test_old_client_frames_work_on_new_server(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            await write_frame(writer, {"type": "auth", "token": "secret", "protocol": 1})
            ready, _ = await read_frame(reader)
            self.assertEqual(ready["protocol"], 1)
            self.assertIn("process.v1", ready["capabilities"])
            await write_frame(
                writer, {"type": "exec.start", "request_id": "r", "command": "printf old"}
            )
            types, out = [], b""
            while not types or types[-1] != "exec.exit":
                header, payload = await asyncio.wait_for(read_frame(reader), 5)
                types.append(header["type"])
                if header["type"] == "exec.stdout":
                    out += payload
            self.assertEqual((types[0], out), ("exec.started", b"old"))
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_new_client_reports_unsupported_on_old_server(self) -> None:
        received: list[str] = []

        async def old_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await read_frame(reader)
            await write_frame(writer, {"type": "ready", "protocol": 1, "identity": {}})
            try:
                while True:
                    header, _ = await read_frame(reader)
                    received.append(header["type"])
            except asyncio.IncompleteReadError:
                pass
            finally:
                # asyncio >= 3.12 Server.wait_closed() waits for open connections.
                writer.close()
                await writer.wait_closed()

        listener = await asyncio.start_server(old_server, "127.0.0.1", 0)
        port = listener.sockets[0].getsockname()[1]
        client = RDRClient("127.0.0.1", port, "secret")
        await client.connect()
        try:
            for call in (client.start_process("true"), client.list_terminals()):
                with self.assertRaises(RDRClientError) as unsupported:
                    await call
                self.assertEqual(unsupported.exception.code, "unsupported")
            self.assertEqual(received, [])
        finally:
            await client.close()
            listener.close()
            await listener.wait_closed()

    async def test_cli_process_round_trip(self) -> None:
        async def run(*argv: str) -> tuple[int, str]:
            out = io.StringIO()
            with patch.dict(os.environ, {"RDR_TOKEN": "secret"}), redirect_stdout(out):
                code = await cli.run(cli.build_parser().parse_args(list(argv)))
            return code, out.getvalue()

        endpoint = f"127.0.0.1:{self.port}"
        code, out = await run("process", "start", endpoint, "printf cli-out; exit 4", "--id", "cli-1")
        self.assertEqual((code, json.loads(out)["execution_id"]), (0, "cli-1"))
        code, out = await run("process", "read", endpoint, "cli-1", "--follow", "--json")
        lines = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(code, 4)
        self.assertEqual("".join(line["text"] for line in lines), "cli-out")
        self.assertTrue(lines[-1]["eof"])
        code, out = await run("process", "list", endpoint)
        self.assertEqual([item["execution_id"] for item in json.loads(out)], ["cli-1"])
        code, out = await run("terminal", "list", endpoint)
        self.assertEqual(json.loads(out), [])


if __name__ == "__main__":
    unittest.main()
