from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
from typing import Any

from .history import OutputHistory, read_history
from .protocol import OperationError


WINDOWS = os.name == "nt"
_LOGIN_ENV_MARKER = b"__RDR_LOGIN_ENV__"
_LOGIN_ENV: dict[str, str] | None = None
_LOGIN_ENV_FAILED = False


async def _probe_login_env() -> dict[str, str] | None:
    """Capture the login shell's exported environment once (opt-in fast path)."""
    try:
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-lc", "printf %s __RDR_LOGIN_ENV__; env -0",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        data, _ = await process.communicate()
    except OSError:
        return None
    if process.returncode != 0:
        return None
    index = data.find(_LOGIN_ENV_MARKER)
    if index < 0:
        return None
    environment: dict[str, str] = {}
    for item in data[index + len(_LOGIN_ENV_MARKER):].split(b"\0"):
        if not item:
            continue
        key, separator, value = item.partition(b"=")
        if separator:
            environment[os.fsdecode(key)] = os.fsdecode(value)
    return environment or None


async def _login_shell_env() -> dict[str, str] | None:
    global _LOGIN_ENV, _LOGIN_ENV_FAILED
    if _LOGIN_ENV is not None or _LOGIN_ENV_FAILED:
        return _LOGIN_ENV
    environment = await _probe_login_env()
    if environment is None:
        _LOGIN_ENV_FAILED = True
    else:
        _LOGIN_ENV = environment
    return _LOGIN_ENV


def login_shell_cache_enabled() -> bool:
    """Opt-in: set RDR_LOGIN_SHELL_CACHE=1 to reuse the captured login environment."""
    return os.environ.get("RDR_LOGIN_SHELL_CACHE") == "1"


async def warm_login_env() -> None:
    """Capture the login environment before the first command, off the request path."""
    if login_shell_cache_enabled():
        await _login_shell_env()


async def spawn_shell(command: str, **kwargs: Any) -> asyncio.subprocess.Process:
    """Run ``command`` in the platform shell as the leader of a new process group.

    POSIX: ``/bin/bash -lc`` in a new session when the login cache is disabled,
    or ``/bin/bash -c`` with the cached login environment when enabled. Windows:
    ``%COMSPEC% /c`` (via create_subprocess_shell, which applies cmd.exe
    quoting) in a new process group, killed as a tree by ``taskkill /T``.

    The default runs a fresh ``bash -lc`` per command, so profile functions,
    aliases, dynamic environment and non-exported variables keep working. Set
    ``RDR_LOGIN_SHELL_CACHE=1`` to opt into the cached environment. The cache
    preserves exported variables, PATH and the call ``cwd``; profile side
    effects that are not exported (local variables, aliases, functions) are
    not replayed. ``env`` supplies per-command overrides.
    """
    overrides = kwargs.pop("env", None) or {}
    if WINDOWS:
        environment = {**os.environ, **overrides} if overrides else None
        return await asyncio.create_subprocess_shell(
            command, env=environment, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **kwargs
        )
    if login_shell_cache_enabled():
        cached = await _login_shell_env()
        if cached is not None:
            return await spawn_argv(["/bin/bash", "-c", command], env={**cached, **overrides}, **kwargs)
    environment = {**os.environ, **overrides} if overrides else None
    return await asyncio.create_subprocess_exec(
        "/bin/bash", "-lc", command, env=environment, start_new_session=True, **kwargs
    )


async def spawn_argv(argv: list[str], **kwargs: Any) -> asyncio.subprocess.Process:
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
    return await asyncio.create_subprocess_exec(*argv, **options, **kwargs)


async def terminate_process_group(
    pid: int,
    *,
    grace_seconds: float = 1.0,
) -> None:
    """TERM, then KILL, a process group created with a fresh session.

    Liveness is checked on the group, not the leader: a leader that exits on
    TERM must not hide members that ignore it. Linux and BSD/macOS do not
    reuse a number while it still names a live process group, so signalling
    the group is safe until it reports ESRCH, after which we stop.
    On Windows the tree under ``pid`` is force-killed with ``taskkill /T /F``.
    """
    if WINDOWS:
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/T", "/F", "/PID", str(pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
        return
    if not _signal_group(pid, signal.SIGTERM):
        return
    if await _wait_group_gone(pid, grace_seconds):
        return
    if _signal_group(pid, signal.SIGKILL):
        await _wait_group_gone(pid, grace_seconds)


