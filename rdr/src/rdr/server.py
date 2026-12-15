from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal

from .access import AccessConfigWatcher
from .config import AccessConfig, ConfigError
from .process import warm_login_env
from .runtime import RDRServer

__all__ = ["RDRServer"]

logger = logging.getLogger(__name__)


def env_access_tokens() -> tuple[str, ...]:
    raw = os.environ.get("RDR_TOKEN", "").strip()
    return (raw,) if raw else ()


def env_terminal_max_attachments() -> int:
    raw = os.environ.get("RDR_TERMINAL_MAX_ATTACHMENTS", "2").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise SystemExit("RDR_TERMINAL_MAX_ATTACHMENTS must be an integer >= 1") from exc
    if value < 1:
        raise SystemExit("RDR_TERMINAL_MAX_ATTACHMENTS must be >= 1")
    return value


_SIZE_UNITS = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}

# (flag, env var, default, parser, RDRServer keyword)
_LIMITS = (
    ("--process-history-bytes", "RDR_PROCESS_HISTORY_BYTES", "1M", "size", "process_history_bytes"),
    ("--terminal-history-bytes", "RDR_TERMINAL_HISTORY_BYTES", "4M", "size", "terminal_history_bytes"),
    ("--max-active-processes", "RDR_MAX_ACTIVE_PROCESSES", "16", "int", "max_active_processes"),
    ("--max-terminals", "RDR_MAX_TERMINALS", "32", "int", "max_terminals"),
    ("--max-finished-records", "RDR_MAX_FINISHED_RECORDS", "16", "int", "max_finished_records"),
    ("--finished-ttl-seconds", "RDR_FINISHED_TTL_SECONDS", "3600", "float", "finished_ttl_seconds"),
)


def parse_size(value: str) -> int:
    """Parse a positive byte count with an optional K/M/G (binary) suffix."""
    raw = value.strip().upper().removesuffix("IB").removesuffix("B")
    unit = raw[-1:] if raw[-1:] in _SIZE_UNITS else ""
    try:
        number = int(raw[: len(raw) - len(unit)]) * _SIZE_UNITS[unit]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid size: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"size must be > 0: {value!r}")
    return number


def _positive(kind: str) -> object:
    def parse(value: str) -> float | int:
        if kind == "size":
            return parse_size(value)
        try:
            number = int(value) if kind == "int" else float(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"invalid number: {value!r}") from exc
        if number <= 0:
            raise argparse.ArgumentTypeError(f"must be > 0: {value!r}")
        return number

    return parse


def runtime_limits(args: argparse.Namespace) -> dict[str, float | int]:
    return {keyword: getattr(args, keyword) for *_, keyword in _LIMITS}


async def run_server(args: argparse.Namespace) -> None:
    watcher = AccessConfigWatcher(
        args.access_config,
        args.global_access_config,
        poll_seconds=args.access_poll_seconds,
        static_tokens=env_access_tokens(),
    )
    try:
        policy = watcher.load_initial()
    except ConfigError as exc:
        raise SystemExit(str(exc)) from exc

    server = RDRServer(
        args.host,
        args.port,
        policy.tokens,
        terminal_max_attachments=args.terminal_max_attachments,
        **runtime_limits(args),
    )
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async def apply(next_policy: AccessConfig) -> None:
        await server.set_tokens(next_policy.tokens)

    # The listener lives exactly as long as the process; closing RDR is
    # `rdr server stop`, not a config flag. Access config only drives tokens.
    await server.set_enabled(True)
    bound = ", ".join(
        str(sock.getsockname()) for sock in server.listener.sockets or []
    )
    print(
        f"RDR server ready on {bound} (pid={os.getpid()}, "
        f"uid={getattr(os, 'getuid', lambda: None)()}, tokens={len(policy.tokens)}, "
        f"terminal-max-attachments={args.terminal_max_attachments}, "
        f"worst-case output memory="
        f"{server.limits['worst_case_output_bytes'] / (1 << 20):.0f} MiB); "
        f"verify with: rdr identity <host>:<port>",
        flush=True,
    )
    access_task = asyncio.create_task(
        watcher.watch(apply, stop_event=stop_event),
        name="rdr-access-watcher",
    )
    warm_task = asyncio.create_task(warm_login_env(), name="rdr-login-env-warm")
    stop_task = asyncio.create_task(stop_event.wait(), name="rdr-stop-waiter")

    try:
        done, _ = await asyncio.wait(
            {access_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if access_task in done and not stop_event.is_set():
            exception = access_task.exception()
            if exception is not None:
                raise RuntimeError("RDR access watcher stopped unexpectedly") from exception
            raise RuntimeError("RDR access watcher stopped unexpectedly")
    finally:
        stop_event.set()
        for task in (access_task, stop_task, warm_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(access_task, stop_task, warm_task, return_exceptions=True)
        await server.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RDR remote diagnostic runtime")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=19090)
    parser.add_argument(
        "--terminal-max-attachments",
        type=int,
        default=env_terminal_max_attachments(),
        metavar="N",
        help=(
            "maximum simultaneous attachments per stateful terminal "
            "(default: RDR_TERMINAL_MAX_ATTACHMENTS or 2)"
        ),
    )
    parser.add_argument(
        "--access-config",
        default=os.environ.get("RDR_ACCESS_CONFIG", "/etc/rdr/access.json"),
        help="host-local access config JSON",
    )
    parser.add_argument(
        "--global-access-config",
        default=os.environ.get(
            "RDR_GLOBAL_ACCESS_CONFIG", "/data/bucket/rdr/access.json"
        ),
        help="optional shared access config JSON on the mounted bucket",
    )
    parser.add_argument("--access-poll-seconds", type=float, default=30.0)
    limits = parser.add_argument_group(
        "output memory limits",
        "Worst case = active processes x 2 x process history + terminals x terminal "
        "history + finished records x the larger record. Defaults bound it to 224 MiB; "
        "memory is only used as output arrives. Low-memory hosts can set e.g. "
        "RDR_TERMINAL_HISTORY_BYTES=1M (also caps detached replay).",
    )
    for flag, env, default, kind, keyword in _LIMITS:
        try:
            initial = _positive(kind)(os.environ.get(env, default))
        except argparse.ArgumentTypeError as exc:
            raise SystemExit(f"{env}: {exc}") from exc
        limits.add_argument(
            flag, dest=keyword, type=_positive(kind), default=initial,
            help=f"default: {env} or {default}",
        )
    parser.add_argument("-v", "--verbose", action="count", default=0)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.terminal_max_attachments < 1:
        raise SystemExit("--terminal-max-attachments must be >= 1")
    level = logging.WARNING
    if args.verbose == 1:
        level = logging.INFO
    elif args.verbose >= 2:
        level = logging.DEBUG
    logging.basicConfig(level=level)
    asyncio.run(run_server(args))


if __name__ == "__main__":
    main()
