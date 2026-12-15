from __future__ import annotations

import asyncio
import codecs
import os
import signal
import struct
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .history import OutputHistory, read_history
from .process import WINDOWS, parse_signal, terminate_process_group
from .protocol import LockedFrameWriter

_CHUNK = 256 * 1024
_REPLAY_LIMIT = 4 * 1024 * 1024
_CONPTY_EOF_GRACE = 2.0


@dataclass
class _Attachment:
    sender: LockedFrameWriter
    cursor: int
    task: asyncio.Task[None] | None = None


class _PosixPty:
    """POSIX pseudo-terminal: the child is posix_spawned into a new session."""

    def __init__(self, pid: int, master_fd: int, loop: asyncio.AbstractEventLoop) -> None:
        self.pid = pid
        self.master_fd = master_fd
        self.loop = loop

    @classmethod
    def spawn(
        cls, command: str | None, cwd: str | None, child_env: dict[str, str], rows: int, cols: int
    ) -> "_PosixPty":
        master_fd, slave_fd = os.openpty()
        try:
            slave_name = os.ttyname(slave_fd)
        finally:
            os.close(slave_fd)

        shell = child_env.get("SHELL", "/bin/bash")
        if cwd:
            child_env["RDR_CWD"] = cwd
            if command:
                child_env["RDR_COMMAND"] = command
                argv = [
                    shell,
                    "-lc",
                    'cd -- "$RDR_CWD" && exec "$SHELL" -lc "$RDR_COMMAND"',
                ]
            else:
                argv = [shell, "-lc", 'cd -- "$RDR_CWD" && exec "$SHELL" -l']
        elif command:
            argv = [shell, "-lc", command]
        else:
            argv = [shell, "-l"]

        # Open the slave inside the new session. This gives the child a real
        # controlling terminal without forkpty() in a potentially threaded process.
        file_actions = [
            (os.POSIX_SPAWN_OPEN, 0, slave_name, os.O_RDWR, 0),
            (os.POSIX_SPAWN_DUP2, 0, 1),
            (os.POSIX_SPAWN_DUP2, 0, 2),
        ]
        spawn = os.posix_spawn if os.path.isabs(shell) else os.posix_spawnp
        sigdefault = (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE)
        try:
            pid = spawn(
                shell,
                argv,
                child_env,
                file_actions=file_actions,
                setsid=True,
                setsigdef=sigdefault,
            )
        except Exception as exc:
            # builds against a spawn.h without POSIX_SPAWN_SETSID (standalone/manylinux)
            if not (isinstance(exc, NotImplementedError) and "setsid" in str(exc)):
                os.close(master_fd)
                raise
            try:
                pid = cls._spawn_through_helper(slave_name, shell, argv, child_env, sigdefault)
            except BaseException:
                os.close(master_fd)
                raise

        os.set_blocking(master_fd, False)
        device = cls(pid, master_fd, asyncio.get_running_loop())
        device.resize(rows, cols)
        return device

    @staticmethod
    def _spawn_through_helper(
        slave_name: str, shell: str, argv: list[str], child_env: dict[str, str],
        sigdefault: tuple[int, ...],
    ) -> int:
        """posix_spawn without setsid(): the child's first process makes the session.

        The helper is a fresh interpreter (-I, so client env cannot break its
        startup), not a fork of this (threaded) process: it calls setsid(),
        opens the slave as its controlling terminal, then execs the shell, so
        the pid and the session stay the same as the direct path and
        killpg(pid) still reaches the whole tree. It reports setsid through
        fd 3 and spawn waits for that, so no caller can signal the pid while
        it is still in the parent's process group.
        """
        import selectors
        import sys

        helper = (
            "import os, signal, sys\n"
            "os.setsid()\n"
            "os.write(3, b'1')\n"
            "os.close(3)\n"
            # Python ignores SIGPIPE; SIG_IGN would survive the exec.
            "for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM,\n"
            "            signal.SIGHUP, signal.SIGPIPE):\n"
            "    signal.signal(sig, signal.SIG_DFL)\n"
            "fd = os.open(sys.argv[1], os.O_RDWR)\n"
            "for target in (0, 1, 2):\n"
            "    os.dup2(fd, target)\n"
            "if fd > 2:\n"
            "    os.close(fd)\n"
            "os.execvpe(sys.argv[2], sys.argv[2:], os.environ)\n"
        )
        # Hold the slave open across the spawn. While the interpreter starts,
        # a master with no open slave reads EIO, which the reader would take
        # for EOF.
        slave_fd = ready_r = ready_w = -1
        pid = -1
        try:
            slave_fd = os.open(slave_name, os.O_RDWR)
            ready_r, ready_w = os.pipe()
            try:
                pid = os.posix_spawn(
                    sys.executable,
                    [sys.executable, "-I", "-c", helper, slave_name, shell, *argv[1:]],
                    child_env,
                    file_actions=[
                        (os.POSIX_SPAWN_DUP2, slave_fd, 0),
                        (os.POSIX_SPAWN_DUP2, slave_fd, 1),
                        (os.POSIX_SPAWN_DUP2, slave_fd, 2),
                        (os.POSIX_SPAWN_DUP2, ready_w, 3),
                    ],
                    setsigdef=sigdefault,
                )
            finally:
                os.close(ready_w)
                ready_w = -1
                os.close(slave_fd)
                slave_fd = -1
            ready = False
            with selectors.DefaultSelector() as selector:
                selector.register(ready_r, selectors.EVENT_READ)
                if selector.select(10.0):
                    ready = os.read(ready_r, 1) == b"1"
            if not ready:
                raise RuntimeError("terminal helper exited before creating its session")
            return pid
        except BaseException:
            if pid > 0:
                # The helper is not returned to the caller; do not leave it behind.
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    os.waitpid(pid, 0)
                except (OSError, ChildProcessError):
                    pass
            raise
        finally:
            for fd in (ready_w, slave_fd, ready_r):
                if fd >= 0:
                    os.close(fd)

    def start(self, on_data: Callable[[bytes], None]) -> None:
        def readable() -> None:
            try:
                data = os.read(self.master_fd, _CHUNK)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            if data:
                on_data(data)
            else:
                self._stop_reader()

        self.loop.add_reader(self.master_fd, readable)

    def _stop_reader(self) -> None:
        try:
            self.loop.remove_reader(self.master_fd)
        except Exception:
            pass

    async def wait(self, on_data: Callable[[bytes], None]) -> tuple[int | None, int | None]:
        _, status = await asyncio.to_thread(os.waitpid, self.pid, 0)
        self._stop_reader()

        # Drain bytes that reached the PTY before child exit but not yet the event loop.
        while True:
            try:
                data = os.read(self.master_fd, _CHUNK)
            except (BlockingIOError, OSError):
                break
            if not data:
                break
            on_data(data)

        try:
            os.close(self.master_fd)
        except OSError:
            pass

        if os.WIFEXITED(status):
            return os.WEXITSTATUS(status), None
        if os.WIFSIGNALED(status):
            return None, os.WTERMSIG(status)
        return None, None

    async def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            try:
                written = os.write(self.master_fd, view)
                view = view[written:]
            except BlockingIOError:
                await asyncio.sleep(0)

    def resize(self, rows: int, cols: int) -> None:
        import fcntl
        import termios

        fcntl.ioctl(
            self.master_fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, cols, 0, 0),
        )

    def send_signal(self, sig: signal.Signals) -> None:
        try:
            os.killpg(self.pid, sig)
        except ProcessLookupError:
            pass

    async def terminate(self) -> None:
        await terminate_process_group(self.pid)


