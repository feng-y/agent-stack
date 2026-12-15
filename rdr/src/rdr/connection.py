from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
import uuid
from functools import partial
from typing import Any, TYPE_CHECKING

from . import fs_helper, system_process
from .execution import ExecHandle, cancel_exec, run_exec
from .filesystem import FS_CONCURRENCY, MAX_WRITE_BYTES, MUTATIONS, dispatch_fs
from .identity import runtime_identity
from .process import terminate_process_group
from .protocol import (
    CAPABILITIES,
    LockedFrameWriter,
    OperationError,
    ProtocolError,
    read_frame,
)
from .terminal import TerminalHandle
from .transfer import (
    UploadHandle,
    cleanup_upload,
    finish_upload,
    send_file,
    start_upload,
    write_upload,
)

if TYPE_CHECKING:
    from .runtime import RDRServer


logger = logging.getLogger(__name__)

_DEFAULT_READ_BYTES = 64 * 1024
MAX_READ_BYTES = 1 << 20
MAX_READ_WAIT_SECONDS = 30.0
_FS_OPS = frozenset({"read", "read_many", "stat", "resolve", "list", "search"}) | MUTATIONS
_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _read_args(header: dict[str, Any]) -> tuple[object, int, float]:
    max_bytes = header.get("max_bytes", _DEFAULT_READ_BYTES)
    wait = header.get("wait", 0)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise OperationError("invalid", "max_bytes must be a positive integer")
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
        raise OperationError("invalid", "wait must be a non-negative number")
    return (
        header.get("cursor", 0),
        min(max_bytes, MAX_READ_BYTES),
        min(float(wait), MAX_READ_WAIT_SECONDS),
    )