def _signal_group(pgid: int, sig: int) -> bool:
    """Signal the group; False once it no longer exists."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        # A member changed credentials; the group still exists.
        return True
    return True


async def _wait_group_gone(pgid: int, seconds: float) -> bool:
    # Unreaped zombies still answer signal 0; this wait is bounded either way.
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        if not _signal_group(pgid, 0):
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.05)


def parse_signal(name_or_number: str | int) -> signal.Signals:
    if isinstance(name_or_number, int):
        return signal.Signals(name_or_number)

    value = name_or_number.strip().upper()
    if not value.startswith("SIG"):
        value = f"SIG{value}"
    try:
        return signal.Signals(getattr(signal, value))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"unsupported signal: {name_or_number}") from exc


_CHUNK = 256 * 1024
_DRAIN_GRACE_SECONDS = 2.0


class ProcessHandle:
    """A runtime-owned, non-PTY process whose lifetime is independent of
    any client connection. Output goes to bounded per-stream histories; the
    final state is published only after both streams are drained."""

    def __init__(
        self,
        execution_id: str,
        epoch: str,
        params: dict[str, Any],
        *,
        history_limit: int,
    ) -> None:
        self.execution_id = execution_id
        self.epoch = epoch
        self.params = params
        self.streams = {
            "stdout": OutputHistory(history_limit),
            "stderr": OutputHistory(history_limit),
        }
        self.process: asyncio.subprocess.Process | None = None
        self.state = "running"
        self.exit_code: int | None = None
        self.signal: int | None = None
        self.error: str | None = None
        self.cancel_reason: str | None = None
        self.timed_out = False
        self.started_at = time.time()
        self.ended_at: float | None = None
        self.stdin_open = bool(params.get("stdin"))
        self.done = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self._pumps: list[asyncio.Task[None]] = []
        self._input_lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return not self.done.is_set()

    async def start(self) -> None:
        env = self.params.get("env")
        overrides = {str(k): str(v) for k, v in env.items()} if env else None
        try:
            argv = self.params.get("argv")
            if argv is not None:
                spawn, command = spawn_argv, argv
                child_env = {**os.environ, **overrides} if overrides else None
            else:
                spawn, command = spawn_shell, self.params["command"]
                child_env = overrides
            self.process = await spawn(
                command,
                cwd=self.params.get("cwd"),
                env=child_env,
                stdin=asyncio.subprocess.PIPE if self.stdin_open else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            self.error = str(exc)
            self.stdin_open = False
            self._finish("failed")
            return
        if self.cancel_reason is not None:
            # Revoke/shutdown arrived while spawning.
            await terminate_process_group(self.process.pid)
        self.task = asyncio.create_task(
            self._run(), name=f"rdr-process-{self.execution_id}"
        )

    async def _pump(self, stream: asyncio.StreamReader | None, name: str) -> None:
        if stream is None:
            return
        history = self.streams[name]
        while True:
            data = await stream.read(_CHUNK)
            if not data:
                return
            history.append(data)

    async def _run(self) -> None:
        process = self.process
        assert process is not None
        self._pumps = [
            asyncio.create_task(self._pump(process.stdout, "stdout")),
            asyncio.create_task(self._pump(process.stderr, "stderr")),
        ]
        pending: set[asyncio.Task[Any]] = {asyncio.create_task(process.wait()), *self._pumps}
        _, pending = await asyncio.wait(pending, timeout=self.params.get("timeout"))
        if pending and self.cancel_reason is None:
            self.timed_out = True
            await terminate_process_group(process.pid)
            _, pending = await asyncio.wait(pending, timeout=_DRAIN_GRACE_SECONDS)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        returncode = process.returncode
        if returncode is not None and returncode < 0:
            self.signal = -returncode
        else:
            self.exit_code = returncode
        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
        self.stdin_open = False
        if self.cancel_reason is not None:
            self._finish("cancelled")
        elif self.timed_out:
            self._finish("timed_out")
        else:
            self._finish("exited")

    def _finish(self, state: str) -> None:
        self.state = state
        self.ended_at = time.time()
        for history in self.streams.values():
            history.close()
        self.done.set()

    async def write(self, data: bytes, *, eof: bool) -> int:
        async with self._input_lock:
            process = self.process
            if not self.running or process is None:
                raise OperationError("invalid_state", "process is not running")
            if not self.stdin_open or process.stdin is None:
                raise OperationError("invalid_state", "stdin is not open")
            try:
                if data:
                    process.stdin.write(data)
                    await process.stdin.drain()
                if eof:
                    process.stdin.close()
                    self.stdin_open = False
            except (BrokenPipeError, ConnectionResetError) as exc:
                self.stdin_open = False
                raise OperationError("stdin_closed", f"stdin closed: {exc}") from exc
            return len(data)

    async def cancel(self, reason: str) -> None:
        if not self.running:
            return
        if self.cancel_reason is None:
            self.cancel_reason = reason
        if self.process is not None:
            await terminate_process_group(self.process.pid)
        try:
            await asyncio.wait_for(asyncio.shield(self.done.wait()), _DRAIN_GRACE_SECONDS)
        except asyncio.TimeoutError:
            # shortcut: a descendant that left the process group can hold the
            # pipes open; stop reading it instead of waiting forever.
            for task in self._pumps:
                task.cancel()
            await self.done.wait()

    async def read(
        self, stream: object, cursor: object, max_bytes: int, wait: float
    ) -> tuple[dict[str, Any], bytes]:
        history = self.streams.get(stream) if isinstance(stream, str) else None
        if history is None:
            raise OperationError("invalid", "stream must be stdout or stderr")
        meta, data = await read_history(history, cursor, max_bytes, wait)
        return {
            "execution_id": self.execution_id,
            "epoch": self.epoch,
            "stream": stream,
            "state": self.state,
            "exit_code": self.exit_code,
            "signal": self.signal,
            **meta,
        }, data

    def to_dict(self) -> dict[str, Any]:
        process = self.process
        return {
            "execution_id": self.execution_id,
            "epoch": self.epoch,
            "command": self.params.get("command", "fs.search"),
            "cwd": self.params.get("cwd"),
            "timeout": self.params.get("timeout"),
            "pid": process.pid if process is not None else None,
            "state": self.state,
            "exit_code": self.exit_code,
            "signal": self.signal,
            "error": self.error,
            "cancel_reason": self.cancel_reason,
            "stdin": "open" if self.stdin_open else ("closed" if self.params.get("stdin") else "none"),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "streams": {name: h.bounds() for name, h in self.streams.items()},
        }
