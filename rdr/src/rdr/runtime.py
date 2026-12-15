from __future__ import annotations

import asyncio
import hmac
import logging
import time
import uuid
from collections.abc import Iterable
from typing import Any

from .connection import ClientConnection
from .filesystem import FS_CONCURRENCY, MAX_READ_BYTES, MAX_WRITE_BYTES
from .process import ProcessHandle
from .protocol import OperationError
from .terminal import TerminalHandle

logger = logging.getLogger(__name__)


class RDRServer:
    def __init__(
        self,
        host: str,
        port: int,
        tokens: Iterable[str],
        *,
        terminal_max_attachments: int = 2,
        process_history_bytes: int = 1 << 20,
        terminal_history_bytes: int = 4 << 20,
        max_active_processes: int = 16,
        max_terminals: int = 32,
        max_finished_records: int = 16,
        finished_ttl_seconds: float = 3600.0,
    ) -> None:
        if terminal_max_attachments < 1:
            raise ValueError("terminal_max_attachments must be >= 1")
        # Output memory is bounded by these per-record histories times the
        # active and finished record caps; finished records also expire by TTL.
        self.limits = {
            "process_history_bytes": process_history_bytes,
            "terminal_history_bytes": terminal_history_bytes,
            "max_active_processes": max_active_processes,
            "max_terminals": max_terminals,
            "max_finished_records": max_finished_records,
            "finished_ttl_seconds": finished_ttl_seconds,
        }
        for name, value in self.limits.items():
            if value <= 0:
                raise ValueError(f"{name} must be > 0")
        process_record = 2 * process_history_bytes
        self.limits["worst_case_output_bytes"] = (
            max_active_processes * process_record
            + max_terminals * terminal_history_bytes
            + max_finished_records * max(process_record, terminal_history_bytes)
        )
        self.limits.update(fs_concurrency=FS_CONCURRENCY, fs_read_bytes=MAX_READ_BYTES, fs_write_bytes=MAX_WRITE_BYTES)
        self.io_active = 0
        self.fs_mutation = asyncio.Lock()
        # Distinguishes this runtime instance; records never survive a restart.
        self.epoch = uuid.uuid4().hex
        self.processes: dict[str, ProcessHandle] = {}
        self.finished_terminals: dict[str, TerminalHandle] = {}
        self.host = host
        self.port = port
        self.tokens = tuple(tokens)
        self.terminal_max_attachments = terminal_max_attachments
        self.listener: asyncio.AbstractServer | None = None
        self.connections: set[ClientConnection] = set()
        self.terminals: dict[str, TerminalHandle] = {}
        self._terminal_watchers: set[asyncio.Task[None]] = set()
        self.enabled = False
        self._state_lock = asyncio.Lock()

    def authenticate(self, token: str) -> bool:
        return any(hmac.compare_digest(token, candidate) for candidate in self.tokens)

    async def set_tokens(self, tokens: Iterable[str]) -> None:
        next_tokens = tuple(tokens)
        revoked = set(self.tokens) - set(next_tokens)
        self.tokens = next_tokens

        if revoked:
            # Preserve the previous security boundary: token revocation ends
            # work created under the old access state, including detached PTYs.
            if self.connections:
                await asyncio.gather(
                    *(connection.close() for connection in list(self.connections)),
                    return_exceptions=True,
                )
            await self.close_terminals()
            await self.close_processes("revoked")

    def register_terminal(self, handle: TerminalHandle) -> None:
        terminal_id = handle.terminal_id
        if terminal_id in self.terminals:
            raise RuntimeError(f"duplicate terminal_id: {terminal_id}")
        handle.max_attachments = self.terminal_max_attachments
        self.finished_terminals.pop(terminal_id, None)
        self.terminals[terminal_id] = handle

        async def forget_when_done() -> None:
            if handle.wait_task is not None:
                await asyncio.gather(handle.wait_task, return_exceptions=True)
            if self.terminals.get(terminal_id) is handle:
                self.terminals.pop(terminal_id, None)
            if handle.archive and terminal_id not in self.terminals:
                self.finished_terminals[terminal_id] = handle
                self.prune()

        watcher = asyncio.create_task(
            forget_when_done(), name=f"rdr-terminal-{terminal_id}"
        )
        self._terminal_watchers.add(watcher)
        watcher.add_done_callback(self._terminal_watchers.discard)

    def get_terminal(self, terminal_id: str) -> TerminalHandle | None:
        return self.terminals.get(terminal_id)

    async def close_terminal(self, terminal_id: str) -> bool:
        handle = self.terminals.pop(terminal_id, None)
        if handle is None:
            return False
        await handle.close()
        return True

    def find_terminal(self, terminal_id: str) -> TerminalHandle:
        self.prune()
        handle = self.terminals.get(terminal_id) or self.finished_terminals.get(terminal_id)
        if handle is None:
            raise OperationError("not_found", f"unknown terminal: {terminal_id}")
        return handle

    def list_terminals(self) -> list[TerminalHandle]:
        self.prune()
        return [*self.terminals.values(), *self.finished_terminals.values()]

    async def close_terminals(self) -> None:
        handles = list(self.terminals.values())
        self.terminals.clear()
        self.finished_terminals.clear()
        for handle in handles:
            handle.archive = False
        if handles:
            await asyncio.gather(
                *(handle.close() for handle in handles),
                return_exceptions=True,
            )

    async def start_process(
        self, execution_id: str, params: dict[str, Any]
    ) -> tuple[ProcessHandle, bool]:
        """Start once per execution id; an identical retry returns the record."""
        self.prune()
        existing = self.processes.get(execution_id)
        if existing is not None:
            if existing.params != params:
                raise OperationError(
                    "conflict",
                    f"execution_id {execution_id} already used with different parameters",
                )
            return existing, True
        limit = self.limits["max_active_processes"]
        if sum(handle.running for handle in self.processes.values()) >= limit:
            raise OperationError("limit", f"active process limit reached ({limit})")
        handle = ProcessHandle(
            execution_id,
            self.epoch,
            params,
            history_limit=self.limits["process_history_bytes"],
        )
        self.processes[execution_id] = handle
        await handle.start()
        if handle.task is not None:
            handle.task.add_done_callback(lambda _: self.prune())
        else:
            self.prune()
        return handle, False

    def get_process(self, execution_id: str) -> ProcessHandle:
        self.prune()
        handle = self.processes.get(execution_id)
        if handle is None:
            raise OperationError("not_found", f"unknown execution: {execution_id}")
        return handle

    def list_processes(self) -> list[ProcessHandle]:
        self.prune()
        return list(self.processes.values())

    async def close_processes(self, reason: str) -> None:
        handles = list(self.processes.values())
        if handles:
            await asyncio.gather(
                *(handle.cancel(reason) for handle in handles),
                return_exceptions=True,
            )
        self.processes.clear()

    def prune(self) -> None:
        """Evict finished records past the TTL, then the oldest past the cap."""
        finished: list[tuple[float, dict[str, Any], str]] = [
            (handle.ended_at, self.processes, key)
            for key, handle in self.processes.items()
            if handle.ended_at is not None
        ]
        finished += [
            (handle.ended_at or 0.0, self.finished_terminals, key)
            for key, handle in self.finished_terminals.items()
        ]
        finished.sort(key=lambda item: item[0])
        cutoff = time.time() - self.limits["finished_ttl_seconds"]
        excess = len(finished) - self.limits["max_finished_records"]
        for index, (ended_at, records, key) in enumerate(finished):
            if index < excess or ended_at < cutoff:
                records.pop(key, None)

    async def set_enabled(self, enabled: bool) -> None:
        async with self._state_lock:
            if enabled == self.enabled:
                return

            if enabled:
                self.listener = await asyncio.start_server(self._accept, self.host, self.port)
                self.enabled = True
                sockets = self.listener.sockets or []
                bound = ", ".join(str(sock.getsockname()) for sock in sockets)
                logger.info("RDR enabled on %s", bound)
                return

            self.enabled = False
            listener = self.listener
            self.listener = None
            if listener is not None:
                listener.close()

            # Server shutdown is stronger than transport disconnect: all
            # runtime-owned stateful sessions are terminated.
            await asyncio.gather(
                *(connection.close() for connection in list(self.connections)),
                return_exceptions=True,
            )
            await self.close_terminals()
            await self.close_processes("shutdown")
            if listener is not None:
                await listener.wait_closed()
            logger.info("RDR disabled")

    async def _accept(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        if not self.enabled:
            writer.close()
            await writer.wait_closed()
            return
        connection = ClientConnection(self, reader, writer)
        self.connections.add(connection)
        await connection.run()

    async def close(self) -> None:
        await self.set_enabled(False)
