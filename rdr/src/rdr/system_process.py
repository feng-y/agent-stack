"""Observe OS processes and signal one observed identity."""

from __future__ import annotations

import errno
import os
import signal
import threading
from typing import Any

from .protocol import OperationError

try:
    import psutil
except ImportError:
    psutil = None

CAPABILITY = "system.process.v1"


def dispatch_system_process(
    action: str, args: dict[str, Any], stop: threading.Event, managed_pids: set[int],
) -> dict[str, Any]:
    if psutil is None:
        raise OperationError("unsupported", "system processes need rdr-runtime[system]")

    def check_cancelled() -> None:
        if stop.is_set():
            raise OperationError("cancelled", "system process request cancelled")

    if action == "list":
        after, limit = args.get("after_pid", 0), args.get("limit", 100)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise OperationError("invalid", "after_pid must be nonnegative and limit must be between 1 and 500")
        candidates = [pid for pid in sorted(psutil.pids()) if pid > after]
        results = []
        for pid in candidates[:limit]:
            check_cancelled()
            try:
                process = psutil.Process(pid)
                with process.oneshot():
                    results.append({
                        "pid": pid, "ppid": process.ppid(), "name": process.name()[:256],
                        "started_at": process.create_time(), "status": process.status(),
                        "managed": pid in managed_pids,
                    })
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                results.append({"pid": pid, "status": "denied", "managed": pid in managed_pids})
        truncated = len(candidates) > limit
        return {"processes": results, "truncated": truncated, "next_cursor": candidates[limit - 1] if truncated else None}

    pid, started_at, force = args.get("pid"), args.get("started_at"), args.get("force", False)
    if type(pid) is not int or not 0 < pid <= 0x7fffffff or type(started_at) not in (float, int) or type(force) is not bool:
        raise OperationError("invalid", "terminate requires a positive pid, started_at, and optional boolean force")
    if pid == os.getpid():
        raise OperationError("denied", "cannot terminate the RDR runtime through the system process API")
    if pid in managed_pids:
        raise OperationError("conflict", "use the managed process or terminal API for this pid")

    fd = None
    try:
        # Acquire the kernel identity before reading the PID's creation time.
        # Sending through the fd cannot terminate a successor under the same PID.
        if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
            try:
                fd = os.pidfd_open(pid)
            except OSError as exc:
                if exc.errno != errno.ENOSYS:
                    raise
        process = psutil.Process(pid)
        if process.create_time() != started_at:
            raise OperationError("stale", "pid creation time changed; list processes again")
        check_cancelled()
        if fd is not None:
            signal.pidfd_send_signal(fd, signal.SIGKILL if force else signal.SIGTERM)
        elif force:
            process.kill()
        else:
            process.terminate()
    except (psutil.NoSuchProcess, ProcessLookupError) as exc:
        raise OperationError("not_found", "process no longer exists") from exc
    except (psutil.AccessDenied, PermissionError) as exc:
        raise OperationError("denied", "OS denied the process signal") from exc
    finally:
        if fd is not None:
            os.close(fd)
    return {"pid": pid, "started_at": started_at, "status": "signal_sent", "force": force}
