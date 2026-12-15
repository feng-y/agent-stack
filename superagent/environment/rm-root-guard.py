#!/usr/bin/env python3
"""Protect directory roots. Never execute or approve the requested Bash command."""
import json
import os
import re
import shlex
import sys

RM = {"rm", "rmdir"}
FLAGS = set("firdRvI")
LONG = {"--force", "--recursive", "--verbose", "--dir", "--interactive",
        "--interactive=never", "--interactive=once", "--interactive=always",
        "--preserve-root", "--preserve-root=all", "--no-preserve-root",
        "--one-file-system", "--ignore-fail-on-non-empty"}


def commands(text):
    lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace = " \t\r"
    lex.wordchars += "$"
    words = []
    for word in lex:
        if word and all(c in ";&|()\n" for c in word):
            if words:
                yield words
                words = []
        else:
            words.append(word)
    if words:
        yield words


def arguments(words):
    """Ignore redirect destinations, not the actual rm operands."""
    i = 0
    result = []
    while i < len(words):
        w = words[i]
        if w and all(c in "<>&" for c in w) and ("<" in w or ">" in w):
            if result and result[-1].isdigit():
                result.pop()
            i += 2
        else:
            result.append(w)
            i += 1
    return result


def path_of(raw, cwd, home):
    for k, v in (("HOME", home), ("PWD", cwd)):
        for prefix in ("$" + k, "${" + k + "}"):
            if raw == prefix or raw.startswith(prefix + "/"):
                if not v:
                    return None
                raw = v + raw[len(prefix):]
                break
    if raw == "~" or raw.startswith("~/"):
        raw = home + raw[1:]
    if any(c in raw for c in "$`{}") or raw.startswith("~"):
        return None
    if os.path.isabs(raw):
        return raw
    return os.path.join(cwd, raw) if cwd else None


def project_root(cwd):
    p = cwd
    while p:
        if os.path.lexists(os.path.join(p, ".git")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def linked_worktree_root(path):
    """Recognize an actual linked Git worktree, not a primary checkout."""
    marker = os.path.join(path, ".git")
    if not os.path.isfile(marker) or os.path.islink(marker):
        return False
    try:
        def read(p):
            with open(p, encoding="utf-8") as f:
                return f.read(4096).strip()
        pointer = read(marker)
        if not pointer.startswith("gitdir: "):
            return False
        admin = os.path.realpath(os.path.join(path, pointer[8:]))
        common = os.path.realpath(os.path.join(admin, read(os.path.join(admin, "commondir"))))
        back = os.path.realpath(os.path.join(admin, read(os.path.join(admin, "gitdir"))))
        return (os.path.dirname(admin) == os.path.join(common, "worktrees")
                and back == os.path.realpath(marker))
    except (OSError, ValueError, UnicodeError):
        return False


def protected(path, cwd, home):
    # Unlinking a symlink is not removing the directory it points at.
    if os.path.islink(path) and not path.endswith("/"):
        return False
    p = os.path.realpath(path)
    # Protect real roots even if a temporary or worktree path points at them.
    if (p == "/" or (os.path.dirname(p) == "/" and os.path.isdir(p))
            or (home and (p == home or home.startswith(p.rstrip("/") + "/")))):
        return True
    tmp_roots = {os.path.realpath("/tmp"), os.path.realpath("/var/tmp")}
    if p in tmp_roots:
        return True
    # Existing linked worktrees are disposable checkouts, not primary roots.
    # Worktree removal remains subject to normal Runtime and Git checks.
    if linked_worktree_root(p):
        return False
    if os.path.lexists(os.path.join(p, ".git")):
        return True
    # Temporary subdirectories may be cleaned, including the current scratch cwd.
    if any(p.startswith(t.rstrip("/") + "/") for t in tmp_roots):
        return False
    return any(r and (r == p or r.startswith(p.rstrip("/") + "/"))
               for r in (cwd, project_root(cwd)))


def target(raw, cwd, home):
    p = path_of(raw, cwd, home)
    if p is None:
        return "ask"
    wild = [p.index(c) for c in "*?[" if c in p]
    if wild:
        pos = min(wild)
        prefix = p[:pos]
        base = prefix if prefix.endswith("/") else os.path.dirname(prefix)
        if protected(base or "/", cwd, home):
            # A wildcard selecting all contents of a protected root is blocked.
            # Other unresolved root-level patterns need a normal review.
            return "deny" if p[pos:] in ("*", ".*", "**", "**/*") else "ask"
        return None
    return "deny" if protected(p, cwd, home) else None



# A bounded lexical analysis for ordinary scratch cleanup. This is not a
# shell interpreter: preserve the original review decision on unknown syntax.
# Only simple, unconditional literal assignments and an immediate successful
# cd && command edge can supply additional path evidence.
_SIMPLE_WORD = re.compile(r"""(?:[^\s;&|()<>'"\\\x60#]+|'[^']*'|"(?:[^"\\]|\\.)*")+""")
_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)")
_LITERAL = re.compile(r"/[A-Za-z0-9_./+@%=-]*")
_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))(/[A-Za-z0-9_./+@%=-]*)?")
_CONTROL = {"if", "then", "elif", "else", "fi", "for", "while", "until",
            "do", "done", "case", "esac", "function", "select", "coproc",
            "{", "}", "!", "[[", "]]"}
