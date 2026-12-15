from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import sys
import uuid
from pathlib import Path
from typing import Any

from . import account
from .client import RDRClient, RDRClientError
from .config import ConfigError, import_installer_token, resolve_access_token
from .deploy import default_log_file, default_state_dir, run_server_command

DEFAULT_ACCESS_CONFIG = "~/.config/rdr/access.json"
_REMOTE_SPEC = re.compile(r"^(?P<host>\[[^\]]+\]|[^:]+):(?P<port>\d+):(?P<path>.+)$")


def parse_endpoint(value: str) -> tuple[str, int]:
    if ":" not in value:
        raise argparse.ArgumentTypeError("endpoint must be HOST:PORT")
    host, raw_port = value.rsplit(":", 1)
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("endpoint port must be an integer") from exc
    if not host or port <= 0 or port > 65535:
        raise argparse.ArgumentTypeError("invalid endpoint")
    return host, port


def parse_remote_spec(value: str) -> tuple[tuple[str, int], str]:
    match = _REMOTE_SPEC.fullmatch(value)
    if match is None:
        raise argparse.ArgumentTypeError(
            "remote path must be HOST:PORT:PATH; bracket IPv6 hosts"
        )
    host = match.group("host")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port = int(match.group("port"))
    path = match.group("path")
    if port <= 0 or port > 65535 or not path:
        raise argparse.ArgumentTypeError("invalid remote path")
    return (host, port), path


def resolve_access_config_path(value: str | None) -> str:
    configured = value or os.environ.get("RDR_ACCESS_CONFIG") or DEFAULT_ACCESS_CONFIG
    return os.path.expanduser(configured)


