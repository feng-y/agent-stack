"""Mechanical AST checks for the RDR pagination and shell-default contracts.

These rules lock the specific regressions release review found. They only
check structure that is unambiguous in the AST; they do not guess behavior
from variable names, formatting or fragile text patterns. The semantic
evidence stays in the focused regression tests.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any


def _function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _dict_value(node: ast.AST, key: str) -> ast.AST | None:
    if not isinstance(node, ast.Dict):
        return None
    for item_key, value in zip(node.keys, node.values):
        if isinstance(item_key, ast.Constant) and item_key.value == key:
            return value
    return None


def _constant(node: ast.AST | None, value: Any) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _contains(node: ast.AST, kinds: type | tuple[type, ...]) -> bool:
    return any(isinstance(item, kinds) for item in ast.walk(node))


def lint_mcp_tools(source: str) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"mcp_tools.py: syntax error: {exc}"]

    reader = _function(tree, "read_process_output")
    if reader is None:
        errors.append("read_process_output: function not found")
    else:
        for node in ast.walk(reader):
            if not (isinstance(node, ast.If) and isinstance(node.test, ast.Name)
                    and node.test.id == "line_mode"):
                continue
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and _call_name(inner.func) == "_text":
                    errors.append(
                        "read_process_output: line mode must split raw bytes, not call _text"
                    )
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "encode"):
                    errors.append(
                        "read_process_output: line mode must not re-encode text for offsets"
                    )
        for node in ast.walk(reader):
            if not isinstance(node, ast.Return):
                continue
            if not _constant(_dict_value(node.value, "mode"), "lines"):
                continue
            eof = _dict_value(node.value, "eof")
            if eof is None or not _contains(eof, ast.Compare):
                errors.append(
                    "read_process_output: line eof must be gated by next >= latest"
                )

    search = _function(tree, "get_more_search_results")
    if search is None:
        errors.append("get_more_search_results: function not found")
    else:
        for node in ast.walk(search):
            if not isinstance(node, ast.Return):
                continue
            if _dict_value(node.value, "next_offset") is None:
                continue
            cursor = _dict_value(node.value, "next_cursor")
            if not _constant(cursor, None):
                errors.append(
                    "get_more_search_results: result mode must return next_cursor=None"
                )
            finished = _dict_value(node.value, "finished")
            if finished is None or not _contains(
                    finished, (ast.BoolOp, ast.Compare, ast.UnaryOp)):
                errors.append(
                    "get_more_search_results: finished must account for unreturned results"
                )
    return errors


def _explicit_opt_in(value: ast.AST) -> bool:
    if not (isinstance(value, ast.Compare) and len(value.ops) == 1
            and isinstance(value.ops[0], ast.Eq)
            and _constant(value.comparators[0], "1")):
        return False
    left = value.left
    if not isinstance(left, ast.Call) or len(left.args) != 1 or left.keywords:
        return False
    func = left.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "getenv" and isinstance(func.value, ast.Name) and func.value.id == "os":
        return True
    return (func.attr == "get" and isinstance(func.value, ast.Attribute)
            and func.value.attr == "environ" and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "os")


def lint_process(source: str) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"process.py: syntax error: {exc}"]

    policy = _function(tree, "login_shell_cache_enabled")
    if policy is None:
        errors.append("login_shell_cache_enabled: function not found")
    else:
        returns = [node for node in ast.walk(policy) if isinstance(node, ast.Return)]
        if len(returns) != 1 or not _explicit_opt_in(returns[0].value):
            errors.append(
                "login_shell_cache_enabled: cache must be an explicit == '1' opt-in with no default"
            )

    spawn = _function(tree, "spawn_shell")
    if spawn is None:
        errors.append("spawn_shell: function not found")
    elif not any(
            isinstance(node, ast.Call) and _call_name(node.func) == "login_shell_cache_enabled"
            for node in ast.walk(spawn)):
        errors.append("spawn_shell: must call login_shell_cache_enabled()")
    return errors


def lint_url_native(mcp_tools: str, fs_helper: str) -> list[str]:
    """URL reads must run in the device helper, not in a Gateway HTTP client."""
    errors: list[str] = []
    try:
        tools_tree = ast.parse(mcp_tools)
        fs_tree = ast.parse(fs_helper)
    except SyntaxError as exc:
        return [f"url source: syntax error: {exc}"]
    forbidden = ("httpx", "requests", "urllib3", "aiohttp")
    for node in ast.walk(tools_tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            if name in forbidden or name.startswith("urllib.request"):
                errors.append(
                    "mcp_tools.py: URL reads must use the device helper, not a Gateway HTTP client"
                )
    ops = None
    for node in ast.walk(fs_tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "OPS" and isinstance(node.value, ast.Dict):
                ops = node.value
    has_url = bool(
        ops is not None and any(
            isinstance(key, ast.Constant) and key.value == "url"
            and isinstance(value, ast.Name) and value.id == "op_url"
            for key, value in zip(ops.keys, ops.values)
        )
    )
    if not has_url:
        errors.append("fs_helper.py: OPS must map 'url' to op_url")
    if _function(fs_tree, "op_url") is None:
        errors.append("fs_helper.py: op_url is missing")
    return errors


def lint_sources(mcp_tools: str, process: str, fs_helper: str | None = None) -> list[str]:
    errors = [*lint_mcp_tools(mcp_tools), *lint_process(process)]
    if fs_helper is not None:
        errors.extend(lint_url_native(mcp_tools, fs_helper))
    return errors


def main(root: Path) -> int:
    source_dir = root / "src" / "rdr"
    errors = lint_sources(
        (source_dir / "mcp_tools.py").read_text(encoding="utf-8"),
        (source_dir / "process.py").read_text(encoding="utf-8"),
        (source_dir / "fs_helper.py").read_text(encoding="utf-8"),
    )
    if errors:
        for error in errors:
            print(f"RDR contract lint: {error}")
        return 1
    print("RDR contract lint: ok")
    return 0
