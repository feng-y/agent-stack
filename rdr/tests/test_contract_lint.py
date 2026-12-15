"""The contract lint passes the real sources and rejects the known regressions."""

from __future__ import annotations

import unittest
from pathlib import Path

from rdr.contract_lint import lint_process, lint_sources

ROOT = Path(__file__).resolve().parents[1]
GOOD_MCP = (ROOT / "src" / "rdr" / "mcp_tools.py").read_text(encoding="utf-8")
GOOD_PROCESS = (ROOT / "src" / "rdr" / "process.py").read_text(encoding="utf-8")
GOOD_FS = (ROOT / "src" / "rdr" / "fs_helper.py").read_text(encoding="utf-8")

GOOD_POLICY = """
def login_shell_cache_enabled():
    return os.environ.get("RDR_LOGIN_SHELL_CACHE") == "1"
async def spawn_shell(command, **kwargs):
    if login_shell_cache_enabled():
        pass
"""


class ContractLintTest(unittest.TestCase):
    def test_current_sources_pass(self) -> None:
        self.assertEqual(lint_sources(GOOD_MCP, GOOD_PROCESS, GOOD_FS), [])

    def test_gateway_http_client_for_url_reads_is_rejected(self) -> None:
        errors = lint_sources("import httpx\n", GOOD_PROCESS, GOOD_FS)
        self.assertTrue(any("Gateway HTTP client" in error for error in errors), errors)

    def test_missing_device_url_helper_is_rejected(self) -> None:
        errors = lint_sources(GOOD_MCP, GOOD_PROCESS, "OPS = {}\n")
        self.assertTrue(any("OPS must map 'url'" in error for error in errors), errors)

    def test_decoded_line_offsets_and_whole_window_eof_are_rejected(self) -> None:
        bad = """
async def read_process_output():
    if line_mode:
        page = _text(meta, data)
        lines = page["text"].splitlines(keepends=True)
        body = "".join(lines).encode("utf-8")
    return {"mode": "lines", "eof": meta["eof"], "next": len(body)}
"""
        errors = lint_sources(bad, GOOD_PROCESS)
        self.assertTrue(any("raw bytes" in error for error in errors), errors)
        self.assertTrue(any("re-encode" in error for error in errors), errors)
        self.assertTrue(any("gated by next >= latest" in error for error in errors), errors)

    def test_whole_page_search_cursor_and_finished_are_rejected(self) -> None:
        bad = """
async def get_more_search_results():
    return {"next_offset": offset + 1, "next_cursor": position, "finished": finished}
"""
        errors = lint_sources(bad, GOOD_PROCESS)
        self.assertTrue(any("next_cursor=None" in error for error in errors), errors)
        self.assertTrue(any("unreturned results" in error for error in errors), errors)

    def test_default_on_login_cache_is_rejected(self) -> None:
        bad = """
def login_shell_cache_enabled():
    return os.environ.get("RDR_LOGIN_SHELL_CACHE", "1") != "0"
async def spawn_shell(command, **kwargs):
    if login_shell_cache_enabled():
        pass
"""
        errors = lint_process(bad)
        self.assertTrue(any("explicit == '1' opt-in" in error for error in errors), errors)

    def test_spawn_shell_must_use_the_policy_helper(self) -> None:
        bad = """
def login_shell_cache_enabled():
    return os.environ.get("RDR_LOGIN_SHELL_CACHE") == "1"
async def spawn_shell(command, **kwargs):
    pass
"""
        errors = lint_process(bad)
        self.assertTrue(any("login_shell_cache_enabled()" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
