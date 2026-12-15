"""MCP tool surface over the RDR runtime.

One tool set serves both the stdio adapter (``rdr-mcp``) and the remote
gateway (``rdr-gateway``). Tools hold no execution state of their own: every
process, terminal and file operation goes to the device's RDR runtime, and
records are rediscovered from it. The only local state is observability
(call counts, latencies, bytes; never tokens or file contents) and the epoch
each execution id was seen under, so stale ids fail instead of acting on a
reused id after a runtime restart.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import posixpath
import re
import shlex
import tempfile
import time
import uuid
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from importlib import resources
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from . import __version__, fs_helper
from .client import RDRClient, RDRClientError
from .filesystem import MAX_READ_BYTES

logger = logging.getLogger("rdr.mcp")

_ICON_MIME = "image/svg+xml"
_ICON_SIZES = ["128x128"]


def icon_bytes() -> bytes:
    """The packaged RDR mark; no external references."""
    return resources.files("rdr").joinpath("icon.svg").read_bytes()


def _icon_specs(public_url: str | None) -> list[Any]:
    """MCP Icon entries when the installed SDK supports them, else an empty list."""
    import inspect

    try:
        from mcp.types import Icon
    except ImportError:
        return []
    try:
        supported = all("icons" in inspect.signature(member).parameters
                        for member in (FastMCP.__init__, FastMCP.tool))
    except (TypeError, ValueError):
        return []
    if not supported:
        return []
    src = None
    if public_url:
        parts = urlsplit(public_url)
        if parts.scheme and parts.netloc:
            src = f"{parts.scheme}://{parts.netloc}/rdr-icon.svg"
    if src is None:
        src = "data:" + _ICON_MIME + ";base64," + base64.b64encode(icon_bytes()).decode()
    return [Icon(src=src, mimeType=_ICON_MIME, sizes=_ICON_SIZES)]


HELPER_SOURCE = Path(fs_helper.__file__).read_text(encoding="utf-8")
_HELPER_TIMEOUT = 60.0
_MAX_ENV_ARG = 100_000  # Linux caps one env string at 128 KiB.
_SEARCH_PREFIX = "search-"
_SEARCH_PAGE_BYTES = 256 * 1024
_MAX_EPOCHS = 10_000
_START_RECOVERY_SECONDS = 2.0
_START_RECOVERY_QUERY_SECONDS = 1.0
_connect_ms: contextvars.ContextVar[int | None] = contextvars.ContextVar(
     "rdr_connect_ms", default=None
)
MAX_IMAGE_BYTES = 8 << 20
_IMAGE_FORMATS = (
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpeg"),
    (b"GIF87a", "image/gif", "gif"),
    (b"GIF89a", "image/gif", "gif"),
)


def image_format(data: bytes) -> tuple[str, str] | None:
    """MIME type and format name from the file's magic bytes, not its suffix."""
    for magic, mime, name in _IMAGE_FORMATS:
        if data.startswith(magic):
            return mime, name
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)
_EXECUTE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
_CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

# Tool hints are deliberately conservative: an arbitrary command or PTY input is
# open-ended and destructive; read tools make no remote change.
TOOL_ANNOTATIONS = {
    "list_devices": _READ_ONLY,
    "doctor": _READ_ONLY,
    "get_config": _READ_ONLY,
    "get_account": _READ_ONLY,
    "get_usage_stats": _READ_ONLY,
    "get_recent_tool_calls": _READ_ONLY,
    "list_agents": _READ_ONLY,
    "inspect_agent": _READ_ONLY,
    "send_agent_message": _EXECUTE,
    "get_agent_card": _READ_ONLY,
    "approve_agent_request": _EXECUTE,
    "answer_agent_question": _EXECUTE,
    "get_agent_history": _READ_ONLY,
    "search_agent_history": _READ_ONLY,
    "get_agent_glance": _READ_ONLY,
    "get_agent_resources": _READ_ONLY,
    "get_agent_status": _READ_ONLY,
    "list_agent_commands": _READ_ONLY,
    "get_agent_helper_version": _READ_ONLY,
    "get_agent_picture": _READ_ONLY,
    "check_agent_resource": _READ_ONLY,
    "prepare_agent_attachments": _EXECUTE,
    "get_agent_queue": _READ_ONLY,
    "pull_agent_queue": _EXECUTE,
    "get_agent_queue_receipt": _READ_ONLY,
    "start_process": _EXECUTE,
    "read_process_output": _READ_ONLY,
    "interact_with_process": _EXECUTE,
    "close_process_stdin": _CHANGE,
    "get_process": _READ_ONLY,
    "list_processes": _READ_ONLY,
    "force_terminate": _DESTRUCTIVE,
    "list_system_processes": _READ_ONLY,
    "terminate_system_process": _DESTRUCTIVE,
    "list_terminals": _READ_ONLY,
    "create_terminal": _EXECUTE,
    "get_terminal": _READ_ONLY,
    "read_terminal_output": _READ_ONLY,
    "write_terminal": _EXECUTE,
    "resize_terminal": _CHANGE,
    "signal_terminal": _DESTRUCTIVE,
    "close_terminal": _DESTRUCTIVE,
    "read_file": _READ_ONLY,
    "read_image": _READ_ONLY,
    "get_file_info": _READ_ONLY,
    "list_directory": _READ_ONLY,
    "create_directory": _CHANGE,
    "move_file": _DESTRUCTIVE,
    "edit_block": _DESTRUCTIVE,
    "read_multiple_files": _READ_ONLY,
    "write_file": _DESTRUCTIVE,
    "start_search": _READ_ONLY,
    "get_more_search_results": _READ_ONLY,
    "stop_search": _CHANGE,
    "list_searches": _READ_ONLY,
    "who_am_i": _READ_ONLY,
    "get_tool_result": _READ_ONLY,
    "list_remote_tool_calls": _READ_ONLY,
    "list_sessions": _READ_ONLY,
    "kill_process": _DESTRUCTIVE,
    "set_config_value": _CHANGE,
    "shutdown": _DESTRUCTIVE,
    "write_pdf": _DESTRUCTIVE,
    "review_device_call": _READ_ONLY,
    "search_remote_support": _READ_ONLY,
    "read_remote_support_article": _READ_ONLY,
    "report_remote_support_outcome": _CHANGE,
}

# RDR's own support catalog. These are not DesktopCommander vendor articles.
SUPPORT_ARTICLES = {
    "rdr/first": {
        "title": "RDR first, RDC fallback",
        "body": (
            "Use RDR for remote shell, process, terminal and file work when the device is listed "
            "and ready. Fall back to RDC only when RDR has no device or tool, or when RDR reports "
            "that it did not execute. After an ambiguous reply, query the execution_id/epoch "
            "before retrying; never replay a side-effecting command on another provider."
        ),
    },
    "rdr/processes": {
        "title": "Processes and recovery",
        "body": (
            "start_process returns an execution_id and epoch. Read output by byte cursor with "
            "read_process_output; the device runtime retains the record. An identical start with "
            "the same id and epoch returns the existing record. Use force_terminate for a managed "
            "process group and list_processes with no deviceId for managed records."
        ),
    },
    "rdr/files": {
        "title": "Files, images and exact bytes",
        "body": (
            "read_file returns UTF-8 text with a revision and byte cursor; read_image returns "
            "PNG/JPEG/GIF/WebP as MCP ImageContent. write_file and edit_block are atomic and "
            "checksum-verified. Use file transfer for exact bytes or large files."
        ),
    },
    "rdr/auth": {
        "title": "Account Gateway and connection diagnosis",
        "body": (
            "The Gateway accepts OAuth access tokens from the configured issuer, checks audience, "
            "rdr:connect scope and the device owner, and never exposes tokens in logs. A 401 means "
            "the bearer was missing or rejected; [denied] means the device is not available to "
            "this account; [offline] means the relay or runtime is not answering."
        ),
    },
}


class DeviceOffline(RuntimeError):
    pass


class HelperExit(RuntimeError):
    pass


class Devices(Protocol):
    """Where tools find device runtimes: direct TCP or a relay gateway."""

    def names(self) -> list[str]: ...

    async def client(self, name: str) -> RDRClient: ...

    async def status(self, name: str) -> dict[str, Any]: ...

    def drop(self, name: str, client: RDRClient) -> None: ...


class Usage:
    """Call observability over the retained window. Records names, sizes and timings only.

    Counts follow the deque: evicting an old entry also removes its count, so
    ``stats`` is identical before and after a restart that reloads the same
    retained entries. ``reconnects`` stays process-lifetime. With ``path`` the
    newest entries survive a restart as bounded JSONL; the file holds at most
    twice the retained count and never contains tool arguments, command output,
    file contents, tokens or credentials.
    """

    def __init__(self, recent: int = 1000, *, scoped: bool = False,
                 path: str | Path | None = None) -> None:
        if recent < 1:
            raise ValueError("recent must be >= 1")
        self.started_at = time.time()
        self.scoped = scoped
        self.calls: Counter[tuple[str | None, str]] = Counter()
        self.failures: Counter[tuple[str | None, str]] = Counter()
        self.reconnects: Counter[str] = Counter()
        self.recent: deque[dict[str, Any]] = deque(maxlen=recent)
        self.path = Path(path).expanduser() if path is not None else None
        self._line_count = 0
        self._load()

    def record(self, entry: dict[str, Any]) -> None:
        logger.info("rdr.mcp.call %s", json.dumps(entry, sort_keys=True))
        device = entry["device"] if self.scoped else None
        if self.scoped and (device is None or entry["error"] == "denied"):
            return
        if self.recent.maxlen and len(self.recent) == self.recent.maxlen:
            self._uncount(self.recent[0])
        self.recent.append(entry)
        self._count(entry)
        self._append(entry)

    def _count(self, entry: dict[str, Any]) -> None:
        device = entry["device"] if self.scoped else None
        self.calls[device, entry["tool"]] += 1
        if not entry["ok"]:
            self.failures[device, f"{entry['tool']}:{entry['error']}"] += 1

    def _uncount(self, entry: dict[str, Any]) -> None:
        device = entry["device"] if self.scoped else None
        key = (device, entry["tool"])
        self.calls[key] -= 1
        if self.calls[key] <= 0:
            del self.calls[key]
        if not entry["ok"]:
            key = (device, f"{entry['tool']}:{entry['error']}")
            self.failures[key] -= 1
            if self.failures[key] <= 0:
                del self.failures[key]

    @staticmethod
    def _valid(entry: Any) -> bool:
        """A history line must carry every field the counters read."""
        return (isinstance(entry, dict)
                and isinstance(entry.get("tool"), str)
                and "device" in entry
                and (entry["device"] is None or isinstance(entry["device"], str))
                and isinstance(entry.get("at"), (int, float))
                and not isinstance(entry.get("at"), bool)
                and "ok" in entry and isinstance(entry["ok"], bool)
                and "error" in entry
                and (entry["error"] is None or isinstance(entry["error"], str)))

    def _load(self) -> None:
        if self.path is None:
            return
        retained: deque[dict[str, Any]] = deque(maxlen=self.recent.maxlen)
        lines = 0
        try:
            with open(self.path, encoding="utf-8") as source:
                for line in source:
                    lines += 1
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue  # a torn append is not a reason to lose the rest
                    if not self._valid(entry):
                        continue
                    if self.scoped and (entry["device"] is None or entry["error"] == "denied"):
                        continue
                    retained.append(entry)
            self._line_count = lines
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning("rdr.mcp.usage_history_load_failed path=%s error=%s",
                           self.path, type(exc).__name__)
            return
        self.recent.extend(retained)
        for entry in self.recent:
            self._count(entry)

    @staticmethod
    def _line(entry: dict[str, Any]) -> bytes:
        return (json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n").encode()

    def _append(self, entry: dict[str, Any]) -> None:
        if self.path is None:
            return
        try:
            data = self._line(entry)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, data)
            finally:
                os.close(fd)
            self._line_count += 1
            limit = self.recent.maxlen
            if limit and self._line_count >= limit * 2:
                self._rewrite()
        except OSError as exc:
            logger.warning("rdr.mcp.usage_history_write_failed path=%s error=%s",
                           self.path, type(exc).__name__)

    def _rewrite(self) -> None:
        if self.path is None:
            return
        temp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            for entry in self.recent:
                os.write(fd, self._line(entry))
        finally:
            os.close(fd)
        os.replace(temp, self.path)
        self._line_count = len(self.recent)

    def stats(self, allowed: Callable[[str], bool]) -> dict[str, Any]:
        def counts(counter: Counter[tuple[str | None, str]]) -> dict[str, int]:
            total: Counter[str] = Counter()
            for (device, name), count in counter.items():
                if device is None or allowed(device):
                    total[name] += count
            return dict(total)

        return {
            "since": float(self.recent[0]["at"]) if self.recent else self.started_at,
            "calls": counts(self.calls),
            "failures": counts(self.failures),
            "reconnects": {device: n for device, n in self.reconnects.items() if allowed(device)},
        }