_RESERVED = {"HOME", "PWD", "OLDPWD", "PATH", "CDPATH", "IFS", "ENV",
             "BASH_ENV", "SHELLOPTS", "BASHOPTS", "GLOBIGNORE"}
# These ordinary commands do not assign variables or change the parent cwd.
# Unknown commands, builtins that can assign, and compound syntax invalidate
# our extra evidence. Native tool permission checks remain in place.
_CONTEXT_STABLE = {"ls", "head", "tail", "mkdir", "chmod", "ln", "touch",
                   "stat", "cat", "test", "true", "false", "sleep", "pwd"}


def simple_groups(text):
    groups, raw, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c in " \t\r":
            i += 1
            continue
        if c in ";\n|&":
            sep = text[i:i+2] if text[i:i+2] in ("&&", "||") else c
            if sep == "&" or (not raw and sep not in (";", "\n")):
                return None
            if raw:
                groups.append((raw, sep))
                raw = []
            i += len(sep)
            continue
        if c in "<>":
            m = re.match(r"[<>]+", text[i:])
            raw.append(m.group())
            i += len(m.group())
            continue
        m = _SIMPLE_WORD.match(text, i)
        if not m:
            return None
        raw.append(m.group())
        i = m.end()
    if raw:
        groups.append((raw, ""))
    decoded = []
    for raw, sep in groups:
        ws = []
        for w in raw:
            parts = shlex.split(w, comments=False)
            if len(parts) != 1:
                return None
            ws.append(parts[0])
        if ws[0] in _CONTROL:
            return None
        decoded.append((raw, ws, sep))
    # Refuse additional inference when the existing scanner and our restricted
    # lexer disagree on the actual command boundaries or words.
    if [ws for _, ws, _ in decoded] != list(commands(text)):
        return None
    return decoded


def literal_path(raw, known):
    # Single quotes may enclose a fixed literal but never expand a variable.
    single = len(raw) >= 2 and raw[0] == raw[-1] == "'"
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
    if _LITERAL.fullmatch(raw):
        return raw
    m = None if single else _REFERENCE.fullmatch(raw)
    if m:
        value = known.get(m[1] or m[2])
        if value is not None:
            return value + (m[3] or "")
    return None


def literal_contexts(text):
    """Additional evidence indexed by the original command group."""
    try:
        groups = simple_groups(text)
    except (ValueError, OSError):
        return {}
    if groups is None:
        return {}
    known, result = {}, {}
    previous, success_cwd = "", None
    uncertain = False
    # Do not infer across unsupported control flow or substitutions.
    if "$(" in text or "\x60" in text:
        return {}
    for i, (raw, ws, following) in enumerate(groups):
        immediate_cwd, success_cwd = success_cwd, None
        if uncertain:
            continue
        if previous in ("|", "||") or following in ("|", "||"):
            known.clear()
        assignments = [_ASSIGN.fullmatch(w) for w in raw]
        if all(assignments):
            # A conditional or piped assignment cannot establish a binding.
            for m in assignments:
                known.pop(m[1], None)
            if previous in ("", ";", "\n") and following in ("", ";", "\n"):
                for m in assignments:
                    if m[1] in _RESERVED:
                        known.clear()
                        uncertain = True
                        break
                    value = literal_path(m[2], {})
                    if value is not None:
                        known[m[1]] = value
        elif ws[0] == "cd" and len(ws) == 2:
            dest = literal_path(raw[1], known)
            # On this immediate && edge the cd must have succeeded. Do not
            # infer through ;, ||, pipelines, or a conditional prefix.
            if previous in ("", ";", "\n") and following == "&&" and dest and os.path.isdir(dest):
                success_cwd = os.path.realpath(dest)
        elif os.path.basename(ws[0]) in RM:
            # No redirects, env prefixes, or wrapper commands in this group.
            if not any(w and all(c in "<>&" for c in w) for w in ws[1:]):
                resolved = [ws[0]] + [literal_path(w, known) or v
                                      for w, v in zip(raw[1:], ws[1:])]
                result[i] = (resolved, immediate_cwd)
        elif ws[0] in _CONTEXT_STABLE:
            # A successful linear && chain retains the same parent cwd.
            if immediate_cwd and previous == following == "&&":
                success_cwd = immediate_cwd
        else:
            # Unsupported commands can change shell bindings/options (e.g.
            # readonly, source, eval). Do not establish a new proof afterward.
            known.clear()
            uncertain = True
        previous = following
    return result