class _ConPty:
    """Windows pseudo console through pywinpty's ConPTY backend (extra ``windows``).

    ConPTY speaks text: output arrives as ``str`` and is stored as UTF-8;
    input bytes are decoded incrementally so a UTF-8 sequence split across
    writes is not mangled. A blocking reader thread feeds the same history
    the POSIX backend feeds; exit is published after it reaches EOF.
    """

    def __init__(self, pty: Any, loop: asyncio.AbstractEventLoop) -> None:
        self.pty = pty
        self.pid = int(pty.pid)
        self.loop = loop
        self._eof = asyncio.Event()
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._terminating: asyncio.Task[None] | None = None

    @classmethod
    def spawn(
        cls, command: str | None, cwd: str | None, child_env: dict[str, str], rows: int, cols: int
    ) -> "_ConPty":
        try:
            from winpty import PTY, Backend
        except ImportError as exc:
            raise RuntimeError(
                "Windows terminals need the ConPTY backend: pip install 'rdr-runtime[windows]'"
            ) from exc
        pty = PTY(cols, rows, backend=Backend.ConPTY)
        shell = child_env.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        # cmd.exe /s strips the outer quotes and runs the rest verbatim, as subprocess shell=True does.
        cmdline = f' /d /s /c "{command}"' if command else None
        block = "\0".join(f"{key}={value}" for key, value in child_env.items()) + "\0"
        pty.spawn(shell, cmdline=cmdline, cwd=cwd or os.getcwd(), env=block)
        return cls(pty, asyncio.get_running_loop())

    def start(self, on_data: Callable[[bytes], None]) -> None:
        pty = self.pty

        def pump() -> None:
            try:
                while True:
                    text = pty.read(blocking=True)
                    if text:
                        self.loop.call_soon_threadsafe(on_data, text.encode("utf-8", "replace"))
                    elif pty.iseof():
                        return
                    else:
                        time.sleep(0.01)
            except Exception:
                return
            finally:
                self.loop.call_soon_threadsafe(self._eof.set)

        threading.Thread(target=pump, name=f"rdr-conpty-{self.pid}", daemon=True).start()

    async def wait(self, on_data: Callable[[bytes], None]) -> tuple[int | None, int | None]:
        exited_at = None
        deadline = None
        while not self._eof.is_set():
            # get_exitstatus() is authoritative; isalive() and iseof() can lag on Windows.
            if exited_at is None and (self.pty.get_exitstatus() is not None or not self.pty.isalive()):
                exited_at = deadline = time.monotonic()
            # pywinpty >= 3.1.2 reaches EOF after exit; bound the wait in case it does not.
            if deadline is not None and time.monotonic() - deadline > _CONPTY_EOF_GRACE:
                break
            await asyncio.sleep(0.05)
        if deadline is None:
            deadline = time.monotonic() + _CONPTY_EOF_GRACE
        while self.pty.isalive() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        status = self.pty.get_exitstatus()
        if not self._eof.is_set():
            try:  # unblock the reader thread so it drops its reference
                self.pty.cancel_io()
            except Exception:
                pass
        # The pseudo console (and its conhost) lives until the PTY object is freed;
        # an archived terminal must not keep it.
        self.pty = None
        return status, None

    async def write(self, data: bytes) -> None:
        text = self._decoder.decode(data)
        if text:
            await asyncio.to_thread(self.pty.write, text)

    def resize(self, rows: int, cols: int) -> None:
        self.pty.set_size(cols, rows)

    def send_signal(self, sig: signal.Signals) -> None:
        # Consoles have no signals: Ctrl-C is input; anything else ends the tree.
        if sig == signal.SIGINT:
            self.pty.write("\x03")
        elif self._terminating is None:
            # Kept on self: the loop holds tasks only weakly.
            self._terminating = self.loop.create_task(self.terminate())

    async def terminate(self) -> None:
        await terminate_process_group(self.pid)