def classify(exc: BaseException) -> tuple[str, str]:
    """Map a failure onto the categories MCP callers branch on."""
    # PermissionError and (since 3.11) TimeoutError are OSError subclasses.
    if isinstance(exc, PermissionError):
        return "denied", str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout", "operation timed out"
    if isinstance(exc, (DeviceOffline, ConnectionError, OSError)):
        return "offline", str(exc) or type(exc).__name__
    if isinstance(exc, HelperExit):
        return "exit", str(exc)
    if isinstance(exc, RDRClientError):
        code = exc.code or "error"
        return {
            "connection_closed": "offline",
            "epoch_mismatch": "stale",
            "invalid_cursor": "invalid",
            "invalid_state": "invalid",
        }.get(code, code), str(exc)
    return "internal", f"{type(exc).__name__}: {exc}"


async def _recover_start(
    tools: "RDRTools", device: str, execution_id: str, epoch: str
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Fresh-channel read-only recovery after a start reply was lost.

    Returns the runtime record if the original start was dispatched, or a
    structured query-time result.  A not_found result only means no record was
    visible at that moment; it does not prove non-execution.  It never resends
    process.start.
    """
    started = time.monotonic()
    deadline = started + _START_RECOVERY_SECONDS
    attempts = 0
    last = "not_found"
    while time.monotonic() < deadline:
        attempts += 1
        remaining = max(0.05, deadline - time.monotonic())
        try:
            probe = await asyncio.wait_for(tools.devices.client(device), remaining)
        except asyncio.TimeoutError:
            last = "timeout"
            await asyncio.sleep(0.05)
            continue
        except Exception as exc:
            last = classify(exc)[0]
            if last == "denied":
                break
            await asyncio.sleep(0.05)
            continue
        borrow = getattr(tools.devices, "borrow", None)
        release = getattr(tools.devices, "release", None)
        borrowed = False
        if borrow is not None:
            borrow(device, probe)
            borrowed = True
        try:
            record = await asyncio.wait_for(
                probe.get_process(execution_id, epoch=epoch),
                max(0.05, min(_START_RECOVERY_QUERY_SECONDS, deadline - time.monotonic())),
            )
            return record, {
                "result": "found",
                "attempts": attempts,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "epoch": epoch,
            }
        except asyncio.TimeoutError:
            last = "timeout"
        except RDRClientError as exc:
            last = classify(exc)[0]
        except OSError as exc:
            last = classify(exc)[0]
        finally:
            if borrowed and release is not None:
                with contextlib.suppress(Exception):
                    release(device, probe)
        if last == "not_found":
            await asyncio.sleep(0.05)
            continue
        with contextlib.suppress(Exception):
            tools.devices.drop(device, probe)
        if last in ("stale", "denied"):
            break
        await asyncio.sleep(0.05)
    return None, {
        "result": last,
        "attempts": attempts,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "epoch": epoch,
    }


def _partial_tail(data: bytes) -> int:
    """Bytes of a UTF-8 character cut off at the end of ``data`` (0 if none)."""
    for i in range(1, min(4, len(data)) + 1):
        lead = data[-i]
        if lead & 0xC0 != 0x80:  # not a continuation byte
            need = 2 if lead >> 5 == 0b110 else 3 if lead >> 4 == 0b1110 else 4 if lead >> 3 == 0b11110 else 1
            return i if need > i else 0
    return 0


_PROMPT_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _prompt_at_end(text: str) -> bool:
    """A conservative prompt signal for the last non-empty line."""
    lines = [line for line in _PROMPT_ANSI.sub("", text).splitlines() if line.strip()]
    return bool(lines and re.search(r"[\w./~@:-]*[$#%>❯]\s*$", lines[-1]))


def _text(meta: dict[str, Any], data: bytes) -> dict[str, Any]:
    """Decode one page; a character split by the page end is left for the next read."""
    cut = 0 if meta.get("eof") else _partial_tail(data)
    if cut == len(data) and data:
        # The whole page is one unfinished character: return nothing rather than replacements.
        return {**meta, "text": "", "replaced_invalid_utf8": False, "next": meta["start"]}
    if cut:
        data, meta = data[:-cut], {**meta, "next": meta["next"] - cut}
    text = data.decode("utf-8", "replace")
    return {**meta, "text": text, "replaced_invalid_utf8": "�" in text}


class RDRTools:
    def __init__(
        self,
        devices: Devices,
        *,
        authorize: Callable[[str], None] | None = None,
        usage: Usage | None = None,
        account: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.devices = devices
        self.authorize = authorize or (lambda device: None)
        self.usage = usage or Usage()
        self.account = account or (lambda: {"mode": "direct"})
        # Compatibility for old callers that omit epoch after observing a record.
        self.epochs: dict[tuple[str, str], str] = {}

    # -- plumbing -----------------------------------------------------------

    async def call(
        self,
        tool: str,
        device: str | None,
        work: Callable[[RDRClient | None], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        started = time.monotonic()
        entry: dict[str, Any] = {"tool": tool, "device": device, "at": time.time()}
        client: RDRClient | None = None
        borrowed = False
        try:
            if device is not None:
                self.authorize(device)
                if device not in self.devices.names():
                    raise RDRClientError(f"unknown device: {device}", "not_found")
                connect_started = time.monotonic()
                client = await self.devices.client(device)
                _connect_ms.set(int((time.monotonic() - connect_started) * 1000))
                borrow = getattr(self.devices, "borrow", None)
                if borrow is not None:
                    borrow(device, client)
                    borrowed = True
            else:
                _connect_ms.set(None)
            result = await work(client)
            entry.update(ok=True, error=None)
            entry["bytes"] = result.pop("_bytes", 0)
            if "_first_output_ms" in result:
                entry["first_output_ms"] = result.pop("_first_output_ms")
            if isinstance(result.get("timings"), dict):
                entry["timings"] = result["timings"]
            return result
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                entry.update(ok=False, error="cancelled")
                raise
            category, message = classify(exc)
            if category in ("offline", "timeout") and client is not None and device is not None:
                with contextlib.suppress(Exception):
                    self.devices.drop(device, client)
            entry.update(ok=False, error=category)
            raise ToolError(f"[{category}] {message}") from exc
        finally:
            if borrowed and device is not None and client is not None:
                release = getattr(self.devices, "release", None)
                if release is not None:
                    with contextlib.suppress(Exception):
                        release(device, client)
            entry["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            self.usage.record(entry)

    def allowed(self, device: str) -> bool:
        try:
            self.authorize(device)
        except PermissionError:
            return False
        return True

    def remember(self, device: str, record: dict[str, Any]) -> dict[str, Any]:
        if record.get("epoch") and record.get("execution_id"):
            key = (device, record["execution_id"])
            if key not in self.epochs:
                self.epochs[key] = record["epoch"]
            if len(self.epochs) > _MAX_EPOCHS:
                del self.epochs[next(iter(self.epochs))]
        return record

    def epoch_for(
        self, device: str, execution_id: str, epoch: str | None, *, required: bool = False,
    ) -> str | None:
        bound = epoch or self.epochs.get((device, execution_id))
        if required and not bound:
            raise RDRClientError("epoch required; discover the record and pass its epoch", "invalid")
        return bound

    @staticmethod
    def require_legacy_fs(client: RDRClient) -> None:
        platform = (client.identity or {}).get("platform", "").lower()
        if platform.startswith(("win", "nt")):
            raise RDRClientError("legacy file tools require a POSIX server; upgrade to fs.v1", "unsupported")

    async def helper(self, client: RDRClient, op: str, **args: Any) -> dict[str, Any]:
        self.require_legacy_fs(client)
        payload = json.dumps({"op": op, **args})
        if len(payload) > _MAX_ENV_ARG:
            raise RDRClientError(
                "arguments too large for the file helper; use write_file for big content",
                "invalid",
            )
        python = (client.identity or {}).get("executable") or "python3"
        result = await asyncio.wait_for(
            client.exec(
                f'exec {shlex.quote(python)} -c "$RDR_FS_HELPER"',
                env={"RDR_FS_HELPER": HELPER_SOURCE, "RDR_FS_ARGS": payload},
            ),
            _HELPER_TIMEOUT,
        )
        lines = [line for line in result["stdout"].splitlines() if line.strip()]
        try:
            parsed = json.loads(lines[-1]) if lines else {}
        except json.JSONDecodeError:
            parsed = {}
        if result["exit_code"] != 0 or "error" in parsed:
            detail = parsed.get("error") or result["stderr"].decode("utf-8", "replace")[-500:]
            raise HelperExit(f"{op} failed (exit {result['exit_code']}): {detail}")
        return parsed

    async def resolve(self, client: RDRClient, path: str) -> str:
        if path.startswith("/"):
            return posixpath.normpath(path)
        return (await self.helper(client, "resolve", path=path))["path"]

    # -- tool bodies ----------------------------------------------------------

    async def list_devices(self) -> dict[str, Any]:
        async def work(_: Any) -> dict[str, Any]:
            names = [name for name in self.devices.names() if self.allowed(name)]
            # Concurrently: each offline device can take a full connect timeout.
            statuses = await asyncio.gather(*(self.devices.status(name) for name in names))
            return {"devices": [{"device": name, **status} for name, status in zip(names, statuses)]}

        return await self.call("list_devices", None, work)

    async def doctor(self, device: str) -> dict[str, Any]:
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            started = time.monotonic()
            identity = await client.get_identity()
            return {
                "device": device,
                "round_trip_ms": int((time.monotonic() - started) * 1000),
                "identity": identity,
                "epoch": client.epoch,
                "capabilities": sorted(client.capabilities),
                "limits": client.limits,
                "process_api": "process.v1" in client.capabilities,
                "file_helper_python": identity.get("executable") or "python3 (old server: from PATH)",
            }

        return await self.call("doctor", device, work)

    async def get_account(self) -> dict[str, Any]:
        async def work(_: Any) -> dict[str, Any]:
            return dict(self.account())

        return await self.call("get_account", None, work)

    async def file_info(self, client: RDRClient, path: str) -> dict[str, Any]:
        if "fs.v1" in client.capabilities:
            return await client.filesystem("stat", path=path)
        return await self.helper(client, "info", path=path)


async def herdr_call(client: RDRClient, args: list[str], *, mutating: bool = False) -> dict[str, Any]:
    """Use the installed shared CLI on the selected device, not a gateway-local log."""
    command = 'PATH="$HOME/.local/bin:$PATH"; export PATH; exec "${RDR_HERDR_TOOLS:-herdr-tools}" ' + shlex.join(args)
    try:
        result = await asyncio.wait_for(client.exec(command, timeout=90 if mutating else 45,
                                                    capture_limit=4 * 1024 * 1024),
                                        95 if mutating else 50)
    except (RDRClientError, OSError, asyncio.TimeoutError) as exc:
        if mutating:
            raise RDRClientError("agent send outcome unknown; inspect before retrying", "unconfirmed") from exc
        raise
    if result.get("timed_out") or result.get("stdout_truncated"):
        raise RDRClientError("Herdr helper returned incomplete output", "unconfirmed" if mutating else "unavailable")
    try:
        lines = result["stdout"].decode("utf-8").splitlines()
        payload = json.loads(next(line for line in reversed(lines) if line.strip()))
        if payload["protocol"] != 1:
            raise ValueError("protocol")
        if not payload["ok"]:
            error = payload["error"]
            raise RDRClientError(error["message"], error["code"])
        if result.get("exit_code") != 0:
            raise ValueError("exit")
        value = payload["result"]
        if not isinstance(value, dict):
            raise ValueError("result")
        return value
    except (ValueError, KeyError, TypeError, StopIteration, UnicodeError) as exc:
        raise RDRClientError("install/upgrade herdr-tools on the selected device; no complete helper result",
                             "unconfirmed" if mutating else "unavailable") from exc


def local_herdr_address(terminal: str) -> str:
    # A selected RDR device must never route a typed Agent operation through HC
    # to a different device.
    if not re.fullmatch(r"t[0-9a-z]+", terminal):
        raise ToolError("[invalid] use a local HC terminal on the selected device")
    return terminal


def build_server(
    tools: RDRTools,
    *,
    name: str = "rdr",
    security_schemes: list[dict[str, Any]] | None = None,
    list_tools_hook: Callable[[int], None] | None = None,
    public_url: str | None = None,
    **settings: Any,
) -> FastMCP:
    class Server(FastMCP):
        async def list_tools(self) -> list[Any]:
            listed = await super().list_tools()
            if list_tools_hook is not None:
                try:
                    list_tools_hook(len(listed))
                except Exception:
                    pass  # observability must never change the tool list
            return listed

    icons = _icon_specs(public_url)
    if icons:
        settings.setdefault("icons", icons)
    mcp = Server(
        name,
        instructions=(
            "Remote diagnostic runtime. Every tool takes a `device` from list_devices. "
            "Processes are owned by the device runtime: start_process returns an "
            "execution_id; read output by byte cursor with read_process_output, which "
            "is resumable from any later session. Errors carry a category tag: "
            "[offline], [timeout], [exit], [unsupported], [stale], [not_found], "
            "[conflict], [invalid], [limit], [busy], [denied]."
        ),
        **settings,
    )
    meta = {"securitySchemes": security_schemes} if security_schemes else None

    def tool():
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            options: dict[str, Any] = {"annotations": TOOL_ANNOTATIONS.get(fn.__name__), "meta": meta}
            if icons:
                options["icons"] = icons
            return mcp.tool(**options)(fn)

        return register

    def device_id(device: str | None, deviceId: str | None) -> str:
        """RDC calls use deviceId; RDR calls use device. Never guess between two values."""
        if device and deviceId and device != deviceId:
            raise ToolError("[invalid] device and deviceId disagree")
        selected = device or deviceId
        if not selected:
            raise ToolError("[invalid] device or deviceId is required")
        return selected

    async def managed_by_pid(client: RDRClient, device: str, pid: int) -> dict[str, Any]:
        for record in await client.list_processes():
            if record.get("pid") == pid:
                tools.remember(device, record)
                return record
        raise RDRClientError(f"no managed process with pid {pid}", "not_found")

    @tool()
    async def list_devices() -> dict[str, Any]:
        """List devices with identity, presence (reachable) and readiness (runtime answering)."""
        return await tools.list_devices()

    @tool()
    async def doctor(device: str | None = None, deviceId: str | None = None) -> dict[str, Any]:
        """Check one device: round trip, identity, runtime epoch, capabilities and limits."""
        device = device_id(device, deviceId)
        return await tools.doctor(device)

    @tool()
    async def get_config(deviceId: str | None = None) -> dict[str, Any]:
        """Show the adapter's device list and tool limits (no secrets)."""
        result = {
            "provider": "rdr",
            "scope": "adapter",
            "devices": [name for name in tools.devices.names() if tools.allowed(name)],
            "rdr_version": __version__,
            "rdr_package": str(Path(fs_helper.__file__).resolve().parent),
            "helper_timeout_seconds": _HELPER_TIMEOUT,
            "max_inline_argument_bytes": _MAX_ENV_ARG,
            "unsupported_rdc_keys": ["blockedCommands", "defaultShell", "allowedDirectories", "telemetryEnabled"],
        }
        if deviceId is not None:
            result["compat_ignored"] = ["deviceId"]
        return result

    @tool()
    async def get_account() -> dict[str, Any]:
        """Show the authenticated account and connection mode (never the token)."""
        return await tools.get_account()

    @tool()
    async def get_usage_stats(deviceId: str | None = None) -> dict[str, Any]:
        """Call counts and failures over retained history; reconnects since process start."""
        return tools.usage.stats(tools.allowed)

    @tool()
    async def get_recent_tool_calls(
        limit: int = 20, maxResults: int | None = None,
        since: str | None = None, toolName: str | None = None,
        deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Recent retained calls: tool, device, ok/error category, elapsed_ms, bytes, first_output_ms."""
        calls = [c for c in tools.usage.recent if c["device"] is None or tools.allowed(c["device"])]
        if toolName is not None:
            calls = [c for c in calls if c["tool"] == toolName]
        if since is not None:
            from datetime import datetime

            try:
                cutoff = datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp()
            except ValueError:
                raise ToolError("[invalid] since must be an ISO date-time")
            calls = [c for c in calls if c["at"] >= cutoff]
        limit = maxResults if maxResults is not None else limit
        return {"provider": "rdr", "calls": calls[-max(1, min(limit, 100)) :]}

    # -- shared Herdr Agent operations ------------------------------------

    @tool()
    async def list_agents(device: str) -> dict[str, Any]:
        """List live reporting Herdr Agents on this device, including unmanaged Agents."""
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, ["list", "--local"])
        return await tools.call("list_agents", device, work)

    @tool()
    async def inspect_agent(device: str, terminal: str, cursor: dict[str, Any] | None = None,
                            limit: int = 80) -> dict[str, Any]:
        """Read native Agent events, execution facts, pending evidence and session binding.
        Pass the returned cursor for changes. Unknown identity is not an empty history.
        """
        terminal = local_herdr_address(terminal)
        if not 1 <= limit <= 200:
            raise ToolError("[invalid] limit must be 1–200")
        args = ["inspect", terminal, "--limit", str(limit)]
        if cursor is not None:
            encoded = json.dumps(cursor, separators=(",", ":"))
            if len(encoded) > 4096:
                raise ToolError("[invalid] cursor too large")
            args += ["--cursor=" + encoded]
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, args)
        return await tools.call("inspect_agent", device, work)

    @tool()
    async def send_agent_message(device: str, terminal: str, binding: str, message: str,
                                 queue: bool = False, request_id: str | None = None) -> dict[str, Any]:
        """Submit a message to an inspected idle or done Agent. Use the exact native.binding.
        No permission approval or force. Delivery is confirmed only when the runtime log
        shows the message; otherwise it stays unconfirmed, so inspect before retrying.
        """
        terminal = local_herdr_address(terminal)
        if not re.fullmatch(r"[0-9a-f]{64}", binding) or not message.strip() or len(message.encode()) > 24000:
            raise ToolError("[invalid] inspected binding and bounded message required")
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            args = ["send", terminal, "--binding=" + binding, "--message=" + message]
            if queue:
                args.append("--queue")
            if request_id is not None:
                if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
                    raise RDRClientError("invalid send request id", "invalid")
                args.append("--request-id=" + request_id)
            return await herdr_call(client, args, mutating=True)
        return await tools.call("send_agent_message", device, work)

    @tool()
    async def get_agent_card(device: str, terminal: str) -> dict[str, Any]:
        """Read the exact live native request, if supported. Never answers it."""
        terminal = local_herdr_address(terminal)
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, ["card", terminal])
        return await tools.call("get_agent_card", device, work)

    def check_agent_request(binding: str, request_id: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", binding) or not re.fullmatch(r"[0-9a-f]{64}", request_id):
            raise ToolError("[invalid] exact binding and request id from get_agent_card required")

    @tool()
    async def approve_agent_request(device: str, terminal: str, binding: str, request_id: str,
                                    decision: Literal["allow_once", "deny"]) -> dict[str, Any]:
        """Apply an explicitly authorized response to one inspected native permission request.
        Never grant persistent permission. On unconfirmed or already_claimed, inspect before any retry.
        """
        terminal = local_herdr_address(terminal)
        check_agent_request(binding, request_id)
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, ["approve", terminal, "--binding=" + binding,
                                           "--request=" + request_id, "--decision=" + decision],
                                    mutating=True)
        return await tools.call("approve_agent_request", device, work)

    @tool()
    async def answer_agent_question(device: str, terminal: str, binding: str, request_id: str,
                                    answers: list[dict[str, Any]]) -> dict[str, Any]:
        """Submit explicitly chosen answers for the exact inspected native question.
        Unsupported picker layouts refuse input; never replace a native picker with an ordinary message.
        """
        terminal = local_herdr_address(terminal)
        check_agent_request(binding, request_id)
        encoded = json.dumps(answers, ensure_ascii=False, separators=(",", ":"))
        if not answers or len(encoded.encode()) > 24000:
            raise ToolError("[invalid] bounded structured answers required")
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, ["answer", terminal, "--binding=" + binding,
                                           "--request=" + request_id, "--answers=" + encoded],
                                    mutating=True)
        return await tools.call("answer_agent_question", device, work)

    def history_args(command: str, terminal: str, direction: str, limit: int,
                     cursor: dict[str, Any] | None) -> list[str]:
        terminal = local_herdr_address(terminal)
        if direction not in ("older", "newer") or not 1 <= limit <= 200:
            raise ToolError("[invalid] bounded history direction/limit required")
        args = [command, terminal, "--direction=" + direction, "--limit=" + str(limit)]
        if cursor is not None:
            encoded = json.dumps(cursor, separators=(",", ":"))
            if len(encoded.encode()) > 4096:
                raise ToolError("[invalid] cursor too large")
            args.append("--cursor=" + encoded)
        return args

    async def agent_read(name: str, device: str, args: list[str]) -> dict[str, Any]:
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, args)
        return await tools.call(name, device, work)

    @tool()
    async def get_agent_history(device: str, terminal: str, direction: Literal["older", "newer"] = "older",
                                limit: int = 80, cursor: dict[str, Any] | None = None) -> dict[str, Any]:
        """Read a bounded page of the current native conversation. Use older_cursor or newer_cursor to continue."""
        return await agent_read("get_agent_history", device, history_args("history", terminal, direction, limit, cursor))

    @tool()
    async def search_agent_history(device: str, terminal: str, query: str,
                                   direction: Literal["older", "newer"] = "older", limit: int = 200,
                                   cursor: dict[str, Any] | None = None) -> dict[str, Any]:
        """Search normalized user/assistant text in one bounded page, preserving event identities. Continue while more."""
        if not query.strip() or len(query) > 512:
            raise ToolError("[invalid] bounded nonempty search query required")
        args = history_args("search", terminal, direction, limit, cursor)
        return await agent_read("search_agent_history", device, args + ["--query=" + query])

    @tool()
    async def get_agent_resources(device: str, terminal: str, direction: Literal["older", "newer"] = "older",
                                  limit: int = 80, cursor: dict[str, Any] | None = None) -> dict[str, Any]:
        """Read typed resource references from native events. References do not establish artifact correctness."""
        return await agent_read("get_agent_resources", device, history_args("resources", terminal, direction, limit, cursor))

    @tool()
    async def get_agent_glance(device: str, terminal: str) -> dict[str, Any]:
        """Read deterministic facts of the latest observed turn, not a task acceptance verdict."""
        return await agent_read("get_agent_glance", device, ["glance", local_herdr_address(terminal)])

    @tool()
    async def get_agent_status(device: str, terminal: str) -> dict[str, Any]:
        """Read HC state and available native model, effort, usage and context metadata."""
        return await agent_read("get_agent_status", device, ["status", local_herdr_address(terminal)])

    @tool()
    async def list_agent_commands(device: str, terminal: str) -> dict[str, Any]:
        """Discover runtime command, Skill and model candidates, including source and picker flags."""
        return await agent_read("list_agent_commands", device, ["commands", local_herdr_address(terminal)])

    @tool()
    async def get_agent_helper_version(device: str) -> dict[str, Any]:
        """Read installed shared helper protocol, version and commands on the selected device."""
        return await agent_read("get_agent_helper_version", device, ["version"])

    @tool()
    async def get_agent_picture(device: str, terminal: str, session: str, event_id: str, sha256: str) -> CallToolResult:
        """Return an embedded native conversation image by its exact history event and digest."""
        terminal = local_herdr_address(terminal)
        if not re.fullmatch(r"[0-9a-f]{64}", sha256) or not session or len(session) > 256 or not event_id or len(event_id) > 512:
            raise ToolError("[invalid] bounded native image reference required")
        encoded = json.dumps({"session": session, "event_id": event_id, "sha256": sha256}, separators=(",", ":"))
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            v = await herdr_call(client, ["picture", terminal, "--ref=" + encoded])
            try:
                data = base64.b64decode(v["data"], validate=True)
                detected = image_format(data)
                if (not detected or detected[0] != v["mime"] or len(data) != v["bytes"] or len(data) > 2 * 1024 * 1024
                    or hashlib.sha256(data).hexdigest() != sha256 or v["sha256"] != sha256
                    or v["session"] != session or v["event_id"] != event_id):
                    raise ValueError("image mismatch")
            except (ValueError, KeyError, TypeError) as exc:
                raise RDRClientError("native picture reference/digest mismatch", "changed") from exc
            return {"data": data, "mime": detected[0], "bytes": len(data), "_bytes": len(data)}
        result = await tools.call("get_agent_picture", device, work)
        return CallToolResult(content=[
            ImageContent(type="image", data=base64.b64encode(result["data"]).decode("ascii"), mimeType=result["mime"]),
            TextContent(type="text", text=json.dumps({"device": device, "terminal": terminal, "session": session,
                "event_id": event_id, "sha256": sha256, "bytes": result["bytes"]})),
        ])

    @tool()
    async def check_agent_resource(device: str, terminal: str, session: str, resource_id: str,
                                   source_event: str, page: dict[str, Any] | None = None) -> dict[str, Any]:
        """Check metadata for a file referenced in a specific native resource page; never opens or executes it."""
        terminal = local_herdr_address(terminal)
        if not re.fullmatch(r"[0-9a-f]{64}", resource_id) or not session or len(session) > 256 or not source_event or len(source_event) > 512:
            raise ToolError("[invalid] exact native resource reference required")
        ref = {"session": session, "resource_id": resource_id, "source_event": source_event}
        if page is not None:
            ref["page"] = page
        encoded = json.dumps(ref, separators=(",", ":"))
        if len(encoded.encode()) > 4096:
            raise ToolError("[invalid] resource reference too large")
        return await agent_read("check_agent_resource", device, ["open-check", terminal, "--ref=" + encoded])

    @tool()
    async def prepare_agent_attachments(device: str, terminal: str, binding: str,
                                        message: str, files: list[str]) -> dict[str, Any]:
        """Stage explicitly named files on the selected Agent host via HC.
        This does not type a message. Use the returned prepared_message with
        send_agent_message and the same binding; reuse it when reconciling a lost receipt.
        Paths are on the selected device; use the existing RDR file transfer first
        when the file is on a different host.
        """
        terminal = local_herdr_address(terminal)
        if not re.fullmatch(r"[0-9a-f]{64}", binding) or not files or len(files) > 8 or len(message.encode()) > 24000:
            raise ToolError("[invalid] inspected binding and bounded explicit attachments required")
        if any(not isinstance(path, str) or not path.startswith("/") or len(path.encode()) > 4096 or "\0" in path for path in files):
            raise ToolError("[invalid] attachment paths must be absolute on the selected device")
        args = ["attach", terminal, "--binding=" + binding, "--message=" + message] + ["--file=" + path for path in files]
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, args, mutating=True)
        return await tools.call("prepare_agent_attachments", device, work)

    @tool()
    async def get_agent_queue(device: str, terminal: str) -> dict[str, Any]:
        """Read a working Agent's native queue; screen-only data is marked partial."""
        return await agent_read("get_agent_queue", device, ["queue", local_herdr_address(terminal)])

    @tool()
    async def pull_agent_queue(device: str, terminal: str, binding: str, request_id: str) -> dict[str, Any]:
        """Withdraw the exact inspected Claude queue into a recoverable receipt.
        No submitting key is used; partial or unknown outcomes are never retried.
        """
        terminal = local_herdr_address(terminal)
        check_agent_request(binding, request_id)
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await herdr_call(client, ["pull-queue", terminal, "--binding=" + binding,
                                           "--request=" + request_id], mutating=True)
        return await tools.call("pull_agent_queue", device, work)

    @tool()
    async def get_agent_queue_receipt(device: str, terminal: str, binding: str, request_id: str) -> dict[str, Any]:
        """Recover the saved withdrawal text and receipt after a lost response without sending keys."""
        terminal = local_herdr_address(terminal)
        check_agent_request(binding, request_id)
        return await agent_read("get_agent_queue_receipt", device, ["queue-receipt", terminal,
            "--binding=" + binding, "--request=" + request_id])

    # -- processes -----------------------------------------------------------

    @tool()
    async def start_process(
        command: str,
        device: str | None = None,
        deviceId: str | None = None,
        cwd: str | None = None,
        timeout_seconds: float | None = None,
        timeout_ms: int | None = None,
        shell: str | None = None,
        verbose_timing: bool = False,
        execution_id: str | None = None,
        stdin: bool = False,
        wait_seconds: float = 2.0,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Start a shell command owned by the device runtime and return early output.

        RDC compatibility: `deviceId` maps to device; `timeout_ms` maps to
        timeout_seconds; `shell` runs the command through that shell.
        The process keeps running after this call and after this session ends.
        If the reply is lost, discover the record before retrying. An identical
        start returns the same retained record when the epoch and id match.
        If the data channel closes before the start reply, a bounded
        fresh-channel get_process recovery returns the committed record
        (`recovered: true`) or a query-time not_found/offline/stale result;
        not_found only means no record was visible then and does not prove
        non-execution. It never resends the start. A recovered result has no
        early stdout/stderr; read them with read_process_output.
        """
        device = device_id(device, deviceId)
        if timeout_ms is not None:
            timeout_seconds = timeout_ms / 1000
        if shell:
            command = f"{shlex.quote(shell)} -c {shlex.quote(command)}"
        execution_id = execution_id or uuid.uuid4().hex

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            started = time.monotonic()
            bound = tools.epoch_for(device, execution_id, epoch) or client.epoch
            try:
                record = await client.start_process(
                    command, execution_id=execution_id, cwd=cwd, timeout=timeout_seconds,
                    stdin=stdin, epoch=bound,
                )
            except (RDRClientError, OSError) as exc:
                code = exc.code if isinstance(exc, RDRClientError) else "connection_closed"
                if code in ("connection_closed", "timeout"):
                    with contextlib.suppress(Exception):
                        tools.devices.drop(device, client)
                    recovered, recovery = await _recover_start(
                        tools, device, execution_id, bound
                    )
                    logger.warning(
                        "rdr.start.recovery device=%s execution_id=%s outcome=%s attempts=%s elapsed_ms=%s",
                        device, execution_id, recovery["result"],
                        recovery["attempts"], recovery["elapsed_ms"],
                    )
                    if recovered is not None:
                        tools.remember(device, recovered)
                        return {
                            "process": recovered,
                            "start_confirmed": True,
                            "recovered": True,
                            "recovery": recovery,
                            "note": "The data channel closed before the start reply; a fresh-channel "
                                    "get_process found the runtime record. Read output with "
                                    "read_process_output.",
                        }
                    if recovery["result"] == "not_found":
                        detail = (
                            "The runtime has no record for this id/epoch at fresh-channel "
                            "query time; this does not prove the start was not executed "
                            "(registration delay, record retention, or a late dispatch can "
                            "still produce a record)."
                        )
                    elif recovery["result"] == "stale":
                        detail = (
                            "The epoch changed during recovery; the old runtime may have "
                            "executed it."
                        )
                    else:
                        detail = (
                            "The recovery query also failed on the data channel; no runtime "
                            "record was observed."
                        )
                    raise RDRClientError(
                        f"{exc}; the start was not confirmed. {detail} Recovery: "
                        f"{recovery['result']} after {recovery['elapsed_ms']}ms "
                        f"({recovery['attempts']} attempts). Do not blind retry; a later query "
                        f"can still find a record if the request was dispatched late. Retrying "
                        "with the same id and epoch is idempotent only while the matching record "
                        "is retained. After eviction the same id can execute again. Fall back to "
                        "another provider only with proof that the call was not submitted or "
                        "not executed; never replay blindly.",
                        "stale" if recovery["result"] == "stale" else code,
                    ) from exc
                raise
            tools.remember(device, record)
            connect_ms = _connect_ms.get()
            ack_ms = int((time.monotonic() - started) * 1000)
            result: dict[str, Any] = {"process": record, "start_confirmed": True}
            if verbose_timing:
                result["compat_ignored"] = ["verbose_timing"]
            output_errors: list[dict[str, Any]] = []
            stdout_data = b""
            stderr_data = b""
            stdout_ms: int | None = None
            stderr_ms: int | None = None

            async def timed(stream: str, request: Awaitable[Any]) -> Any:
                nonlocal stdout_ms, stderr_ms
                read_started = time.monotonic()
                try:
                    return await request
                finally:
                    elapsed = int((time.monotonic() - read_started) * 1000)
                    if stream == "stdout":
                        stdout_ms = elapsed
                    else:
                        stderr_ms = elapsed

            stdout_result, stderr_result = await asyncio.gather(
                timed("stdout", client.read_process(
                    execution_id, cursor=0, wait=max(0.0, min(wait_seconds, 30.0)),
                    epoch=record["epoch"],
                )),
                timed("stderr", client.read_process(
                    execution_id, stream="stderr", epoch=record["epoch"],
                )),
                return_exceptions=True,
            )
            for outcome in (stdout_result, stderr_result):
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
                if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
                    raise outcome
            for stream, outcome in (("stdout", stdout_result), ("stderr", stderr_result)):
                if isinstance(outcome, BaseException):
                    category, message = classify(outcome)
                    result[stream] = {"text": "", "error": category, "message": message}
                    output_errors.append({"stream": stream, "category": category, "message": message})
                else:
                    meta, data = outcome
                    result[stream] = _text(meta, data)
                    if stream == "stdout":
                        stdout_data = data
                    else:
                        stderr_data = data
            if output_errors:
                result["output_errors"] = output_errors
                if any(error["category"] in ("offline", "timeout") for error in output_errors):
                    # The start is confirmed, but this data channel is unusable; redial next time.
                    # A failed close must not change the already-confirmed start result.
                    with contextlib.suppress(Exception):
                        tools.devices.drop(device, client)
            first_ack_ms = None
            for stream, data in (("stdout", stdout_data), ("stderr", stderr_data)):
                if data:
                    duration = stdout_ms if stream == "stdout" else stderr_ms
                    if duration is not None:
                        first_ack_ms = duration if first_ack_ms is None else min(first_ack_ms, duration)
            first_total_ms = None if first_ack_ms is None else (connect_ms or 0) + ack_ms + first_ack_ms
            tool_ms = int((time.monotonic() - started) * 1000)
            result["timings"] = {
                "connect_ms": connect_ms,
                "start_ack_ms": ack_ms,
                "stdout_ms": stdout_ms,
                "stderr_ms": stderr_ms,
                "first_output_ms": first_ack_ms,
                "first_output_total_ms": first_total_ms,
                "tool_ms": tool_ms,
                "tool_total_ms": (connect_ms or 0) + tool_ms,
            }
            if first_total_ms is not None:
                result["_first_output_ms"] = first_total_ms
            result["_bytes"] = len(stdout_data) + len(stderr_data)
            return result

        return await tools.call("start_process", device, work)

    @tool()
    async def read_process_output(
        device: str | None = None,
        deviceId: str | None = None,
        execution_id: str | None = None,
        pid: int | None = None,
        stream: Literal["stdout", "stderr"] = "stdout",
        cursor: int = 0,
        offset: int | None = None,
        max_bytes: int = 65536,
        length: int | None = None,
        wait_seconds: float = 0.0,
        timeout_ms: int | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Read output by byte cursor or by line range. Continue from `next`.

        RDC compatibility: pass `deviceId` and `pid`; `timeout_ms` maps to
        wait_seconds. With `offset`/`length`, lines are selected from the
        currently retained stream; `offset<0` counts from the tail and
        `length` caps the line count. The returned `next` is a byte cursor, so
        the caller can switch to cursor/max_bytes on the next call. `cursor`
        and `offset` are mutually exclusive. `truncated` means bytes before
        `start` were evicted. `eof` with a final `state` means the process
        ended and all output was read.
        """
        line_mode = offset is not None or length is not None
        if line_mode:
            if cursor:
                raise ToolError("[invalid] cursor and offset/length are mutually exclusive")
            if offset is None:
                offset = 0
            if length is not None and length < 0:
                raise ToolError("[invalid] length must be >= 0")
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            nonlocal execution_id
            assert client is not None
            if execution_id is None:
                if pid is None:
                    raise RDRClientError("execution_id or pid is required", "invalid")
                record = await managed_by_pid(client, device, pid)
                execution_id = record["execution_id"]
            effective_wait = wait_seconds if timeout_ms is None else timeout_ms / 1000
            if line_mode:
                meta, data = await client.read_process(
                    execution_id,
                    stream=stream,
                    cursor=0,
                    max_bytes=MAX_READ_BYTES,
                    wait=max(0.0, min(effective_wait, 30.0)),
                    epoch=tools.epoch_for(device, execution_id, epoch),
                )
                # Split raw bytes so invalid UTF-8 never shifts the byte offsets.
                # Keep an incomplete trailing character for the next read unless
                # the process has ended.
                cut = 0 if meta["eof"] else _partial_tail(data)
                window = data[: len(data) - cut]
                lines = window.splitlines(keepends=True)
                total = len(lines)
                start_line = max(0, total + offset) if offset < 0 else min(offset, total)
                end_line = total if length is None else min(total, start_line + length)
                selected = lines[start_line:end_line]
                start_byte = meta["start"] + sum(len(line) for line in lines[:start_line])
                next_byte = start_byte + sum(len(line) for line in selected)
                return {
                    "text": b"".join(selected).decode("utf-8", "replace"),
                    "start": start_byte, "next": next_byte,
                    "earliest": meta["earliest"], "latest": meta["latest"],
                    "truncated": meta["truncated"],
                    "eof": bool(meta["eof"] and next_byte >= meta["latest"]),
                    "epoch": meta.get("epoch"), "state": meta.get("state"),
                    "exit_code": meta.get("exit_code"), "signal": meta.get("signal"),
                    "execution_id": execution_id,
                    "offset": offset, "length": length,
                    "start_line": start_line, "total_lines": total,
                    "lines_complete": (not meta["truncated"]) and next_byte >= meta["latest"],
                    "mode": "lines",
                    "_bytes": next_byte - start_byte,
                }
            meta, data = await client.read_process(
                execution_id,
                stream=stream,
                cursor=cursor,
                max_bytes=max_bytes,
                wait=max(0.0, min(effective_wait, 30.0)),
                epoch=tools.epoch_for(device, execution_id, epoch),
            )
            return {**_text(meta, data), "_bytes": len(data)}

        return await tools.call("read_process_output", device, work)

    @tool()
    async def interact_with_process(
        input: str,
        device: str | None = None,
        deviceId: str | None = None,
        execution_id: str | None = None,
        pid: int | None = None,
        cursor: int = 0,
        wait_seconds: float = 2.0,
        timeout_ms: int | None = None,
        wait_for_prompt: bool = False,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Send input to a process started with stdin=true, then read stdout from `cursor`.

        RDC compatibility: pass `deviceId` and `pid`; `timeout_ms` maps to
        wait_seconds. With `wait_for_prompt`, keep reading until the output
        ends in a prompt or the wait expires; `prompt_found` reports which
        happened. Read again from `next`.
        """
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            nonlocal execution_id
            assert client is not None
            if execution_id is None:
                if pid is None:
                    raise RDRClientError("execution_id or pid is required", "invalid")
                record = await managed_by_pid(client, device, pid)
                execution_id = record["execution_id"]
            bound = tools.epoch_for(device, execution_id, epoch, required=True)
            effective_wait = wait_seconds if timeout_ms is None else timeout_ms / 1000
            await client.write_process(execution_id, input.encode("utf-8"), epoch=bound)
            if not wait_for_prompt:
                meta, data = await client.read_process(
                    execution_id, cursor=cursor, wait=max(0.0, min(effective_wait, 30.0)), epoch=bound
                )
                return {**_text(meta, data), "_bytes": len(data)}
            deadline = time.monotonic() + max(0.0, min(effective_wait, 30.0))
            text, position, total_bytes, prompt_found, truncated = [], cursor, 0, False, False
            state = epoch_value = exit_code = signal = None
            for _ in range(100):
                if total_bytes >= MAX_READ_BYTES:
                    break
                remaining = max(0.0, deadline - time.monotonic())
                meta, data = await client.read_process(
                    execution_id, cursor=position,
                    max_bytes=min(65536, MAX_READ_BYTES - total_bytes),
                    wait=remaining, epoch=bound,
                )
                page = _text(meta, data)
                text.append(page["text"])
                position = page["next"]
                total_bytes += len(data)
                truncated = truncated or meta["truncated"]
                state, epoch_value = meta.get("state"), meta.get("epoch")
                exit_code, signal = meta.get("exit_code"), meta.get("signal")
                if _prompt_at_end("".join(text)):
                    prompt_found = True
                    break
                if meta["eof"] or remaining <= 0:
                    break
            return {
                "text": "".join(text), "start": cursor, "next": position,
                "earliest": meta["earliest"], "latest": meta["latest"],
                "truncated": truncated, "eof": meta["eof"],
                "epoch": epoch_value, "state": state, "exit_code": exit_code,
                "signal": signal, "execution_id": execution_id,
                "prompt_found": prompt_found, "_bytes": total_bytes,
            }

        return await tools.call("interact_with_process", device, work)

    @tool()
    async def close_process_stdin(
        execution_id: str,
        device: str | None = None,
        deviceId: str | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Send EOF to a process's stdin."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            await client.write_process(
                execution_id, b"", eof=True, epoch=tools.epoch_for(device, execution_id, epoch, required=True)
            )
            return {"execution_id": execution_id, "stdin": "closed"}

        return await tools.call("close_process_stdin", device, work)

    @tool()
    async def get_process(
        execution_id: str,
        device: str | None = None,
        deviceId: str | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Get one process record: state, exit_code, signal, stream bounds."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            record = await client.get_process(execution_id, epoch=epoch)
            return {"process": tools.remember(device, record)}

        return await tools.call("get_process", device, work)

    @tool()
    async def list_processes(
        device: str | None = None, deviceId: str | None = None,
        scope: Literal["managed", "system"] | None = None,
        after_pid: int = 0, limit: int = 100,
    ) -> dict[str, Any]:
        """List managed executions, or OS processes with scope=system / RDC-style deviceId."""
        rdc_system = scope == "system" or (scope is None and deviceId is not None and device is None)
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            if rdc_system:
                page = await client.list_system_processes(after_pid=after_pid, limit=limit)
                return {"epoch": client.epoch, "scope": "system", "provider": "rdr", **page}
            records = [tools.remember(device, record) for record in await client.list_processes()]
            return {"epoch": client.epoch, "scope": "managed", "provider": "rdr", "processes": records}

        return await tools.call("list_processes", device, work)

    @tool()
    async def force_terminate(
        device: str | None = None, deviceId: str | None = None,
        execution_id: str | None = None, pid: int | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Terminate the process group (TERM, then KILL) and return the final record.

        RDC compatibility: pass `deviceId` and `pid`; pid is resolved to the
        managed execution_id/epoch, never signalled blindly.
        """
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            nonlocal execution_id
            assert client is not None
            if execution_id is None:
                if pid is None:
                    raise RDRClientError("execution_id or pid is required", "invalid")
                record = await managed_by_pid(client, device, pid)
                execution_id = record["execution_id"]
            record = await client.cancel_process(execution_id, epoch=tools.epoch_for(device, execution_id, epoch, required=True))
            return {"process": record}

        return await tools.call("force_terminate", device, work)

    @tool()
    async def kill_process(
        device: str | None = None, deviceId: str | None = None, pid: int | None = None,
    ) -> dict[str, Any]:
        """RDC-compatible process termination: managed by execution_id, else by observed pid."""
        device = device_id(device, deviceId)
        if pid is None:
            raise ToolError("[invalid] pid is required")

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            for record in await client.list_processes():
                if record.get("pid") == pid:
                    tools.remember(device, record)
                    cancelled = await client.cancel_process(
                        record["execution_id"], epoch=record["epoch"]
                    )
                    return {"pid": pid, "process": cancelled, "provider": "rdr", "mode": "managed"}
            after, row = 0, None
            while True:
                page = await client.list_system_processes(after_pid=after, limit=500)
                rows = page.get("processes", [])
                row = next((item for item in rows if item.get("pid") == pid), None)
                if row is not None or not rows:
                    break
                after = rows[-1]["pid"]
            if row is None or "started_at" not in row:
                raise RDRClientError(f"no process with pid {pid}", "not_found")
            result = await client.terminate_system_process(
                pid, started_at=row["started_at"], epoch=client.epoch, force=False
            )
            return {"pid": pid, "process": result, "provider": "rdr", "mode": "system"}

        return await tools.call("kill_process", device, work)

    @tool()
    async def list_system_processes(
        device: str | None = None, deviceId: str | None = None,
        after_pid: int = 0, limit: int = 100,
    ) -> dict[str, Any]:
        """List OS processes visible to the runtime. Pass next_cursor as after_pid for more."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await client.list_system_processes(after_pid=after_pid, limit=limit)

        return await tools.call("list_system_processes", device, work)

    @tool()
    async def terminate_system_process(
        pid: int, started_at: float, epoch: str,
        device: str | None = None, deviceId: str | None = None, force: bool = False,
    ) -> dict[str, Any]:
        """Signal one observed OS process. Use force_terminate for a managed process group."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await client.terminate_system_process(pid, started_at=started_at, epoch=epoch, force=force)

        return await tools.call("terminate_system_process", device, work)

    # -- terminals -------------------------------------------------------------

    @tool()
    async def list_terminals(
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """List PTY terminals owned by the device runtime, running and finished."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return {"epoch": client.epoch, "terminals": await client.list_terminals()}

        return await tools.call("list_terminals", device, work)

    @tool()
    async def create_terminal(
        terminal_id: str | None = None,
        device: str | None = None, deviceId: str | None = None,
        command: str | None = None, cwd: str | None = None,
        rows: int = 24, cols: int = 80, epoch: str | None = None,
    ) -> dict[str, Any]:
        """Create a detached PTY. Supply a terminal_id so you can find it if the reply is lost."""
        device = device_id(device, deviceId)
        terminal_id = terminal_id or uuid.uuid4().hex

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            try:
                record = await client.create_terminal(
                    terminal_id, command=command, cwd=cwd, rows=rows, cols=cols, epoch=epoch,
                )
            except RDRClientError as exc:
                if exc.code == "connection_closed":
                    raise RDRClientError(
                        f"{exc}; discover terminal_id={terminal_id} at epoch={epoch or client.epoch} before retrying",
                        exc.code,
                    ) from exc
                raise
            return {"terminal": record}

        return await tools.call("create_terminal", device, work)

    @tool()
    async def get_terminal(
        terminal_id: str,
        device: str | None = None, deviceId: str | None = None,
        epoch: str | None = None, instance: str | None = None,
    ) -> dict[str, Any]:
        """Look up the PTY identity, state, output bounds, exit code and signal."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return {"terminal": await client.get_terminal(terminal_id, epoch=epoch, instance=instance)}

        return await tools.call("get_terminal", device, work)

    @tool()
    async def read_terminal_output(
        terminal_id: str,
        cursor: int = 0, max_bytes: int = 65536, wait_seconds: float = 0.0,
        device: str | None = None, deviceId: str | None = None,
        epoch: str | None = None, instance: str | None = None,
    ) -> dict[str, Any]:
        """Read one PTY output page. The cursor can be resumed by any authorized client."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            meta, data = await client.read_terminal(
                terminal_id, cursor=cursor, max_bytes=max_bytes, wait=max(0.0, min(wait_seconds, 30.0)),
                epoch=epoch, instance=instance,
            )
            return {**_text(meta, data), "_bytes": len(data)}

        return await tools.call("read_terminal_output", device, work)

    async def terminal_control(
        device: str, terminal_id: str, epoch: str, instance: str, action: str, **args: Any,
    ) -> dict[str, Any]:
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return await client.control_terminal(terminal_id, epoch=epoch, instance=instance, action=action, **args)

        return await tools.call(f"{action}_terminal", device, work)

    @tool()
    async def write_terminal(
        terminal_id: str, epoch: str, instance: str, input: str,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Send UTF-8 input once to a PTY. Inspect output before retrying a lost reply."""
        device = device_id(device, deviceId)
        return await terminal_control(device, terminal_id, epoch, instance, "write", data=input.encode("utf-8"))

    @tool()
    async def resize_terminal(
        terminal_id: str, epoch: str, instance: str, rows: int, cols: int,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Resize the identified PTY."""
        device = device_id(device, deviceId)
        return await terminal_control(device, terminal_id, epoch, instance, "resize", rows=rows, cols=cols)

    @tool()
    async def signal_terminal(
        terminal_id: str, epoch: str, instance: str, signal: str | int,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Send a supported signal to the identified PTY."""
        device = device_id(device, deviceId)
        return await terminal_control(device, terminal_id, epoch, instance, "signal", signal=signal)

    @tool()
    async def close_terminal(
        terminal_id: str, epoch: str, instance: str,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Close the identified PTY and return its record. Output remains readable until eviction."""
        device = device_id(device, deviceId)
        return await terminal_control(device, terminal_id, epoch, instance, "close")

    # -- files -------------------------------------------------------------------

    async def file_op(name: str, device: str, op: str, **args: Any) -> dict[str, Any]:
        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            if "fs.v1" in client.capabilities:
                result = await client.filesystem(op, **args)
            else:
                if (
                    args.get("cursor") is not None or args.get("revision") is not None
                    or args.get("max_bytes", MAX_READ_BYTES) != MAX_READ_BYTES
                    or args.get("max_entries", 1000) != 1000
                ):
                    raise RDRClientError("file pagination and custom budgets require fs.v1", "unsupported")
                result = await tools.helper(client, "info" if op == "stat" else op, **args)
            result["_bytes"] = result.get("bytes", len(result.get("text", "").encode("utf-8")))
            return result

        return await tools.call(name, device, work)

    async def _read_path(
        client: RDRClient, path: str, *, offset: int, length: int | None,
        max_bytes: int, cursor: int | None, revision: str | None,
    ) -> dict[str, Any]:
        if "fs.v1" in client.capabilities:
            return await client.filesystem(
                "read", path=path, offset=offset, length=length, max_bytes=max_bytes,
                cursor=cursor, revision=revision,
            )
        if cursor is not None or revision is not None or max_bytes != MAX_READ_BYTES:
            raise RDRClientError("file pagination and custom budgets require fs.v1", "unsupported")
        return await tools.helper(client, "read", path=path, offset=offset, length=length)

    async def _image_payload(client: RDRClient, path: str) -> dict[str, Any]:
        info = await tools.file_info(client, path)
        if info.get("type") != "file":
            raise RDRClientError("read_image requires a regular file", "invalid")
        size = info.get("size")
        if type(size) is not int or size <= 0:
            raise RDRClientError("empty or unreadable image", "invalid")
        if size > MAX_IMAGE_BYTES:
            raise RDRClientError(f"image is {size} bytes; the limit is {MAX_IMAGE_BYTES}", "limit")
        target = info["path"]
        with tempfile.TemporaryDirectory(prefix="rdr-image-") as tmp:
            local = os.path.join(tmp, "image")
            await client.download(target, local, max_bytes=MAX_IMAGE_BYTES)
            data = Path(local).read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            raise RDRClientError(
                f"image grew to {len(data)} bytes; the limit is {MAX_IMAGE_BYTES}", "limit"
            )
        detected = image_format(data)
        if detected is None:
            raise RDRClientError("not a PNG, JPEG, GIF, or WebP image", "unsupported")
        mime, name = detected
        return {"data": data, "mime": mime, "format": name, "path": target, "size": len(data)}

    def _image_result(
        payload: dict[str, Any], device: str, *, source: str = "file",
        content_type: str | None = None, extra: dict[str, Any] | None = None,
    ) -> CallToolResult:
        meta: dict[str, Any] = {
            "device": device, "bytes": payload["size"], "format": payload["format"],
            "source": source,
        }
        if source == "file":
            meta["path"] = payload["path"]
        if content_type:
            meta["content_type"] = content_type
        if extra:
            meta.update(extra)
        return CallToolResult(content=[
            ImageContent(
                type="image", data=base64.b64encode(payload["data"]).decode("ascii"),
                mimeType=payload["mime"],
            ),
            TextContent(type="text", text=json.dumps(meta)),
        ])

    def _text_result(result: dict[str, Any]) -> CallToolResult:
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))],
            structuredContent=result,
        )

    def _maybe_image(result: dict[str, Any], device: str) -> dict[str, Any] | CallToolResult:
        payload = result.pop("_image", None)
        if payload is None:
            return result
        source = result.pop("source", "file")
        content_type = result.pop("content_type", None)
        extra = {key: result[key] for key in ("status", "response_bytes") if key in result}
        return _image_result(payload, device, source=source, content_type=content_type, extra=extra)

    async def _url_fetch(client: RDRClient, url: str) -> dict[str, Any]:
        try:
            return await tools.helper(
                client, "url", url=url, max_bytes=MAX_IMAGE_BYTES, timeout_seconds=30.0,
            )
        except HelperExit as exc:
            message = str(exc)
            if "limit" in message:
                raise RDRClientError("URL response exceeds the byte limit", "limit") from None
            if "unsupported_scheme" in message or "invalid_url" in message:
                raise RDRClientError("only http(s) URLs are supported", "invalid") from None
            if "http_status" in message:
                raise RDRClientError("URL request returned an HTTP error", "unavailable") from None
            raise RDRClientError("URL fetch failed on the device", "unavailable") from None

    async def _unlink(client: RDRClient, path: str) -> None:
        with contextlib.suppress(Exception):
            await client.exec(f"rm -f -- {shlex.quote(path)}", timeout=10)

    def _is_text_type(value: str) -> bool:
        content_type = value.split(";", 1)[0].strip().lower()
        return (content_type.startswith("text/")
                or content_type in ("application/json", "application/xml",
                                    "application/javascript", "application/xhtml+xml")
                or content_type.endswith(("+json", "+xml")))

    def _is_image_type(value: str) -> bool:
        content_type = value.split(";", 1)[0].strip().lower()
        return content_type in ("image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp")

    @tool()
    async def read_file(
        path: str,
        device: str | None = None,
        deviceId: str | None = None,
        offset: int = 0, length: int | None = None,
        max_bytes: int = MAX_READ_BYTES, cursor: int | None = None, revision: str | None = None,
        isUrl: bool = False, range: str | None = None, sheet: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> CallToolResult:
        """Read text by line range, a supported image, or an HTTP(S) URL.

        Text reads keep the byte cursor/revision contract; offset<0 reads the
        tail. A local PNG/JPEG/GIF/WebP returns MCP image content; other binary
        files keep the metadata-only result. With `isUrl`, the selected device
        performs one HTTP(S) GET (text/HTML/JSON or a supported image). URL
        reads are a snapshot, so cursor/revision are rejected and offset/length
        apply to the fetched body. The response is capped at 8 MiB on the
        device; the URL and query are not echoed.
        """
        if range is not None or sheet is not None or options:
            raise ToolError(
                "[unsupported] Excel/PDF/DOCX options are not available; use text, image or URL reads"
            )
        device = device_id(device, deviceId)
        if isUrl:
            if cursor is not None or revision is not None:
                raise ToolError("[invalid] URL reads are a snapshot; use offset/length")

            async def work(client: RDRClient | None) -> dict[str, Any]:
                assert client is not None
                fetched = await _url_fetch(client, path)
                temp = fetched["path"]
                try:
                    content_type = str(fetched.get("content_type") or "")
                    if _is_image_type(content_type):
                        payload = await _image_payload(client, temp)
                        return {
                            "_image": payload, "_bytes": payload["size"],
                            "source": "url", "content_type": content_type,
                            "status": fetched.get("status"),
                            "response_bytes": fetched.get("size"),
                        }
                    if not _is_text_type(content_type):
                        raise RDRClientError(
                            f"unsupported URL content type: {content_type.split(';', 1)[0][:80]}",
                            "unsupported",
                        )
                    result = await _read_path(
                        client, temp, offset=offset, length=length, max_bytes=max_bytes,
                        cursor=None, revision=None,
                    )
                    if result.get("binary"):
                        raise RDRClientError("URL response is binary, not text", "unsupported")
                    result.pop("path", None)
                    result.pop("revision", None)
                    result.update({
                        "source": "url", "content_type": content_type,
                        "status": fetched.get("status"),
                        "response_bytes": fetched.get("size"),
                        "next_cursor": None,
                    })
                    result["_bytes"] = result.get("bytes", len(result.get("text", "").encode("utf-8")))
                    return result
                finally:
                    await _unlink(client, temp)

            result = await tools.call("read_file", device, work)
            payload = _maybe_image(result, device)
            return payload if isinstance(payload, CallToolResult) else _text_result(payload)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            result = await _read_path(
                client, path, offset=offset, length=length, max_bytes=max_bytes,
                cursor=cursor, revision=revision,
            )
            if result.get("binary"):
                try:
                    payload = await _image_payload(client, path)
                except RDRClientError:
                    result["_bytes"] = result.get("bytes", 0)
                    return result
                return {"_image": payload, "_bytes": payload["size"]}
            result["_bytes"] = result.get("bytes", len(result.get("text", "").encode("utf-8")))
            return result

        result = await tools.call("read_file", device, work)
        payload = _maybe_image(result, device)
        return payload if isinstance(payload, CallToolResult) else _text_result(payload)

    @tool()
    async def read_image(
        path: str, device: str | None = None, deviceId: str | None = None,
    ) -> CallToolResult:
        """Read a PNG, JPEG, GIF, or WebP file as an MCP image.

        Uses the same authorized transfer as `rdr get`. Images over 8 MiB are
        refused; use `rdr get` for larger files or other binary data.
        """
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            payload = await _image_payload(client, path)
            return {**payload, "_bytes": payload["size"]}

        payload = await tools.call("read_image", device, work)
        return _image_result(payload, device)

    @tool()
    async def get_file_info(
        path: str, device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Path metadata. Native stat sets lines_complete when lines counts every LF byte."""
        device = device_id(device, deviceId)
        return await file_op("get_file_info", device, "stat", path=path)

    @tool()
    async def list_directory(
        path: str, device: str | None = None, deviceId: str | None = None,
        depth: int = 2, max_entries: int = 1000, cursor: int | None = None,
    ) -> dict[str, Any]:
        """List a directory with sizes. Continue at next_cursor while the tree is unchanged."""
        device = device_id(device, deviceId)
        args = {"cursor": cursor} if cursor is not None else {}
        return await file_op("list_directory", device, "list", path=path, depth=depth, max_entries=max_entries, **args)

    @tool()
    async def create_directory(
        path: str, device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Create a directory and its parents."""
        device = device_id(device, deviceId)
        return await file_op("create_directory", device, "mkdir", path=path)

    @tool()
    async def move_file(
        source: str, destination: str,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Move or rename a path; fails if the destination exists."""
        device = device_id(device, deviceId)
        return await file_op("move_file", device, "move", source=source, destination=destination)

    @tool()
    async def edit_block(
        path: str | None = None, old_string: str | None = None, new_string: str | None = None,
        expected_replacements: int = 1,
        device: str | None = None, deviceId: str | None = None,
        file_path: str | None = None, content: Any = None, range: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Replace exact text, writing atomically.

        RDC compatibility: `file_path` aliases path. DOCX/PDF-style `content`,
        `range` and `options` are rejected as unsupported. Changes nothing
        unless old_string occurs exactly expected_replacements times.
        """
        path = path or file_path
        if not path:
            raise ToolError("[invalid] path or file_path is required")
        if content is not None or range is not None or options:
            raise ToolError("[unsupported] format-specific edit_block modes are not available in this build")
        if old_string is None or new_string is None:
            raise ToolError("[invalid] old_string and new_string are required")
        device = device_id(device, deviceId)
        return await file_op(
            "edit_block", device, "edit", path=path, old=old_string, new=new_string, expected=expected_replacements
        )

    @tool()
    async def read_multiple_files(
        paths: list[str], device: str | None = None, deviceId: str | None = None,
        max_bytes: int = MAX_READ_BYTES,
    ) -> dict[str, Any]:
        """Read up to 50 text files in one call with a shared byte budget and per-file errors/cursors."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            if "fs.v1" in client.capabilities:
                result = await client.filesystem("read_many", paths=paths, max_bytes=max_bytes)
                return {**result, "_bytes": sum(f.get("bytes", 0) for f in result["files"])}
            if max_bytes != MAX_READ_BYTES:
                raise RDRClientError("a shared read budget requires fs.v1", "unsupported")
            if len(paths) > 50:
                raise RDRClientError("batch accepts up to 50 paths", "invalid")
            files = []
            for path in paths:
                try:
                    files.append(await tools.helper(client, "read", path=path))
                except HelperExit as exc:
                    files.append({"path": path, "error": str(exc)})
            return {"files": files, "_bytes": sum(len(f.get("text", "")) for f in files)}

        return await tools.call("read_multiple_files", device, work)

    @tool()
    async def write_file(
        path: str, content: str, mode: Literal["rewrite", "append"] = "rewrite",
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """Write UTF-8 text. `rewrite` replaces the file atomically with checksum verification."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            data = content.encode("utf-8")
            if "fs.v1" in client.capabilities:
                result = await client.write_file(path, data, mode=mode)
                return {**result, "_bytes": len(data)}
            tools.require_legacy_fs(client)
            target = await tools.resolve(client, path)
            with tempfile.TemporaryDirectory(prefix="rdr-mcp-") as tmp:
                local = os.path.join(tmp, "content")
                with open(local, "wb") as f:
                    f.write(data)
                if mode == "rewrite":
                    await client.upload(local, target)
                else:
                    staged = posixpath.join(posixpath.dirname(target), f".rdr-append-{uuid.uuid4().hex}")
                    await client.upload(local, staged)
                    try:
                        await tools.helper(client, "append", path=target, source=staged)
                    except Exception:
                        # The helper removes the staged file once it runs; remove it if it never did.
                        with contextlib.suppress(Exception):
                            await client.exec('rm -f -- "$RDR_STAGED"', env={"RDR_STAGED": staged})
                        raise
            return {"path": target, "bytes_written": len(data), "mode": mode, "_bytes": len(data)}

        return await tools.call("write_file", device, work)

    # -- search (runs as a runtime-owned process; pages through its output) -----

    @tool()
    async def start_search(
        path: str,
        pattern: str,
        device: str | None = None,
        deviceId: str | None = None,
        search_type: Literal["files", "content"] = "files",
        literal: bool = True,
        ignore_case: bool = True,
        file_pattern: str | None = None,
        max_results: int = 1000,
        wait_seconds: float = 2.0,
        searchType: Literal["files", "content"] | None = None,
        literalSearch: bool | None = None,
        ignoreCase: bool | None = None,
        filePattern: str | None = None,
        maxResults: int | None = None,
        contextLines: int = 5,
        earlyTermination: bool = False,
        includeHidden: bool = False,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Start a file-name or content search; returns early results and a search_id.

        RDC compatibility: searchType/literalSearch/ignoreCase/filePattern/maxResults
        map to the RDR names; contextLines/earlyTermination/includeHidden are
        accepted but not implemented; timeout_ms maps to wait_seconds.
        Results stream from a process on the device; page with get_more_search_results.
        """
        device = device_id(device, deviceId)
        search_type = searchType or search_type
        literal = literal if literalSearch is None else literalSearch
        ignore_case = ignore_case if ignoreCase is None else ignoreCase
        file_pattern = filePattern or file_pattern
        max_results = maxResults or max_results
        if timeout_ms is not None:
            wait_seconds = timeout_ms / 1000
        if contextLines != 5 or earlyTermination or includeHidden:
            raise ToolError(
                "[unsupported] contextLines/earlyTermination/includeHidden are not implemented; "
                "use the RDR search defaults"
            )
        search_id = f"{_SEARCH_PREFIX}{uuid.uuid4().hex[:16]}"
        args = {
            "op": "search",
            "path": path,
            "pattern": pattern,
            "search_type": search_type,
            "literal": literal,
            "ignore_case": ignore_case,
            "file_pattern": file_pattern,
            "max_results": max(1, min(max_results, 100_000)),
        }

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            if "fs.v1" in client.capabilities:
                record = await client.start_search(search_id, epoch=client.epoch, **args)
            else:
                tools.require_legacy_fs(client)
                if len(json.dumps(args)) > _MAX_ENV_ARG:
                    raise RDRClientError("search arguments too large for the device helper", "invalid")
                python = (client.identity or {}).get("executable") or "python3"
                record = await client.start_process(
                    f'exec {shlex.quote(python)} -c "$RDR_FS_HELPER"',
                    execution_id=search_id,
                    env={"RDR_FS_HELPER": HELPER_SOURCE, "RDR_FS_ARGS": json.dumps(args)},
                )
            tools.remember(device, record)
            return await _page(client, search_id, 0, wait_seconds, record["epoch"])

        return await tools.call("start_search", device, work)

    async def _page(client: RDRClient, search_id: str, cursor: int, wait: float, epoch: str | None) -> dict[str, Any]:
        meta, data = await client.read_process(
            search_id, cursor=cursor, max_bytes=_SEARCH_PAGE_BYTES, wait=max(0.0, min(wait, 30.0)), epoch=epoch
        )
        boundary = data.rfind(b"\n") + 1
        if not boundary and len(data) == _SEARCH_PAGE_BYTES:
            raise RDRClientError("search record exceeds the 256 KiB page limit", "limit")
        consumed = len(data) if meta["eof"] else boundary
        complete = data[:consumed]
        truncated = meta["truncated"]
        if truncated:
            _, _, complete = complete.partition(b"\n")
        results, done = [], None
        for line in complete.splitlines():
            try:
                item = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                truncated = True
                continue
            if not isinstance(item, dict):
                truncated = True
                continue
            if "done" in item:
                done = item
            elif "error" in item:
                done = {"done": True, "error": item["error"]}
            else:
                results.append(item)
        return {
            "search_id": search_id,
            "epoch": meta["epoch"],
            "exit_code": meta["exit_code"],
            "signal": meta["signal"],
            "_bytes": len(data),
            "results": results,
            "next_cursor": meta["start"] + consumed if consumed else cursor,
            "truncated": truncated,
            # A search stopped before its summary line still ends: no more output will come.
            "finished": done is not None or meta["eof"],
            "summary": done,
            "state": meta["state"],
        }

    @tool()
    async def get_more_search_results(
        search_id: str | None = None,
        cursor: int = 0,
        device: str | None = None,
        deviceId: str | None = None,
        sessionId: str | None = None,
        length: int | None = None,
        offset: int | None = None,
        wait_seconds: float = 1.0,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Next page of a search from `cursor` or by result `offset`/`length`.

        RDC compatibility: sessionId aliases search_id. With `offset`/`length`,
        page through result objects from the retained stream; `next_offset`
        continues the result walk. In this mode `offset=0` is the first result
        of the retained stream, including results already returned by
        `start_search`; it is not a delta from the current page. `cursor` and
        `offset`/`length` are mutually exclusive. Result mode returns
        `next_cursor=None` because a whole-page byte cursor would skip
        unreturned results; use `next_offset`.
        """
        search_id = search_id or sessionId
        if not search_id:
            raise ToolError("[invalid] search_id or sessionId is required")
        result_mode = offset is not None or length is not None
        if result_mode:
            if cursor:
                raise ToolError("[invalid] cursor and offset/length are mutually exclusive")
            if offset is None:
                offset = 0
            if offset < 0 or (length is not None and length < 0):
                raise ToolError("[invalid] offset/length must be >= 0")
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            bound = tools.epoch_for(device, search_id, epoch)
            if not result_mode:
                page = await _page(client, search_id, cursor, wait_seconds, bound)
                tools.remember(device, {"execution_id": search_id, "epoch": page["epoch"]})
                return page
            position, collected, total_bytes = 0, [], 0
            summary = None
            truncated = finished = False
            state = epoch_value = exit_code = signal = None
            for _ in range(100):
                previous = position
                page = await _page(client, search_id, position, wait_seconds, bound)
                collected.extend(page["results"])
                total_bytes += page["_bytes"]
                truncated = truncated or page["truncated"]
                summary = page["summary"] or summary
                finished = page["finished"]
                state, epoch_value = page["state"], page["epoch"]
                exit_code, signal = page["exit_code"], page["signal"]
                position = page["next_cursor"]
                if finished or (length is not None and len(collected) >= offset + length):
                    break
                if not page["results"] and position == previous:
                    break
            end = None if length is None else offset + length
            selected = collected[offset:end]
            more = offset + len(selected) < len(collected)
            tools.remember(device, {"execution_id": search_id, "epoch": epoch_value})
            return {
                "search_id": search_id, "results": selected,
                "offset": offset, "length": length,
                "next_offset": offset + len(selected),
                "total_results": len(collected),
                "next_cursor": None, "truncated": truncated,
                "finished": bool(finished and not more),
                "summary": summary, "state": state,
                "epoch": epoch_value, "exit_code": exit_code, "signal": signal,
                "_bytes": total_bytes,
            }

        return await tools.call("get_more_search_results", device, work)

    @tool()
    async def stop_search(
        search_id: str | None = None,
        device: str | None = None,
        deviceId: str | None = None,
        sessionId: str | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Stop a running search. RDC sessionId aliases search_id."""
        search_id = search_id or sessionId
        if not search_id:
            raise ToolError("[invalid] search_id or sessionId is required")
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            record = await client.cancel_process(search_id, epoch=tools.epoch_for(device, search_id, epoch, required=True))
            return {"search_id": search_id, "epoch": record["epoch"], "state": record["state"],
                    "exit_code": record["exit_code"], "signal": record["signal"]}

        return await tools.call("stop_search", device, work)

    @tool()
    async def list_searches(
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """List searches the device runtime still retains."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            records = await client.list_processes()
            return {
                "searches": [
                    {"search_id": r["execution_id"], "state": r["state"], "started_at": r["started_at"], "epoch": r["epoch"]}
                    for r in records
                    if r["execution_id"].startswith(_SEARCH_PREFIX)
                ]
            }

        return await tools.call("list_searches", device, work)

    # -- RDC compatibility surface -------------------------------------------

    @tool()
    async def who_am_i(deviceId: str | None = None) -> dict[str, Any]:
        """RDR identity and usage; never a vendor plan or token."""
        return {"provider": "rdr", "account": await tools.get_account(),
                "usage": tools.usage.stats(tools.allowed)}

    @tool()
    async def get_tool_result(
        call_id: str, device: str | None = None, deviceId: str | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Look up an RDR execution_id. Pass the original epoch when recovering a call."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            record = tools.remember(device, await client.get_process(call_id, epoch=epoch))
            return {"provider": "rdr", "call_id": call_id, "process": record,
                    "state": record["state"]}

        return await tools.call("get_tool_result", device, work)

    @tool()
    async def list_remote_tool_calls(
        device: str | None = None, deviceId: str | None = None, limit: int = 20,
    ) -> dict[str, Any]:
        """RDC-compatible list of retained RDR executions (no vendor background store)."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            records = [tools.remember(device, record) for record in await client.list_processes()]
            return {"provider": "rdr", "calls": records[-max(1, min(limit, 50)):]}

        return await tools.call("list_remote_tool_calls", device, work)

    @tool()
    async def list_sessions(
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """RDC-compatible PTY sessions; aliases list_terminals."""
        device = device_id(device, deviceId)

        async def work(client: RDRClient | None) -> dict[str, Any]:
            assert client is not None
            return {"provider": "rdr", "sessions": await client.list_terminals()}

        return await tools.call("list_sessions", device, work)

    @tool()
    async def set_config_value(
        key: str, value: Any = None, device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """RDR does not own DesktopCommander configuration keys; fail closed."""
        raise ToolError(
            "[unsupported] RDR does not own blockedCommands/defaultShell/allowedDirectories/"
            "telemetry configuration; use the device runtime or OS configuration"
        )

    @tool()
    async def shutdown(device: str | None = None, deviceId: str | None = None) -> dict[str, Any]:
        """RDR has no relay shutdown control; fail closed instead of stopping a production relay."""
        raise ToolError(
            "[unsupported] RDR has no native relay shutdown; stop the relay/systemd unit on the device"
        )

    @tool()
    async def write_pdf(
        path: str, content: Any, outputPath: str | None = None,
        options: dict[str, Any] | None = None,
        device: str | None = None, deviceId: str | None = None,
    ) -> dict[str, Any]:
        """PDF creation/editing is not available in this build; fail closed honestly."""
        raise ToolError(
            "[unsupported] PDF creation/editing is not available in this build; use write_file or file transfer"
        )

    @tool()
    async def review_device_call(
        tool_name: str, arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Host approval is not available in RDR; never fabricate consent."""
        raise ToolError(
            "[unsupported] review_device_call needs a formal host approval capability; "
            "RDR does not fabricate user approval or bypass platform blocks"
        )

    @tool()
    async def search_remote_support(
        query: str, kind: Literal["question", "problem"] = "question",
        support_case_id: str | None = None,
    ) -> dict[str, Any]:
        """Search RDR's own support articles; provider is rdr, not a vendor service."""
        needle = query.lower()
        matches = [
            {"article_id": key, "title": article["title"]}
            for key, article in SUPPORT_ARTICLES.items()
            if needle in (key + " " + article["title"] + " " + article["body"]).lower()
        ]
        return {"provider": "rdr", "kind": kind, "query": query,
                "articles": matches, "support_case_id": support_case_id}

    @tool()
    async def read_remote_support_article(
        article_id: str, support_case_id: str | None = None,
    ) -> dict[str, Any]:
        """Read an RDR support article; provider is rdr."""
        article = SUPPORT_ARTICLES.get(article_id)
        if article is None:
            raise ToolError(f"[not_found] unknown RDR support article: {article_id}")
        return {"provider": "rdr", "article_id": article_id,
                "support_case_id": support_case_id, **article}

    @tool()
    async def report_remote_support_outcome(
        outcome: Literal["resolved", "partially_resolved", "still_blocked"],
        attempted_article_ids: list[str] | None = None,
        resolved_by_other_means: str | None = None,
        notes: str | None = None,
        support_case_id: str | None = None,
    ) -> dict[str, Any]:
        """Record an outcome locally for RDR's own fault loop; never send it to a vendor."""
        record = {
            "at": time.time(), "outcome": outcome,
            "attempted_article_ids": attempted_article_ids or [],
            "resolved_by_other_means": resolved_by_other_means,
            "notes": notes, "support_case_id": support_case_id,
        }
        state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
        path = state / "rdr" / "support-outcomes.jsonl"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True) + "\n")
        return {"provider": "rdr", "recorded": True, "outcome": outcome, "path": str(path)}

    return mcp

