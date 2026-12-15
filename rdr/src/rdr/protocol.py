from __future__ import annotations

import asyncio
import json
import socket
import struct
from typing import Any

_HEADER_LEN = struct.Struct("!I")
MAX_HEADER_BYTES = 1 << 20
MAX_PAYLOAD_BYTES = 64 << 20


class ProtocolError(RuntimeError):
    pass


# Advertised in `ready.capabilities`. Protocol stays 1: old clients ignore the
# extra fields, and new clients refuse new operations on servers lacking them.
CAPABILITIES = ("process.v1", "terminal.query.v1", "terminal.control.v1", "fs.v1")


class OperationError(RuntimeError):
    """A request-scoped failure with a machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def read_frame(
    reader: asyncio.StreamReader,
    *,
    max_payload_bytes: int = MAX_PAYLOAD_BYTES,
) -> tuple[dict[str, Any], bytes]:
    raw_len = await reader.readexactly(_HEADER_LEN.size)
    (header_len,) = _HEADER_LEN.unpack(raw_len)
    if header_len <= 0 or header_len > MAX_HEADER_BYTES:
        raise ProtocolError(f"invalid header length: {header_len}")

    raw_header = await reader.readexactly(header_len)
    try:
        header = json.loads(raw_header)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("invalid JSON header") from exc

    if not isinstance(header, dict):
        raise ProtocolError("frame header must be a JSON object")

    payload_size = header.get("payload_size", 0)
    if (
        not isinstance(payload_size, int)
        or payload_size < 0
        or payload_size > max_payload_bytes
    ):
        raise ProtocolError(f"invalid payload size: {payload_size!r}")

    payload = await reader.readexactly(payload_size) if payload_size else b""
    return header, payload


async def write_frame(
    writer: asyncio.StreamWriter,
    header: dict[str, Any],
    payload: bytes = b"",
) -> None:
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"payload exceeds {MAX_PAYLOAD_BYTES} bytes")

    wire_header = dict(header)
    wire_header["payload_size"] = len(payload)
    raw_header = json.dumps(
        wire_header,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(raw_header) > MAX_HEADER_BYTES:
        raise ProtocolError(f"header exceeds {MAX_HEADER_BYTES} bytes")

    writer.write(_HEADER_LEN.pack(len(raw_header)))
    writer.write(raw_header)
    if payload:
        writer.write(payload)
    await writer.drain()


class LockedFrameWriter:
    """Serializes frame writes from concurrently running commands and terminals."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._lock = asyncio.Lock()

    async def send(self, header: dict[str, Any], payload: bytes = b"") -> None:
        async with self._lock:
            await write_frame(self._writer, header, payload)


def enable_keepalive(writer: asyncio.StreamWriter) -> None:
    """Detect half-open relay/data sockets without an application-level timeout."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # Linux uses TCP_KEEPIDLE; Darwin exposes the same knob as TCP_KEEPALIVE.
        idle = getattr(socket, "TCP_KEEPIDLE", None)
        if idle is None:
            idle = getattr(socket, "TCP_KEEPALIVE", None)
        if idle is not None:
            sock.setsockopt(socket.IPPROTO_TCP, idle, 60)
        for name, value in (("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4)):
            option = getattr(socket, name, None)
            if option is not None:
                sock.setsockopt(socket.IPPROTO_TCP, option, value)
    except OSError:
        pass
