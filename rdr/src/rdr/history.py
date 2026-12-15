from __future__ import annotations

import asyncio
from collections import deque

from .protocol import OperationError

# Small writes (interactive PTYs) are merged up to this size so the chunk
# count, and the cost of locating a cursor, stays near limit / _SEAL.
_SEAL = 64 * 1024


class OutputHistory:
    """Bounded byte history addressed by a monotonic cursor.

    Readers never consume bytes; each keeps its own cursor. When the byte
    budget is exceeded the oldest bytes are evicted and `earliest` advances,
    so a reader behind it observes an explicit gap instead of blocking the
    producer. `close()` marks the final byte; nothing is appended after it.
    """

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("history limit must be >= 1")
        self.limit = limit
        self.earliest = 0
        self.latest = 0
        self.closed = False
        self._chunks: deque[bytearray] = deque()
        self._waiter: asyncio.Future[None] | None = None

    def append(self, data: bytes) -> None:
        if not data or self.closed:
            return
        if self._chunks and len(self._chunks[-1]) < _SEAL:
            self._chunks[-1] += data
        else:
            self._chunks.append(bytearray(data))
        self.latest += len(data)
        excess = self.latest - self.earliest - self.limit
        while excess > 0:
            head = self._chunks[0]
            if len(head) <= excess:
                self._chunks.popleft()
                self.earliest += len(head)
                excess -= len(head)
            else:
                del head[:excess]
                self.earliest += excess
                excess = 0
        self._wake()

    def close(self) -> None:
        self.closed = True
        self._wake()

    def _wake(self) -> None:
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_result(None)
        self._waiter = None

    def check_cursor(self, cursor: object) -> int:
        if isinstance(cursor, bool) or not isinstance(cursor, int):
            raise OperationError("invalid_cursor", "cursor must be an integer")
        if cursor < 0 or cursor > self.latest:
            raise OperationError(
                "invalid_cursor",
                f"cursor {cursor} outside [0, {self.latest}]",
            )
        return cursor

    def read(self, cursor: int, max_bytes: int) -> tuple[int, bytes]:
        """Return (start, data); start > cursor means bytes were evicted."""
        start = max(cursor, self.earliest)
        skip = start - self.earliest
        out = bytearray()
        for chunk in self._chunks:
            if skip >= len(chunk):
                skip -= len(chunk)
                continue
            piece = chunk[skip : skip + max_bytes - len(out)]
            skip = 0
            out.extend(piece)
            if len(out) >= max_bytes:
                break
        return start, bytes(out)

    async def wait(self, cursor: int) -> None:
        """Wait until bytes exist beyond `cursor` or the history closes."""
        while self.latest <= cursor and not self.closed:
            if self._waiter is None:
                self._waiter = asyncio.get_running_loop().create_future()
            # One shared future wakes all readers; shield keeps a cancelled
            # reader from cancelling it for the others.
            await asyncio.shield(self._waiter)

    def bounds(self) -> dict[str, int]:
        return {"earliest": self.earliest, "latest": self.latest}


async def read_history(
    history: OutputHistory, cursor: object, max_bytes: int, wait: float
) -> tuple[dict[str, object], bytes]:
    position = history.check_cursor(cursor)
    if wait > 0:
        try:
            await asyncio.wait_for(history.wait(position), timeout=wait)
        except asyncio.TimeoutError:
            pass
    start, data = history.read(position, max_bytes)
    end = start + len(data)
    return {
        "start": start,
        "next": end,
        "truncated": start > position,
        "eof": history.closed and end == history.latest,
        **history.bounds(),
    }, data
