"""Stdlib-only file helper executed on the device as ``python -c <source>``.

Arguments arrive as JSON in ``RDR_FS_ARGS`` so paths never pass through a
shell. Each operation prints one JSON object, except ``search``, which prints
one JSON line per match and a final ``{"done": ...}`` line so callers can page
through results by byte cursor while it runs.
"""

import fnmatch
import json
import os
import re
import shutil
import stat
import sys
import tempfile

SNIFF_BYTES = 8192


def _path(value):
    return os.path.abspath(os.path.expanduser(value))


def _is_binary(path):
    with open(path, "rb") as f:
        return b"\0" in f.read(SNIFF_BYTES)


def _atomic_write(path, chunks, before_replace=lambda: None):
    directory = os.path.dirname(path) or "."
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
    fd, temp = tempfile.mkstemp(prefix=".rdr-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            for chunk in chunks:
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(temp, mode)
        before_replace()
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def op_read(args):
    path = _path(args["path"])
    max_bytes = int(args.get("max_bytes", 1 << 20))
    size = os.path.getsize(path)
    if _is_binary(path):
        return {"path": path, "binary": True, "size": size}
    with open(path, "rb") as f:
        raw = f.read(max_bytes + 1)
    clipped = len(raw) > max_bytes
    text = raw[:max_bytes].decode("utf-8", "replace")
    lines = text.splitlines(keepends=True)
    offset = int(args.get("offset", 0))
    length = args.get("length")
    start = max(0, len(lines) + offset) if offset < 0 else offset
    end = len(lines) if length is None else start + int(length)
    return {
        "path": path,
        "binary": False,
        "size": size,
        "total_lines": len(lines),
        "start_line": start,
        "text": "".join(lines[start:end]),
        "clipped_at_bytes": max_bytes if clipped else None,
        "replaced_invalid_utf8": "�" in text,
    }


def op_append(args):
    path, source = _path(args["path"]), _path(args["source"])
    try:
        with open(source, "rb") as src, open(path, "ab") as dst:
            shutil.copyfileobj(src, dst)
    finally:
        os.unlink(source)
    return {"path": path, "size": os.path.getsize(path)}


def op_list(args):
    root = _path(args["path"])
    depth = int(args.get("depth", 2))
    limit = int(args.get("max_entries", 1000))
    entries = []

    def walk(directory, level):
        try:
            names = sorted(os.listdir(directory))
        except OSError as exc:
            entries.append({"path": directory, "error": exc.strerror})
            return
        for name in names:
            if len(entries) >= limit:
                return
            full = os.path.join(directory, name)
            is_dir = os.path.isdir(full) and not os.path.islink(full)
            try:
                size = None if is_dir else os.lstat(full).st_size
            except OSError:
                size = None
            entries.append({"path": os.path.relpath(full, root), "type": "dir" if is_dir else "file", "size": size})
            if is_dir and level < depth:
                walk(full, level + 1)

    walk(root, 1)
    return {"path": root, "entries": entries, "truncated": len(entries) >= limit}


def op_info(args):
    path = _path(args["path"])
    st = os.lstat(path)
    kind = "dir" if stat.S_ISDIR(st.st_mode) else "symlink" if stat.S_ISLNK(st.st_mode) else "file"
    info = {"path": path, "type": kind, "size": st.st_size, "mode": oct(stat.S_IMODE(st.st_mode)), "mtime": st.st_mtime, "uid": st.st_uid}
    if kind == "file" and st.st_size <= (1 << 20) and not _is_binary(path):
        with open(path, "rb") as f:
            info["lines"] = f.read().count(b"\n")
    return info


def op_resolve(args):
    return {"path": _path(args["path"])}


def op_mkdir(args):
    path = _path(args["path"])
    os.makedirs(path, exist_ok=True)
    return {"path": path}


def op_move(args):
    source, dest = _path(args["source"]), _path(args["destination"])
    if os.path.lexists(dest):
        raise FileExistsError(f"destination exists: {dest}")
    shutil.move(source, dest)
    return {"source": source, "destination": dest}


def op_edit(args):
    path = _path(args["path"])
    old, new = args["old"], args["new"]
    expected = int(args.get("expected", 1))
    if not old:
        raise ValueError("old_string must not be empty")
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    count = text.count(old)
    if count != expected:
        raise ValueError(f"expected {expected} occurrence(s) of old_string, found {count}; nothing changed")
    _atomic_write(path, [text.replace(old, new).encode("utf-8")])
    return {"path": path, "replacements": count}


def op_search(args):
    root = _path(args["path"])
    pattern = args["pattern"]
    flags = re.IGNORECASE if args.get("ignore_case", True) else 0
    regex = re.compile(re.escape(pattern) if args.get("literal", True) else pattern, flags)
    search_type = args.get("search_type", "files")
    if search_type not in ("files", "content"):
        raise ValueError("search_type must be files or content")
    content = search_type == "content"
    file_glob = args.get("file_pattern")
    limit = int(args.get("max_results", 1000))
    if not 1 <= limit <= 100_000:
        raise ValueError("max_results must be between 1 and 100000")
    count, skipped = 0, 0

    def onerror(exc):
        nonlocal skipped
        if exc.filename == root:
            raise exc
        skipped += 1

    def emit(record):
        sys.stdout.write(json.dumps(record) + "\n")
        sys.stdout.flush()

    for directory, dirs, files in os.walk(root, onerror=onerror):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "node_modules", "__pycache__"))
        names = sorted(files) if content else sorted(files + dirs)
        for name in names:
            if count >= limit:
                emit({"done": True, "count": count, "limited": True, "skipped": skipped})
                return None
            full = os.path.join(directory, name)
            if file_glob and not fnmatch.fnmatch(name, file_glob):
                continue
            if not content:
                if regex.search(name):
                    count += 1
                    emit({"path": full})
                continue
            try:
                if not stat.S_ISREG(os.stat(full).st_mode):
                    continue
                fd = os.open(full, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
                with os.fdopen(fd, "rb") as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or b"\0" in f.read(SNIFF_BYTES):
                        continue
                    f.seek(0)
                    number = 0
                    while raw := f.readline((1 << 20) + 1):
                        if len(raw) > 1 << 20:
                            skipped += 1
                            break
                        number += 1
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if regex.search(line):
                            count += 1
                            emit({"path": full, "line": number, "text": line[:500], "text_truncated": len(line) > 500})
                            if count >= limit:
                                emit({"done": True, "count": count, "limited": True, "skipped": skipped})
                                return None
            except OSError:
                skipped += 1
    emit({"done": True, "count": count, "limited": False, "skipped": skipped})
    return None


def op_url(args):
    import ssl
    import urllib.error
    import urllib.parse
    import urllib.request

    url = args.get("url")
    if not isinstance(url, str):
        return {"error": "invalid_url"}
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"error": "unsupported_scheme"}
    limit = max(1, int(args.get("max_bytes", 8 << 20)))
    timeout = max(1.0, min(float(args.get("timeout_seconds", 30.0)), 60.0))
    max_redirects = max(0, min(int(args.get("max_redirects", 5)), 10))

    class LimitedRedirect(urllib.request.HTTPRedirectHandler):
        def __init__(self):
            super().__init__()
            self.count = 0

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = urllib.parse.urlsplit(newurl)
            if target.scheme not in ("http", "https"):
                raise urllib.error.HTTPError(newurl, code, "redirect scheme", headers, fp)
            self.count += 1
            if self.count > max_redirects:
                raise urllib.error.HTTPError(newurl, code, "too many redirects", headers, fp)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(
        LimitedRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    request = urllib.request.Request(url, headers={"User-Agent": "rdr-url/1"})
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return {"error": "http_status", "status": int(exc.code)}
    except Exception:
        return {"error": "fetch_failed"}

    try:
        fd, path = tempfile.mkstemp(prefix="rdr-url-")
    except OSError:
        response.close()
        return {"error": "fetch_failed"}
    try:
        with response, os.fdopen(fd, "wb") as out:
            header = response.headers.get("Content-Type")
            content_type = response.headers.get_content_type() if header else "application/octet-stream"
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    os.unlink(path)
                    return {"error": "limit", "limit": limit}
                out.write(chunk)
        return {"path": path, "size": total, "content_type": content_type,
                "status": int(getattr(response, "status", 200))}
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        return {"error": "fetch_failed"}


OPS = {
    "read": op_read,
    "append": op_append,
    "list": op_list,
    "info": op_info,
    "mkdir": op_mkdir,
    "resolve": op_resolve,
    "move": op_move,
    "edit": op_edit,
    "search": op_search,
    "url": op_url,
}


def main():
    args = json.loads(sys.argv[1] if len(sys.argv) > 1 else os.environ["RDR_FS_ARGS"])
    try:
        result = OPS[args["op"]](args)
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": f"{type(exc).__name__}: {exc}"}) + "\n")
        sys.exit(2)
    if result is not None:
        sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