def _add_access_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--access-config",
        help=(
            "use the first token in this file. Without this flag, use RDR_TOKEN "
            "or fall back to RDR_ACCESS_CONFIG or ~/.config/rdr/access.json"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="RDR remote runtime client",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "execution shapes:\n"
            "  rdr exec ...      stateless one-shot remote work\n"
            "  rdr connect ...   stateful remote terminal for work whose process "
            "state must survive multiple interactions or transport reconnects\n"
            "  rdr process ...   runtime-owned command that survives client "
            "disconnect; rediscover with list/get, read output by cursor\n\n"
            "Use `rdr connect --help` to discover stateful terminal controls."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    account.add_parser(sub)

    connect_parser = sub.add_parser(
        "connect",
        help="open or attach a stateful remote terminal",
        description=(
            "Open or attach a stateful remote terminal.\n\n"
            "Use this when the remote process must keep state across multiple "
            "interactions or transport reconnects. For one-shot remote work, "
            "prefer `rdr exec`."
        ),
        epilog=(
            "examples:\n"
            "  rdr connect HOST:PORT --terminal-id debug\n"
            "  rdr connect HOST:PORT --attach debug\n\n"
            "A transport disconnect detaches only that client. The remote terminal "
            "continues until its process exits, it is explicitly closed, access is "
            "revoked, or the RDR server stops."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    connect_parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    connect_parser.add_argument("--cwd")
    terminal_group = connect_parser.add_mutually_exclusive_group()
    terminal_group.add_argument(
        "--terminal-id",
        help="stable id for a newly opened stateful terminal; generated when omitted",
    )
    terminal_group.add_argument(
        "--attach",
        metavar="TERMINAL_ID",
        help="attach to an existing stateful terminal owned by the remote runtime",
    )
    connect_parser.add_argument("--epoch")
    connect_parser.add_argument("--instance")
    _add_access_config(connect_parser)

    exec_parser = sub.add_parser(
        "exec", help="run one stateless remote shell command"
    )
    exec_parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    exec_parser.add_argument("remote_command")
    exec_parser.add_argument("--cwd")
    exec_parser.add_argument("--timeout", type=float)
    _add_access_config(exec_parser)

    process_parser = sub.add_parser(
        "process",
        help="runtime-owned processes that survive client disconnect",
        description=(
            "Start a non-PTY process owned by the remote runtime, then query it "
            "from any later client. Output is kept in bounded per-stream history "
            "addressed by byte cursor; records end when evicted, access is "
            "revoked, or the server restarts (a new epoch)."
        ),
        epilog=(
            "examples:\n"
            "  rdr process start HOST:PORT 'make -j8' --id build-1\n"
            "  rdr process read HOST:PORT build-1 --follow\n"
            "  rdr process read HOST:PORT build-1 --stream stderr --cursor 0 --json\n"
            "  rdr process list HOST:PORT\n\n"
            "If `start` loses its response, run `rdr process get` with the same id;"
            " repeating `start` with the same id and arguments never runs twice"
            " while the record is retained."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    process_sub = process_parser.add_subparsers(dest="process_command", required=True)

    def process_command(name: str, help_text: str, *, with_id: bool = True) -> argparse.ArgumentParser:
        command_parser = process_sub.add_parser(name, help=help_text)
        command_parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
        if with_id:
            command_parser.add_argument("execution_id")
        _add_access_config(command_parser)
        return command_parser

    process_start = process_command("start", "start a runtime-owned process", with_id=False)
    process_start.add_argument("remote_command")
    process_start.add_argument("--id", help="stable execution id; generated when omitted")
    process_start.add_argument("--cwd")
    process_start.add_argument("--timeout", type=float)
    process_start.add_argument("--epoch", help="runtime epoch observed before this start or retry")
    process_start.add_argument(
        "--stdin", action="store_true", help="keep stdin open for `rdr process write`"
    )
    process_command("get", "show one process record as JSON").add_argument("--epoch")
    process_command("list", "list retained process records as JSON", with_id=False)
    process_read = process_command("read", "read process output by byte cursor")
    process_read.add_argument("--stream", choices=("stdout", "stderr"), default="stdout")
    process_read.add_argument("--epoch")
    process_write = process_command("write", "send local stdin bytes to the process stdin")
    process_write.add_argument("--eof", action="store_true", help="close remote stdin afterwards")
    process_cancel = process_command("cancel", "terminate the process group")
    for epoch_parser in (process_write, process_cancel):
        epoch_parser.add_argument(
            "--epoch", help="refuse with epoch_mismatch if the runtime restarted since discovery"
        )

    fs_parser = sub.add_parser("fs", help="perform native device filesystem operations and return JSON")
    fs_sub = fs_parser.add_subparsers(dest="fs_command", required=True)

    def file_command(name: str, help_text: str, *paths: str) -> argparse.ArgumentParser:
        parser = fs_sub.add_parser(name, help=help_text)
        parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
        for path in paths:
            parser.add_argument(path, nargs="+" if path == "paths" else None)
        _add_access_config(parser)
        return parser

    file_read = file_command("read", "read UTF-8 text by line, tail, or byte cursor", "path")
    file_read.add_argument("--offset", type=int)
    file_read.add_argument("--length", type=int)
    file_read.add_argument("--cursor", type=int)
    file_read.add_argument("--revision")
    file_read.add_argument("--max-bytes", type=int)
    file_batch = file_command("read-many", "read up to 50 paths with one byte budget", "paths")
    file_batch.add_argument("--max-bytes", type=int)
    file_list = file_command("list", "page through a directory tree", "path")
    file_list.add_argument("--depth", type=int)
    file_list.add_argument("--max-entries", type=int)
    file_list.add_argument("--cursor", type=int)
    file_command("stat", "show file metadata", "path")
    file_command("mkdir", "create a directory and its parents", "path")
    file_command("move", "rename or move a path", "source", "destination")
    file_edit = file_command("edit", "replace exact UTF-8 text", "path", "old", "new")
    file_edit.add_argument("--expected", type=int)
    file_write = file_command("write", "write local stdin bytes atomically", "path")
    file_write.add_argument("--append", action="store_true")
    file_search = file_command("search", "start a search; read the returned id with rdr process read", "path", "pattern")
    file_search.add_argument("--id")
    file_search.add_argument("--content", action="store_true")
    file_search.add_argument("--regex", action="store_true")
    file_search.add_argument("--case-sensitive", action="store_true")
    file_search.add_argument("--file-pattern")

    terminal_parser = sub.add_parser(
        "terminal",
        help="discover and read stateful terminals without attaching",
        description=(
            "List, inspect and read PTY terminals owned by the remote runtime. "
            "Reading by cursor neither attaches nor consumes the detached replay "
            "that `rdr connect --attach` receives. Use `rdr connect` to interact."
        ),
    )
    terminal_sub = terminal_parser.add_subparsers(dest="terminal_command", required=True)
    terminal_list = terminal_sub.add_parser("list", help="list running and finished terminals")
    terminal_list.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    _add_access_config(terminal_list)
    for name, help_text in (("get", "show one terminal record"), ("read", "read terminal output by cursor")):
        terminal_command = terminal_sub.add_parser(name, help=help_text)
        terminal_command.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
        terminal_command.add_argument("terminal_id")
        _add_access_config(terminal_command)
        terminal_command.add_argument("--epoch")
        terminal_command.add_argument("--instance")
    terminal_read = terminal_command
    for name in ("create", "write", "resize", "signal", "close"):
        control = terminal_sub.add_parser(name, help=f"{name} a PTY without a streaming attachment")
        control.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
        control.add_argument("terminal_id")
        control.add_argument("--epoch", required=name != "create")
        _add_access_config(control)
        if name == "create":
            control.add_argument("--remote-command")
            control.add_argument("--cwd")
        else:
            control.add_argument("--instance", required=True)
        if name in ("create", "resize"):
            control.add_argument("--rows", type=int, default=24, required=name == "resize")
            control.add_argument("--cols", type=int, default=80, required=name == "resize")
        if name == "signal":
            control.add_argument("signal")

    system_parser = sub.add_parser("system-process", help="observe or signal an OS process")
    system_sub = system_parser.add_subparsers(dest="system_command", required=True)
    system_list = system_sub.add_parser("list")
    system_list.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    system_list.add_argument("--after-pid", type=int, default=0)
    system_list.add_argument("--limit", type=int, default=100)
    _add_access_config(system_list)
    system_kill = system_sub.add_parser("terminate")
    system_kill.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    system_kill.add_argument("pid", type=int)
    system_kill.add_argument("--started-at", type=float, required=True)
    system_kill.add_argument("--epoch", required=True)
    system_kill.add_argument("--force", action="store_true")
    _add_access_config(system_kill)

    for read_parser in (process_read, terminal_read):
        read_parser.add_argument("--cursor", type=int, default=0)
        read_parser.add_argument("--max-bytes", type=int)
        read_parser.add_argument("--wait", type=float, default=0.0, help="seconds to wait for new output")
        read_parser.add_argument(
            "--follow", action="store_true", help="keep reading until the output ends; exit with its code"
        )
        read_parser.add_argument(
            "--json",
            action="store_true",
            help="print JSON lines with cursor metadata and UTF-8 text instead of raw bytes",
        )

    doctor_parser = sub.add_parser("doctor", help="check a device and print identity, epoch, capabilities and limits")
    doctor_parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    _add_access_config(doctor_parser)

    identity_parser = sub.add_parser("identity", help="show remote runtime identity")
    identity_parser.add_argument("endpoint", type=parse_endpoint, metavar="HOST:PORT")
    _add_access_config(identity_parser)

    get_parser = sub.add_parser("get", help="download a remote file")
    get_parser.add_argument(
        "remote", type=parse_remote_spec, metavar="HOST:PORT:REMOTE_PATH"
    )
    get_parser.add_argument("local_path")
    _add_access_config(get_parser)

    put_parser = sub.add_parser("put", help="upload a local file")
    put_parser.add_argument("local_path")
    put_parser.add_argument(
        "remote", type=parse_remote_spec, metavar="HOST:PORT:REMOTE_PATH"
    )
    _add_access_config(put_parser)

    config_parser = sub.add_parser("config", help="manage a local access config")
    config_sub = config_parser.add_subparsers(dest="config_command", required=True)
    import_parser = config_sub.add_parser(
        "import-token",
        help="import an RDR installer's token from stdin",
        description="Read the installer from stdin and put its token first in a local access config.",
    )
    import_parser.add_argument(
        "--access-config",
        help="destination JSON; defaults to RDR_ACCESS_CONFIG or ~/.config/rdr/access.json",
    )

    server_parser = sub.add_parser(
        "server",
        help="manage the local rdr-server (start/status/stop)",
        description=(
            "Install and startup are separate: the package is installed with "
            "pip once, then started/stopped with these commands.\n\n"
            "recommended token sources: server access config file "
            "(/etc/rdr/access.json by default) or RDR_TOKEN env. "
            "--token remains available for compatibility but can expose secrets "
            "through shell history or process launch records.\n"
            "A server without any token still starts and listens, but rejects "
            "auth with 'server token not configured' until one is configured.\n\n"
            "quick start: configure /etc/rdr/access.json, then run "
            "rdr server start ; rdr server status\n"
            "full flow: rdr/GUIDE.md"
        ),
    )
    server_parser.formatter_class = argparse.RawDescriptionHelpFormatter
    server_sub = server_parser.add_subparsers(dest="server_command", required=True)

    start_parser = server_sub.add_parser(
        "start", help="start rdr-server in the background and wait until ready"
    )
    start_parser.add_argument("--host", default="0.0.0.0")
    start_parser.add_argument("--port", type=int, default=19090)
    start_parser.add_argument(
        "--token",
        help=(
            "compatibility option for a server access token; prefer RDR_TOKEN "
            "or an access config file to avoid exposing secrets in shell history"
        ),
    )
    start_parser.add_argument(
        "--access-config",
        help="server access config JSON; defaults to RDR_ACCESS_CONFIG or /etc/rdr/access.json",
    )
    start_parser.add_argument("--pid-file", default=str(default_state_dir() / "server.pid"))
    start_parser.add_argument("--log-file", default=str(default_log_file()))
    start_parser.add_argument("--wait-seconds", type=float, default=10.0)

    status_parser = server_sub.add_parser(
        "status", help="report local rdr-server process, listener and auth state"
    )
    status_parser.add_argument("--port", type=int, default=19090)
    status_parser.add_argument("--pid-file", default=str(default_state_dir() / "server.pid"))
    _add_access_config(status_parser)

    stop_parser = server_sub.add_parser("stop", help="stop the managed rdr-server")
    stop_parser.add_argument("--pid-file", default=str(default_state_dir() / "server.pid"))
    return parser


async def _connect(
    endpoint: tuple[str, int],
    access_config: str | None,
) -> RDRClient:
    host, port = endpoint
    access_path = resolve_access_config_path(access_config)
    try:
        token = resolve_access_token(access_path, config_only=access_config is not None)
    except ConfigError as exc:
        raise SystemExit(f"{exc}\nSee 'rdr config import-token --help' for Token import.") from exc

    client = RDRClient(host, port, token)
    try:
        await client.connect()
    except RDRClientError as exc:
        if (
            str(exc) == "invalid token"
            and access_config is None
            and os.environ.get("RDR_TOKEN", "").strip()
        ):
            raise RDRClientError(
                "invalid token (using RDR_TOKEN; use --access-config to select a file)"
            ) from exc
        raise
    return client


async def _run_exec(client: RDRClient, args: argparse.Namespace) -> int:
    def stdout(data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    def stderr(data: bytes) -> None:
        sys.stderr.buffer.write(data)
        sys.stderr.buffer.flush()

    result = await client.exec(
        args.remote_command,
        cwd=args.cwd,
        timeout=args.timeout,
        on_stdout=stdout,
        on_stderr=stderr,
        capture_limit=0,
    )
    return int(result["exit_code"] or 0)


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2), flush=True)


async def _run_read(read: Any, args: argparse.Namespace) -> int:
    cursor = args.cursor
    while True:
        meta, data = await read(
            cursor=cursor,
            max_bytes=args.max_bytes,
            wait=max(args.wait, 5.0) if args.follow else args.wait,
        )
        if args.json:
            print(
                json.dumps({**meta, "text": data.decode("utf-8", "replace")}),
                flush=True,
            )
        else:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            if meta["truncated"]:
                print(
                    f"rdr: {meta['start'] - cursor} bytes before cursor {meta['start']} were evicted",
                    file=sys.stderr,
                    flush=True,
                )
        cursor = meta["next"]
        if not args.follow or meta["eof"]:
            break
    if not args.json:
        # Raw bytes own stdout; cursor metadata goes to stderr as one JSON line.
        print(json.dumps(meta), file=sys.stderr, flush=True)
    if args.follow:
        code = meta.get("exit_code")
        return code if isinstance(code, int) else 1
    return 0


async def _run_process(client: RDRClient, args: argparse.Namespace) -> int:
    command = args.process_command
    if command == "start":
        execution_id = args.id or uuid.uuid4().hex
        try:
            record = await client.start_process(
                args.remote_command,
                execution_id=execution_id,
                cwd=args.cwd,
                timeout=args.timeout,
                stdin=args.stdin,
                epoch=args.epoch or client.epoch,
            )
        except RDRClientError as exc:
            if exc.code == "connection_closed":
                host, port = args.endpoint
                raise RDRClientError(
                    f"{exc}; start may have happened, check with: "
                    f"rdr process get {host}:{port} {execution_id} --epoch {args.epoch or client.epoch}"
                ) from exc
            raise
        _print_json(record)
        return 0
    if command == "get":
        _print_json(await client.get_process(args.execution_id, epoch=args.epoch))
        return 0
    if command == "list":
        _print_json(await client.list_processes())
        return 0
    if command == "cancel":
        _print_json(await client.cancel_process(args.execution_id, epoch=args.epoch))
        return 0
    if command == "write":
        total = 0
        while chunk := sys.stdin.buffer.read1(256 * 1024):
            total += await client.write_process(args.execution_id, chunk, epoch=args.epoch)
        if args.eof:
            await client.write_process(args.execution_id, b"", eof=True, epoch=args.epoch)
        print(f"{total} bytes written", file=sys.stderr)
        return 0

    async def read(**kwargs: Any) -> Any:
        return await client.read_process(
            args.execution_id, stream=args.stream, epoch=args.epoch, **kwargs
        )

    return await _run_read(read, args)


async def _run_terminal(client: RDRClient, args: argparse.Namespace) -> int:
    action = args.terminal_command
    if action == "list":
        _print_json(await client.list_terminals())
    elif action == "get":
        _print_json(await client.get_terminal(args.terminal_id, epoch=args.epoch, instance=args.instance))
    elif action == "create":
        _print_json(await client.create_terminal(
            args.terminal_id, command=args.remote_command, cwd=args.cwd, rows=args.rows, cols=args.cols, epoch=args.epoch,
        ))
    elif action == "read":
        async def read(**kwargs: Any) -> Any:
            return await client.read_terminal(args.terminal_id, epoch=args.epoch, instance=args.instance, **kwargs)

        return await _run_read(read, args)
    else:
        details: dict[str, Any] = {}
        if action == "write":
            details["data"] = sys.stdin.buffer.read(65537)
        if action == "resize":
            details.update(rows=args.rows, cols=args.cols)
        if action == "signal":
            details["signal"] = int(args.signal) if args.signal.isdecimal() else args.signal
        _print_json(await client.control_terminal(
            args.terminal_id, epoch=args.epoch, instance=args.instance, action=action, **details,
        ))
    return 0


async def _run_connect(client: RDRClient, args: argparse.Namespace) -> int:
    if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RDRClientError("interactive connect requires a POSIX TTY")

    import termios
    import tty

    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    size = shutil.get_terminal_size((80, 24))
    if args.attach:
        terminal = await client.attach_terminal(args.attach, epoch=args.epoch, instance=args.instance)
        await terminal.resize(size.lines, size.columns)
    else:
        terminal = await client.open_terminal(
            cwd=args.cwd,
            rows=size.lines,
            cols=size.columns,
            terminal_id=args.terminal_id,
        )

    print(f"rdr terminal id: {terminal.terminal_id}", file=sys.stderr, flush=True)
    if terminal.replay_truncated:
        print(
            "rdr: detached terminal output exceeded replay buffer; oldest output was dropped",
            file=sys.stderr,
            flush=True,
        )

    loop = asyncio.get_running_loop()
    input_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def readable() -> None:
        try:
            data = os.read(fd, 65536)
        except OSError:
            data = b""
        input_queue.put_nowait(data or None)

    def resized() -> None:
        current = shutil.get_terminal_size((80, 24))
        asyncio.create_task(terminal.resize(current.lines, current.columns))

    async def input_loop() -> None:
        while True:
            data = await input_queue.get()
            if data is None:
                return
            await terminal.write(data)

    async def output_loop() -> int:
        while True:
            header, payload = await terminal.read()
            frame_type = header.get("type")
            if frame_type == "terminal.output":
                os.write(sys.stdout.fileno(), payload)
            elif frame_type == "terminal.exit":
                code = header.get("exit_code")
                return int(code) if isinstance(code, int) else 1
            elif frame_type in {"terminal.error", "connection.closed"}:
                raise RDRClientError(header.get("error", "terminal failed"))

    try:
        tty.setraw(fd)
        loop.add_reader(fd, readable)
        if hasattr(signal, "SIGWINCH"):
            loop.add_signal_handler(signal.SIGWINCH, resized)

        input_task = asyncio.create_task(input_loop())
        output_task = asyncio.create_task(output_loop())
        done, pending = await asyncio.wait(
            {input_task, output_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if output_task in done:
            return output_task.result()
        # Local TTY disappeared while the remote process is still alive.
        # Preserve the stateful session instead of terminating it.
        await terminal.detach()
        return 0
    finally:
        loop.remove_reader(fd)
        if hasattr(signal, "SIGWINCH"):
            try:
                loop.remove_signal_handler(signal.SIGWINCH)
            except Exception:
                pass
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)


async def _run_fs(client: RDRClient, args: argparse.Namespace) -> int:
    op = args.fs_command.replace("-", "_")
    if op == "write":
        limit = int(client.limits.get("fs_write_bytes", 8 << 20))
        data = sys.stdin.buffer.read(limit + 1)
        if len(data) > limit:
            raise RDRClientError("inline write exceeds device limit; use rdr put", "limit")
        result = await client.write_file(args.path, data, mode="append" if args.append else "rewrite")
    elif op == "search":
        result = await client.start_search(
            args.id or f"search-{uuid.uuid4().hex}", path=args.path, pattern=args.pattern,
            search_type="content" if args.content else "files", literal=not args.regex,
            ignore_case=not args.case_sensitive, file_pattern=args.file_pattern,
        )
    else:
        fields = {name: value for name, value in vars(args).items()
                  if name not in {"command", "endpoint", "fs_command", "access_config"} and value is not None}
        result = await client.filesystem(op, **fields)
    _print_json(result)
    return 0


async def run(args: argparse.Namespace) -> int:
    if args.command == "account":
        return await account.run(args)
    if args.command == "server":
        return await run_server_command(args)
    if args.command == "config":
        path = Path(resolve_access_config_path(args.access_config))
        try:
            import_installer_token(sys.stdin.buffer.read().decode("utf-8"), path)
        except UnicodeError as exc:
            raise SystemExit("rdr: expected UTF-8 text in the RDR installer") from exc
        except (ConfigError, OSError) as exc:
            raise SystemExit(f"rdr: {exc}") from exc
        print(f"RDR access config updated: {path}")
        return 0

    if args.command == "get":
        endpoint, remote_path = args.remote
    elif args.command == "put":
        endpoint, remote_path = args.remote
    else:
        endpoint = args.endpoint
        remote_path = None

    client = await _connect(endpoint, args.access_config)
    try:
        if args.command == "connect":
            return await _run_connect(client, args)
        if args.command == "exec":
            return await _run_exec(client, args)
        if args.command == "process":
            return await _run_process(client, args)
        if args.command == "fs":
            return await _run_fs(client, args)
        if args.command == "terminal":
            return await _run_terminal(client, args)
        if args.command == "get":
            assert remote_path is not None
            size = await client.download(remote_path, args.local_path)
            print(f"{size} bytes downloaded", file=sys.stderr)
            return 0
        if args.command == "put":
            assert remote_path is not None
            size = await client.upload(args.local_path, remote_path)
            print(f"{size} bytes uploaded", file=sys.stderr)
            return 0
        if args.command == "doctor":
            _print_json({
                "identity": await client.get_identity(), "epoch": client.epoch,
                "capabilities": sorted(client.capabilities), "limits": client.limits,
            })
            return 0
        if args.command == "system-process":
            if args.system_command == "list":
                _print_json(await client.list_system_processes(after_pid=args.after_pid, limit=args.limit))
            else:
                _print_json(await client.terminate_system_process(
                    args.pid, started_at=args.started_at, epoch=args.epoch, force=args.force,
                ))
            return 0
        if args.command == "identity":
            identity = await client.get_identity()
            for key, value in identity.items():
                print(f"{key}: {value}")
            return 0
        raise AssertionError(args.command)
    finally:
        await client.close()


def main() -> None:
    args = build_parser().parse_args()
    try:
        raise SystemExit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except RDRClientError as exc:
        print(f"rdr: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