def inspect(text, cwd, home, depth=0):
    if not re.search(r"(?<![\w.-])(?:rm|rmdir)(?![\w.-])", text):
        return None
    if depth > 2:
        return "ask"
    ask = False
    initial_cwd = cwd
    contexts = literal_contexts(text)
    try:
        for index, ws in enumerate(commands(text)):
            ws = arguments(ws)
            while ws and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", ws[0])
                          or ws[0] in ("then", "do", "else", "if", "!")):
                ws = ws[1:]
            if not ws:
                continue
            name = os.path.basename(ws[0])
            if name == "cd":
                # The command has not run. Its actual cwd is not established
                # merely by the presence of a directory on disk.
                cwd = None
                continue
            if name in ("bash", "sh", "zsh", "dash") and "-c" in ws:
                i = ws.index("-c")
                if i + 1 < len(ws):
                    result = inspect(ws[i + 1], cwd, home, depth + 1)
                    if result == "deny":
                        return result
                    ask |= result == "ask"
                continue
            if name in ("command", "exec", "sudo", "env", "xargs", "time", "nohup"):
                if any(os.path.basename(w) in RM for w in ws[1:]):
                    ask = True
                continue
            if name not in RM:
                continue
            evidence = contexts.get(index)
            effective_cwd = cwd
            if evidence is not None:
                ws, proven_cwd = evidence
                effective_cwd = proven_cwd or cwd
            # Fixed temporary basenames with the numeric shell PID suffix
            # are safe for ordinary unlink, not recursive deletion or rmdir.
            # Leave other unresolved shell expansions subject to review.
            pid_tmp_unlink = name == "rm" and all(
                not w.startswith("-") or w in ("--", "--force", "--verbose")
                or (not w.startswith("--") and set(w[1:]) <= set("fv"))
                for w in ws[1:]
            )
            end = False
            for w in ws[1:]:
                if not end and w == "--":
                    end = True
                    continue
                if not end and w.startswith("-"):
                    if w not in LONG and (w.startswith("--") or not set(w[1:]) <= FLAGS):
                        ask = True
                    continue
                if pid_tmp_unlink and re.fullmatch(r"/(?:var/)?tmp/[A-Za-z0-9_.-]+\.\$\$", w):
                    continue
                result = target(w, effective_cwd, home)
                # Preserve the original work/repository-root boundary even
                # after a cd, including when its result is unknown.
                absolute = path_of(w, effective_cwd, home)
                if absolute is not None and initial_cwd and initial_cwd != effective_cwd:
                    original = target(absolute, initial_cwd, home)
                    if original == "deny":
                        return original
                    ask |= original == "ask"
                if result == "deny":
                    return result
                ask |= result == "ask"
    except (ValueError, OSError):
        return "ask"
    return "ask" if ask else None


def main():
    try:
        p = json.load(sys.stdin)
        if p.get("tool_name") != "Bash":
            return
        cwd = p.get("cwd")
        cwd = os.path.realpath(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None
        result = inspect((p.get("tool_input") or {}).get("command", ""), cwd,
                         os.path.realpath(os.path.expanduser("~")))
    except Exception:
        result = "ask"
    if result:
        reason = ("Root-directory deletion is protected." if result == "deny"
                  else "rm target cannot be determined statically; review normally.")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": result,
            "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