class ClientConnection:
    def __init__(
        self,
        server: "RDRServer",
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        self.sender = LockedFrameWriter(writer)
        self.execs: dict[str, ExecHandle] = {}
        # Connection-local membership only. The runtime owns terminal lifetime.
        self.terminals: dict[str, TerminalHandle] = {}
        self.uploads: dict[str, UploadHandle] = {}
        self.io_tasks: dict[str, asyncio.Task[Any]] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.closed = False

    async def run(self) -> None:
        peer = self.writer.get_extra_info("peername")
        client_ip = peer[0] if isinstance(peer, tuple) and peer else "unknown"
        try:
            header, _ = await asyncio.wait_for(
                read_frame(self.reader, max_payload_bytes=0), timeout=10.0
            )
            if header.get("type") != "auth":
                await self.sender.send({"type": "auth.error", "error": "auth required"})
                return

            token = header.get("token")
            if not self.server.tokens:
                await self.sender.send(
                    {"type": "auth.error", "error": "server token not configured"}
                )
                return
            if not isinstance(token, str) or not self.server.authenticate(token):
                logger.warning("RDR auth failed from %s", client_ip)
                await self.sender.send({"type": "auth.error", "error": "invalid token"})
                return

            logger.info("RDR auth success from %s", client_ip)
            await self.sender.send(
                {
                    "type": "ready",
                    "protocol": 1,
                    "identity": runtime_identity(),
                    "capabilities": [*CAPABILITIES, *([system_process.CAPABILITY] if system_process.psutil is not None else [])],
                    "epoch": self.server.epoch,
                    "limits": self.server.limits,
                }
            )
            while True:
                header, payload = await read_frame(self.reader)
                await self.dispatch(header, payload)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        except asyncio.CancelledError:
            raise
        except ProtocolError as exc:
            try:
                await self.sender.send({"type": "protocol.error", "error": str(exc)})
            except Exception:
                pass
        finally:
            await self.close()

    async def dispatch(self, header: dict[str, Any], payload: bytes) -> None:
        msg_type = header.get("type")
        request_id = str(header.get("request_id") or "")

        if msg_type == "identity":
            await self.sender.send(
                {
                    "type": "identity.result",
                    "request_id": request_id,
                    "identity": runtime_identity(),
                }
            )
            return

        if msg_type == "exec.start":
            await self._start_exec(header)
            return
        if msg_type == "exec.cancel":
            await self._cancel_exec(header)
            return

        if msg_type == "terminal.open":
            await self._open_terminal(header)
            return
        if msg_type == "terminal.attach":
            await self._attach_terminal(header)
            return
        if msg_type == "terminal.detach":
            await self._detach_terminal(header)
            return
        if msg_type == "terminal.write":
            await self._terminal_write(header, payload)
            return
        if msg_type == "terminal.resize":
            await self._terminal_resize(header)
            return
        if msg_type == "terminal.signal":
            await self._terminal_signal(header)
            return
        if msg_type == "terminal.close":
            await self._terminal_close(header)
            return

        if msg_type == "fs.cancel":
            task = self.io_tasks.pop(str(header.get("target_request_id", "")), None)
            if task is not None:
                task.cancel()
            return

        if isinstance(msg_type, str) and msg_type.startswith("fs.") and msg_type[3:] in _FS_OPS:
            op = msg_type[3:]
            if op == "search":
                await self._reply(request_id, msg_type, partial(self._fs_search, header, payload))
            else:
                await self._dispatch_io(request_id, msg_type, partial(self._fs, op, header, payload))
            return

        if msg_type in ("system.process.list", "system.process.terminate"):
            action = msg_type.rsplit(".", 1)[1]
            await self._dispatch_io(request_id, msg_type, partial(self._system_process, action, header, payload))
            return

        operation = self._operations.get(str(msg_type))
        if operation is not None:
            if msg_type in ("process.start", "terminal.create", "terminal.control"):
                # Inline so a following write/read on this connection sees it.
                await self._reply(request_id, msg_type, partial(operation, self, header, payload))
            else:
                self._track(
                    asyncio.create_task(
                        self._reply(request_id, msg_type, partial(operation, self, header, payload))
                    )
                )
            return

        if msg_type == "file.get":
            path = header.get("path")
            if not isinstance(path, str):
                await self.sender.send(
                    {"type": "file.error", "request_id": request_id, "error": "path required"}
                )
                return
            offset = header.get("offset", 0)
            task = asyncio.create_task(
                send_file(
                    self.sender,
                    request_id=request_id or uuid.uuid4().hex,
                    path=path,
                    offset=offset if isinstance(offset, int) and offset > 0 else 0,
                )
            )
            self._track(task)
            return

        if msg_type == "file.put.start":
            await self._file_put_start(header)
            return
        if msg_type == "file.put.data":
            await self._file_put_data(header, payload)
            return
        if msg_type == "file.put.end":
            await self._file_put_end(header)
            return
        if msg_type == "file.put.cancel":
            self._file_put_cancel(header)
            return

        await self.sender.send(
            {"type": "error", "request_id": request_id, "error": f"unsupported message type: {msg_type}"}
        )

    async def _reply(self, request_id: str, msg_type: str, operation: Any) -> None:
        try:
            header, payload = await operation()
        except OperationError as exc:
            header, payload = {"type": "error", "code": exc.code, "error": str(exc)}, b""
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            header, payload = {"type": "error", "code": "internal", "error": str(exc)}, b""
        else:
            header = {"type": f"{msg_type}.result", **header}
        header["request_id"] = request_id
        try:
            await self.sender.send(header, payload)
        except Exception:
            pass

    async def _dispatch_io(self, request_id: str, msg_type: str, operation: Any) -> None:
        if request_id in self.io_tasks or self.server.io_active >= FS_CONCURRENCY:
            await self.sender.send({
                "type": "error", "request_id": request_id, "code": "busy",
                "error": "device I/O concurrency limit reached",
            })
            return
        self.server.io_active += 1
        task = asyncio.create_task(self._reply(request_id, msg_type, operation))
        self.io_tasks[request_id] = task
        task.add_done_callback(partial(self._release_io, request_id))
        self._track(task)

    def _release_io(self, request_id: str, task: asyncio.Task[Any]) -> None:
        if self.io_tasks.get(request_id) is task:
            self.io_tasks.pop(request_id)
        self.server.io_active -= 1

    @staticmethod
    async def _run_io(operation: Any) -> Any:
        stop = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(operation, stop))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            # Hold the slot and any mutation lock until the worker stops.
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                await asyncio.gather(worker, return_exceptions=True)
            except Exception:
                pass
            raise

    async def _fs(self, op: str, header: dict[str, Any], payload: bytes) -> Any:
        args = header.get("args")
        if not isinstance(args, dict) or (payload and op != "write"):
            raise OperationError("invalid", "filesystem request requires args and only write accepts payload")
        if len(payload) > MAX_WRITE_BYTES:
            raise OperationError("limit", "filesystem payload exceeds the inline write limit")
        operation = partial(dispatch_fs, op, args, payload)
        if op in MUTATIONS:
            async with self.server.fs_mutation:
                result = await self._run_io(operation)
        else:
            result = await self._run_io(operation)
        return {}, result

    async def _system_process(self, action: str, header: dict[str, Any], payload: bytes) -> Any:
        self._check_epoch(header, required=action == "terminate")
        if payload or not isinstance(header.get("args"), dict):
            raise OperationError("invalid", "system process operations require args without payload")
        managed_pids = {h.pid for h in self.server.terminals.values()}
        managed_pids.update(
            h.process.pid for h in self.server.processes.values()
            if h.process is not None and h.running
        )
        result = await self._run_io(partial(
            system_process.dispatch_system_process, action, header["args"], managed_pids=managed_pids,
        ))
        return {**result, "epoch": self.server.epoch}, b""

    async def _fs_search(self, header: dict[str, Any], payload: bytes) -> Any:
        self._check_epoch(header)
        args = header.get("args")
        execution_id = header.get("execution_id")
        if not isinstance(execution_id, str) or not _ID_PATTERN.fullmatch(execution_id):
            raise OperationError("invalid", "invalid search execution_id")
        if payload or not isinstance(args, dict) or not all(
            isinstance(args.get(key), str) and args[key] and "\0" not in args[key] for key in ("path", "pattern")
        ):
            raise OperationError("invalid", "search requires path and pattern")
        packed = json.dumps({**args, "op": "search"})
        # Windows CreateProcess accepts a command line of at most 32767 UTF-16 units.
        if len(packed) > 12000:
            raise OperationError("limit", "search arguments exceed 12000 bytes")
        params = {"argv": [sys.executable, "-I", fs_helper.__file__, packed]}
        handle, reused = await self.server.start_process(execution_id, params)
        return {"process": handle.to_dict(), "reused": reused}, b""

    def _check_epoch(self, header: dict[str, Any], *, required: bool = False) -> None:
        epoch = header.get("epoch")
        if required and not epoch:
            raise OperationError("invalid", "epoch required; discover the object before mutating it")
        if epoch is not None and epoch != self.server.epoch:
            raise OperationError(
                "epoch_mismatch",
                f"runtime restarted: epoch {self.server.epoch}, requested {epoch}",
            )
    def _execution(self, header: dict[str, Any]) -> Any:
        self._check_epoch(header)
        return self.server.get_process(str(header.get("execution_id") or ""))

    async def _process_start(self, header: dict[str, Any], payload: bytes) -> Any:
        self._check_epoch(header)
        execution_id = header.get("execution_id") or uuid.uuid4().hex
        if not isinstance(execution_id, str) or not _ID_PATTERN.fullmatch(execution_id):
            raise OperationError("invalid", "execution_id must match [A-Za-z0-9._:-]{1,128}")
        command = header.get("command")
        if not isinstance(command, str) or not command:
            raise OperationError("invalid", "command required")
        cwd = header.get("cwd")
        env = header.get("env")
        timeout = header.get("timeout")
        if cwd is not None and not isinstance(cwd, str):
            raise OperationError("invalid", "cwd must be a string")
        if env is not None and not isinstance(env, dict):
            raise OperationError("invalid", "env must be an object")
        if timeout is not None and (
            isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0
        ):
            raise OperationError("invalid", "timeout must be a positive number")
        params = {
            "command": command,
            "cwd": cwd,
            "env": env or None,
            "timeout": timeout,
            "stdin": bool(header.get("stdin", False)),
        }
        handle, reused = await self.server.start_process(execution_id, params)
        return {"process": handle.to_dict(), "reused": reused}, b""

    async def _process_get(self, header: dict[str, Any], payload: bytes) -> Any:
        return {"process": self._execution(header).to_dict()}, b""

    async def _process_list(self, header: dict[str, Any], payload: bytes) -> Any:
        return {
            "epoch": self.server.epoch,
            "processes": [handle.to_dict() for handle in self.server.list_processes()],
        }, b""

    async def _process_read(self, header: dict[str, Any], payload: bytes) -> Any:
        handle = self._execution(header)
        cursor, max_bytes, wait = _read_args(header)
        return await handle.read(header.get("stream", "stdout"), cursor, max_bytes, wait)

    async def _process_write(self, header: dict[str, Any], payload: bytes) -> Any:
        written = await self._execution(header).write(payload, eof=bool(header.get("eof")))
        return {"bytes": written}, b""

    async def _process_cancel(self, header: dict[str, Any], payload: bytes) -> Any:
        handle = self._execution(header)
        await handle.cancel("client")
        return {"process": handle.to_dict()}, b""

    def _terminal_record(self, handle: TerminalHandle) -> dict[str, Any]:
        return {**handle.to_dict(), "epoch": self.server.epoch}

    def _find_terminal(self, header: dict[str, Any]) -> TerminalHandle:
        self._check_epoch(header)
        handle = self.server.find_terminal(str(header.get("terminal_id") or ""))
        if header.get("instance") not in (None, handle.instance):
            raise OperationError("stale", "terminal instance changed; discover it again")
        return handle

    async def _terminal_get(self, header: dict[str, Any], payload: bytes) -> Any:
        return {"terminal": self._terminal_record(self._find_terminal(header))}, b""

    async def _terminal_list(self, header: dict[str, Any], payload: bytes) -> Any:
        return {
            "epoch": self.server.epoch,
            "terminals": [self._terminal_record(handle) for handle in self.server.list_terminals()],
        }, b""

    async def _terminal_read(self, header: dict[str, Any], payload: bytes) -> Any:
        handle = self._find_terminal(header)
        cursor, max_bytes, wait = _read_args(header)
        meta, data = await handle.read(cursor, max_bytes, wait)
        return {**meta, "epoch": self.server.epoch}, data

    @staticmethod
    def _terminal_size(header: dict[str, Any]) -> tuple[int, int]:
        rows, cols = header.get("rows", 24), header.get("cols", 80)
        if any(type(n) is not int or not 1 <= n <= 32767 for n in (rows, cols)):
            raise OperationError("invalid", "rows and cols must be integers between 1 and 32767")
        return rows, cols

    async def _create_terminal(self, terminal_id: str, header: dict[str, Any]) -> TerminalHandle:
        if self.closed:
            raise OperationError("connection_closed", "RDR connection closed")
        if self.server.get_terminal(terminal_id) is not None:
            raise OperationError("conflict", "duplicate terminal_id")
        max_terminals = self.server.limits["max_terminals"]
        if len(self.server.terminals) >= max_terminals:
            raise OperationError("limit", f"terminal limit reached ({max_terminals})")

        rows, cols = self._terminal_size(header)
        handle = await TerminalHandle.open(
            terminal_id=terminal_id, command=header.get("command"), cwd=header.get("cwd"),
            env=header.get("env"), rows=rows, cols=cols,
            history_limit=self.server.limits["terminal_history_bytes"],
        )
        self.server.register_terminal(handle)
        return handle

    async def _terminal_create(self, header: dict[str, Any], payload: bytes) -> Any:
        self._check_epoch(header, required=True)
        terminal_id = header.get("terminal_id")
        if not isinstance(terminal_id, str) or not _ID_PATTERN.fullmatch(terminal_id):
            raise OperationError("invalid", "terminal_id must match [A-Za-z0-9._:-]{1,128}")
        self.server.prune()
        if terminal_id in self.server.finished_terminals:
            raise OperationError("conflict", "terminal_id is retained; inspect it or use a new id")
        if payload or any(header.get(key) is not None and not isinstance(header[key], str) for key in ("command", "cwd")):
            raise OperationError("invalid", "command and cwd must be text")
        handle = await self._create_terminal(terminal_id, {**header, "env": None})
        return {"terminal": self._terminal_record(handle)}, b""

    async def _terminal_control(self, header: dict[str, Any], payload: bytes) -> Any:
        self._check_epoch(header, required=True)
        if not isinstance(header.get("instance"), str) or not header["instance"]:
            raise OperationError("invalid", "terminal instance required; discover the terminal first")
        handle = self._find_terminal(header)
        action = header.get("action")
        if payload and action != "write":
            raise OperationError("invalid", "only write accepts a payload")
        if handle.closed and action != "close":
            raise OperationError("invalid_state", "terminal is closed")
        result = {}
        if action == "write":
            if len(payload) > 65536:
                raise OperationError("limit", "terminal write exceeds 64 KiB")
            try:
                await asyncio.wait_for(handle.write(payload), 2.0)
            except asyncio.TimeoutError as exc:
                raise OperationError("timeout", "PTY write timed out; some input may have been delivered") from exc
            result["bytes_written"] = len(payload)
        elif action == "resize":
            handle.resize(*self._terminal_size(header))
        elif action == "signal":
            value = header.get("signal")
            if type(value) not in (int, str):
                raise OperationError("invalid", "signal must be a name or number")
            try:
                handle.send_signal(value)
            except ValueError as exc:
                raise OperationError("invalid", str(exc)) from exc
        elif action == "close":
            await handle.close()
        else:
            raise OperationError("invalid", "unknown terminal action")
        return {**result, "terminal": self._terminal_record(handle)}, b""

    _operations = {
        "process.start": _process_start,
        "process.get": _process_get,
        "process.list": _process_list,
        "process.read": _process_read,
        "process.write": _process_write,
        "process.cancel": _process_cancel,
        "terminal.get": _terminal_get,
        "terminal.list": _terminal_list,
        "terminal.read": _terminal_read,
        "terminal.create": _terminal_create,
        "terminal.control": _terminal_control,
    }

    def _track(self, task: asyncio.Task[Any]) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _start_exec(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or uuid.uuid4().hex)
        command = header.get("command")
        if not isinstance(command, str) or not command:
            await self.sender.send(
                {"type": "exec.error", "request_id": request_id, "error": "command required"}
            )
            return
        if request_id in self.execs:
            await self.sender.send(
                {"type": "exec.error", "request_id": request_id, "error": "duplicate request_id"}
            )
            return

        cwd = header.get("cwd") if isinstance(header.get("cwd"), str) else None
        env = header.get("env") if isinstance(header.get("env"), dict) else None
        timeout_value = header.get("timeout")
        timeout = (
            float(timeout_value)
            if isinstance(timeout_value, (int, float)) and timeout_value > 0
            else None
        )

        async def runner() -> None:
            try:
                await run_exec(
                    handle,
                    self.sender,
                    command=command,
                    cwd=cwd,
                    env=env,
                    timeout=timeout,
                )
            finally:
                self.execs.pop(request_id, None)

        task = asyncio.create_task(runner())
        handle = ExecHandle(request_id=request_id, task=task)
        self.execs[request_id] = handle
        self._track(task)

    async def _cancel_exec(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        target_id = str(header.get("target_request_id") or "")
        handle = self.execs.get(target_id)
        if handle is not None:
            await cancel_exec(handle)
        await self.sender.send(
            {
                "type": "exec.cancelled",
                "request_id": request_id,
                "target_request_id": target_id,
                "found": handle is not None,
            }
        )

    async def _terminal_error(
        self, request_id: str, terminal_id: str, error: str, code: str | None = None,
    ) -> None:
        await self.sender.send(
            {
                "type": "terminal.error",
                "request_id": request_id,
                "terminal_id": terminal_id,
                "error": error,
                "code": code,
            }
        )

    async def _open_terminal(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        terminal_id = str(header.get("terminal_id") or uuid.uuid4().hex)
        handle = None
        try:
            handle = await self._create_terminal(terminal_id, {
                "command": header.get("command") if isinstance(header.get("command"), str) else None,
                "cwd": header.get("cwd") if isinstance(header.get("cwd"), str) else None,
                "env": header.get("env") if isinstance(header.get("env"), dict) else None,
                "rows": max(1, int(header.get("rows") or 24)),
                "cols": max(1, int(header.get("cols") or 80)),
            })
            replayed_bytes, replay_truncated = await handle.attach(self.sender)
        except Exception as exc:
            if handle is not None:
                await self.server.close_terminal(terminal_id)
            await self._terminal_error(request_id, terminal_id, str(exc))
            return

        self.terminals[terminal_id] = handle
        await self.sender.send(
            {
                "type": "terminal.ready",
                "request_id": request_id,
                "terminal_id": terminal_id,
                "pid": handle.pid,
                "replayed_bytes": replayed_bytes,
                "replay_truncated": replay_truncated,
            }
        )

    async def _attach_terminal(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        terminal_id = str(header.get("terminal_id") or "")
        if not terminal_id:
            await self._terminal_error(request_id, terminal_id, "terminal_id required")
            return
        try:
            handle = self._find_terminal(header)
            if handle.closed:
                raise OperationError("not_found", f"unknown terminal: {terminal_id}")
            replayed_bytes, replay_truncated = await handle.attach(self.sender)
        except OperationError as exc:
            await self._terminal_error(request_id, terminal_id, str(exc), exc.code)
            return
        except Exception as exc:
            await self._terminal_error(request_id, terminal_id, str(exc))
            return

        self.terminals[terminal_id] = handle
        await self.sender.send(
            {
                "type": "terminal.attached",
                "request_id": request_id,
                "terminal_id": terminal_id,
                "pid": handle.pid,
                "replayed_bytes": replayed_bytes,
                "replay_truncated": replay_truncated,
            }
        )

    async def _detach_terminal(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        terminal_id = str(header.get("terminal_id") or "")
        handle = self.terminals.pop(terminal_id, None)
        if handle is None:
            await self._terminal_error(request_id, terminal_id, "terminal not attached")
            return
        await handle.detach(self.sender)
        await self.sender.send(
            {
                "type": "terminal.detached",
                "request_id": request_id,
                "terminal_id": terminal_id,
            }
        )

    def _terminal(self, terminal_id: str) -> TerminalHandle:
        try:
            handle = self.terminals[terminal_id]
        except KeyError as exc:
            raise RuntimeError(f"terminal not attached: {terminal_id}") from exc
        if not handle.is_attached_to(self.sender):
            self.terminals.pop(terminal_id, None)
            raise RuntimeError(f"terminal not attached: {terminal_id}")
        return handle

    async def _terminal_write(self, header: dict[str, Any], payload: bytes) -> None:
        terminal_id = str(header.get("terminal_id") or "")
        try:
            await self._terminal(terminal_id).write(payload)
        except Exception as exc:
            await self.sender.send(
                {"type": "terminal.error", "terminal_id": terminal_id, "error": str(exc)}
            )

    async def _terminal_resize(self, header: dict[str, Any]) -> None:
        terminal_id = str(header.get("terminal_id") or "")
        try:
            self._terminal(terminal_id).resize(
                max(1, int(header.get("rows") or 24)),
                max(1, int(header.get("cols") or 80)),
            )
        except Exception as exc:
            await self.sender.send(
                {"type": "terminal.error", "terminal_id": terminal_id, "error": str(exc)}
            )

    async def _terminal_signal(self, header: dict[str, Any]) -> None:
        terminal_id = str(header.get("terminal_id") or "")
        try:
            self._terminal(terminal_id).send_signal(header.get("signal", "INT"))
        except Exception as exc:
            await self.sender.send(
                {"type": "terminal.error", "terminal_id": terminal_id, "error": str(exc)}
            )

    async def _terminal_close(self, header: dict[str, Any]) -> None:
        terminal_id = str(header.get("terminal_id") or "")
        handle = self.terminals.pop(terminal_id, None)
        if handle is None:
            return
        await handle.detach(self.sender)
        if self.server.get_terminal(terminal_id) is handle:
            self.server.terminals.pop(terminal_id, None)
        await handle.close()

    async def _file_put_start(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or uuid.uuid4().hex)
        path = header.get("path")
        if not isinstance(path, str):
            await self.sender.send(
                {"type": "file.error", "request_id": request_id, "error": "path required"}
            )
            return
        if request_id in self.uploads:
            await self.sender.send(
                {"type": "file.error", "request_id": request_id, "error": "duplicate upload"}
            )
            return
        handle = await start_upload(
            self.sender,
            request_id=request_id,
            path=path,
            expected_size=header.get("size"),
        )
        if handle is not None:
            self.uploads[request_id] = handle

    async def _file_put_data(self, header: dict[str, Any], payload: bytes) -> None:
        request_id = str(header.get("request_id") or "")
        handle = self.uploads.get(request_id)
        if handle is None:
            await self.sender.send(
                {"type": "file.error", "request_id": request_id, "error": "unknown upload"}
            )
            return
        try:
            write_upload(handle, payload)
        except Exception as exc:
            self.uploads.pop(request_id, None)
            cleanup_upload(handle)
            await self.sender.send(
                {"type": "file.error", "request_id": request_id, "error": str(exc)}
            )

    async def _file_put_end(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        handle = self.uploads.pop(request_id, None)
        if handle is None:
            await self.sender.send(
                {"type": "file.error", "request_id": request_id, "error": "unknown upload"}
            )
            return
        await finish_upload(
            self.sender, handle, expected_checksum=header.get("checksum")
        )

    def _file_put_cancel(self, header: dict[str, Any]) -> None:
        request_id = str(header.get("request_id") or "")
        handle = self.uploads.pop(request_id, None)
        if handle is not None:
            cleanup_upload(handle)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True

        for handle in list(self.execs.values()):
            if handle.process is not None and handle.process.returncode is None:
                await terminate_process_group(handle.process.pid)
            handle.task.cancel()
        self.execs.clear()

        # Transport disconnect only detaches stateful terminals. Their process
        # lifetime belongs to RDRServer and survives reconnect.
        for handle in list(self.terminals.values()):
            await handle.detach(self.sender)
        self.terminals.clear()

        for handle in list(self.uploads.values()):
            cleanup_upload(handle)
        self.uploads.clear()

        for task in list(self.tasks):
            if task is asyncio.current_task():
                continue
            if not task.done():
                task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

        self.writer.close()
        try:
            await self.writer.wait_closed()
        except Exception:
            pass
        self.server.connections.discard(self)