@dataclass
class TerminalHandle:
    terminal_id: str
    pid: int
    device: Any  # _PosixPty or _ConPty
    loop: asyncio.AbstractEventLoop
    history: OutputHistory
    command: str | None = None
    max_attachments: int = 2
    wait_task: asyncio.Task[None] | None = None
    closed: bool = False
    exit_code: int | None = None
    exit_signal: int | None = None
    instance: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    attachments: dict[LockedFrameWriter, _Attachment] = field(default_factory=dict)
    # Start of output that no attachment has received yet; the next attach
    # replays from here. None while some attachment is receiving output.
    replay_cursor: int | None = 0
    # False when revoke/shutdown discards the terminal instead of archiving it.
    archive: bool = True
    attachment_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    input_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    async def open(
        cls,
        *,
        terminal_id: str,
        command: str | None,
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
        max_attachments: int = 2,
        history_limit: int = _REPLAY_LIMIT,
    ) -> "TerminalHandle":
        if WINDOWS:
            backend: Any = _ConPty
        elif os.name == "posix" and hasattr(os, "posix_spawn"):
            backend = _PosixPty
        else:
            raise RuntimeError("PTY terminals need POSIX posix_spawn or Windows ConPTY")
        if max_attachments < 1:
            raise ValueError("max_attachments must be >= 1")

        child_env = os.environ.copy()
        if env:
            child_env.update({str(k): str(v) for k, v in env.items()})
        device = backend.spawn(command, cwd, child_env, rows, cols)

        handle = cls(
            terminal_id=terminal_id,
            pid=device.pid,
            device=device,
            loop=asyncio.get_running_loop(),
            history=OutputHistory(history_limit),
            command=command,
            max_attachments=max_attachments,
        )
        handle._start()
        return handle

    def _start(self) -> None:
        # Never blocks on readers: history is bounded and each attachment
        # drains it at its own pace.
        self.device.start(self.history.append)
        self.wait_task = asyncio.create_task(self._wait_for_exit())

    @property
    def attachment_count(self) -> int:
        return len(self.attachments)

    async def _deliver(self, attachment: _Attachment) -> None:
        sender = attachment.sender
        try:
            while True:
                if attachment.cursor < self.history.latest:
                    start, data = self.history.read(attachment.cursor, _CHUNK)
                    header: dict[str, object] = {
                        "type": "terminal.output",
                        "terminal_id": self.terminal_id,
                    }
                    if start > attachment.cursor:
                        header["truncated"] = True
                        header["dropped_bytes"] = start - attachment.cursor
                    previous = attachment.cursor
                    attachment.cursor = start + len(data)
                    try:
                        await sender.send(header, data)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        attachment.cursor = previous
                        raise
                    continue
                if self.history.closed:
                    await sender.send(
                        {
                            "type": "terminal.exit",
                            "terminal_id": self.terminal_id,
                            "exit_code": self.exit_code,
                            "signal": self.exit_signal,
                        }
                    )
                    async with self.attachment_lock:  # exit is the last frame; nothing to detach
                        if self.attachments.get(sender) is attachment:
                            del self.attachments[sender]
                    return
                await self.history.wait(attachment.cursor)
        except asyncio.CancelledError:
            raise
        except Exception:
            async with self.attachment_lock:
                if self.attachments.get(sender) is attachment:
                    del self.attachments[sender]
                    self._owe_replay(attachment)

    def _owe_replay(self, attachment: _Attachment) -> None:
        if not self.attachments and self.replay_cursor is None:
            self.replay_cursor = attachment.cursor

    async def _wait_for_exit(self) -> None:
        self.exit_code, self.exit_signal = await self.device.wait(self.history.append)
        self.ended_at = time.time()
        self.closed = True
        # Exit is published after the final bytes; attachments send it once drained.
        self.history.close()

    async def attach(self, sender: LockedFrameWriter) -> tuple[int, bool]:
        """Attach one transport and replay output produced with zero attachments."""
        async with self.attachment_lock:
            if self.closed:
                raise RuntimeError("terminal is closed")
            if sender in self.attachments:
                return 0, False
            if len(self.attachments) >= self.max_attachments:
                raise RuntimeError(
                    f"terminal attachment limit reached ({self.max_attachments})"
                )

            # Replay exists only for periods where no client was attached. The
            # first returning attachment consumes it; later simultaneous viewers
            # receive live output from the point they attach.
            latest = self.history.latest
            if self.replay_cursor is None:
                start, truncated = latest, False
            else:
                start = max(
                    self.replay_cursor, self.history.earliest, latest - _REPLAY_LIMIT
                )
                truncated = start > self.replay_cursor
                self.replay_cursor = None
            attachment = _Attachment(sender, start)
            attachment.task = asyncio.create_task(self._deliver(attachment))
            self.attachments[sender] = attachment
            return latest - start, truncated

    async def detach(self, sender: LockedFrameWriter) -> bool:
        async with self.attachment_lock:
            attachment = self.attachments.pop(sender, None)
            if attachment is None:
                return False
            if attachment.task is not None:
                attachment.task.cancel()
            if not self.closed:
                self._owe_replay(attachment)
            return True

    def is_attached_to(self, sender: LockedFrameWriter) -> bool:
        return sender in self.attachments

    async def read(
        self, cursor: object, max_bytes: int, wait: float
    ) -> tuple[dict[str, object], bytes]:
        meta, data = await read_history(self.history, cursor, max_bytes, wait)
        return {
            "terminal_id": self.terminal_id,
            "instance": self.instance,
            "state": "exited" if self.closed else "running",
            "exit_code": self.exit_code,
            "signal": self.exit_signal,
            **meta,
        }, data

    def to_dict(self) -> dict[str, object]:
        return {
            "terminal_id": self.terminal_id,
            "instance": self.instance,
            "command": self.command,
            "pid": self.pid,
            "state": "exited" if self.closed else "running",
            "exit_code": self.exit_code,
            "signal": self.exit_signal,
            "attachments": len(self.attachments),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "output": self.history.bounds(),
        }

    async def write(self, data: bytes) -> None:
        if self.closed:
            raise RuntimeError("terminal is closed")
        async with self.input_lock:
            await self.device.write(data)

    def resize(self, rows: int, cols: int) -> None:
        # After exit the PTY is released and the pid may belong to another process.
        if self.closed:
            raise RuntimeError("terminal is closed")
        self.device.resize(rows, cols)

    def send_signal(self, value: str | int) -> None:
        if self.closed:
            raise RuntimeError("terminal is closed")
        self.device.send_signal(parse_signal(value))

    async def close(self) -> None:
        if self.closed:
            return
        await self.device.terminate()
        if self.wait_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self.wait_task), timeout=2.0)
            except (asyncio.TimeoutError, BrokenPipeError, ConnectionResetError):
                pass
