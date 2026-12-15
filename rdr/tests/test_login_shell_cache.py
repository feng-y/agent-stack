"""Login-environment cache keeps exported profile variables and is on by default."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from rdr import process
from rdr.execution import ExecHandle, run_exec
from rdr.history import read_history


class Sender:
    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.stdout = b""

    async def send(self, header: dict, payload: bytes = b"") -> None:
        self.frames.append(header)
        if header.get("type") == "exec.stdout":
            self.stdout += payload


class LoginShellCacheTest(unittest.IsolatedAsyncioTestCase):
    def use_profile(self, profile: str, *, cache: bool = True) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        (home / ".profile").write_text(profile)
        previous_home = os.environ.get("HOME")
        previous_flag = os.environ.get("RDR_LOGIN_SHELL_CACHE")

        def restore() -> None:
            if previous_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = previous_home
            if previous_flag is None:
                os.environ.pop("RDR_LOGIN_SHELL_CACHE", None)
            else:
                os.environ["RDR_LOGIN_SHELL_CACHE"] = previous_flag
            process._LOGIN_ENV = None
            process._LOGIN_ENV_FAILED = False

        self.addCleanup(restore)
        os.environ["HOME"] = str(home)
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1" if cache else "0"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        return home

    async def output(self, command: str, **kwargs) -> bytes:
        proc = await process.spawn_shell(command, stdout=asyncio.subprocess.PIPE, **kwargs)
        out, _ = await proc.communicate()
        return out

    async def test_cached_login_env_preserves_exported_profile_variables(self) -> None:
        home = self.use_profile("")
        profile_bin = home / "bin"
        profile_bin.mkdir()
        probe = profile_bin / "rdr-login-probe"
        probe.write_text("#!/bin/sh\nprintf probe-ok\n")
        probe.chmod(0o755)
        (home / ".profile").write_text(
            "export RDR_LOGIN_CACHE_TEST=from-profile\n"
            f'export PATH="{profile_bin}:$PATH"\n'
        )

        self.assertEqual(await self.output('printf %s "$RDR_LOGIN_CACHE_TEST"'), b"from-profile")
        self.assertEqual(await self.output("rdr-login-probe"), b"probe-ok")

    async def test_concurrent_first_initialization_shares_profile_env(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        original = process._probe_login_env
        probes = 0

        async def counted():
            nonlocal probes
            probes += 1
            return await original()

        process._probe_login_env = counted
        self.addCleanup(setattr, process, "_probe_login_env", original)
        command = 'printf %s "$RDR_LOGIN_CACHE_TEST"'
        first, second = await asyncio.gather(
            process.spawn_shell(command, stdout=asyncio.subprocess.PIPE),
            process.spawn_shell(command, stdout=asyncio.subprocess.PIPE),
        )
        outs = [await proc.communicate() for proc in (first, second)]
        self.assertEqual([out for out, _ in outs], [b"from-profile", b"from-profile"])
        self.assertLessEqual(probes, 2)

    async def test_warm_login_env_probes_once_and_respects_opt_out(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        original = process._probe_login_env
        probes = 0

        async def counted():
            nonlocal probes
            probes += 1
            return await original()

        process._probe_login_env = counted
        self.addCleanup(setattr, process, "_probe_login_env", original)
        await process.warm_login_env()
        await process.warm_login_env()
        self.assertEqual(probes, 1)
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "0"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        await process.warm_login_env()
        self.assertEqual(probes, 1)

    async def test_call_env_overrides_cached_profile_env(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        command = 'printf %s "$RDR_LOGIN_CACHE_TEST"'
        self.assertEqual(
            await self.output(command, env={"RDR_LOGIN_CACHE_TEST": "from-call"}), b"from-call"
        )
        self.assertEqual(await self.output(command), b"from-profile")

    async def test_exec_keeps_cached_profile_env_and_call_overrides(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        sender = Sender()
        handle = ExecHandle("cache-exec", asyncio.current_task())
        await run_exec(
            handle, sender,
            command='printf %s "$RDR_LOGIN_CACHE_TEST:$RDR_CALL"',
            cwd=None, env={"RDR_CALL": "call"}, timeout=10,
        )
        self.assertEqual(sender.stdout, b"from-profile:call")
        self.assertEqual(sender.frames[-1]["type"], "exec.exit")
        self.assertEqual(sender.frames[-1]["exit_code"], 0)

    async def test_probe_failure_falls_back_with_call_env(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")

        async def fail():
            return None

        original = process._probe_login_env
        process._probe_login_env = fail
        self.addCleanup(setattr, process, "_probe_login_env", original)
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertEqual(
            await self.output('printf %s "${RDR_CALL:-missing}"', env={"RDR_CALL": "call"}),
            b"call",
        )

    async def test_start_process_keeps_cached_profile_env_and_call_env(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        handle = process.ProcessHandle(
            "cache-proc", "epoch-1",
            {"command": 'printf %s "$RDR_LOGIN_CACHE_TEST:$RDR_CALL"',
             "env": {"RDR_CALL": "call"}},
            history_limit=4096,
        )
        await handle.start()
        await asyncio.wait_for(handle.done.wait(), 10)
        meta, data = await read_history(handle.streams["stdout"], 0, 4096, 0)
        self.assertEqual(data, b"from-profile:call")
        self.assertTrue(meta["eof"])

    async def test_default_is_fresh_login_shell_and_cache_is_opt_in(self) -> None:
        self.use_profile("RDR_NOT_EXPORTED=local-only\n")
        os.environ.pop("RDR_LOGIN_SHELL_CACHE", None)
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertFalse(process.login_shell_cache_enabled())
        self.assertEqual(
            await self.output('printf %s "${RDR_NOT_EXPORTED:-missing}"'), b"local-only"
        )
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertTrue(process.login_shell_cache_enabled())
        self.assertEqual(
            await self.output('printf %s "${RDR_NOT_EXPORTED:-missing}"'), b"missing"
        )

    async def test_default_keeps_profile_function_and_dynamic_export(self) -> None:
        home = self.use_profile("")
        (home / ".profile").write_text(
            "rdr_profile_fn() { printf function-ok; }\n"
            "export RDR_DYNAMIC=from-profile\n"
        )
        os.environ.pop("RDR_LOGIN_SHELL_CACHE", None)
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertEqual((await self.output("type -t rdr_profile_fn")).strip(), b"function")
        self.assertEqual(await self.output('printf %s "$RDR_DYNAMIC"'), b"from-profile")
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertNotEqual((await self.output("type -t rdr_profile_fn")).strip(), b"function")
        self.assertEqual(await self.output('printf %s "$RDR_DYNAMIC"'), b"from-profile")

    async def test_warm_login_env_is_opt_in(self) -> None:
        self.use_profile("export RDR_LOGIN_CACHE_TEST=from-profile\n")
        os.environ.pop("RDR_LOGIN_SHELL_CACHE", None)
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        original = process._probe_login_env
        probes = 0

        async def counted():
            nonlocal probes
            probes += 1
            return await original()

        process._probe_login_env = counted
        self.addCleanup(setattr, process, "_probe_login_env", original)
        await process.warm_login_env()
        self.assertEqual(probes, 0)
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        await process.warm_login_env()
        await process.warm_login_env()
        self.assertEqual(probes, 1)

    async def test_cache_does_not_keep_unexported_profile_variables(self) -> None:
        self.use_profile("RDR_NOT_EXPORTED=local-only\n", cache=False)
        command = 'printf %s "${RDR_NOT_EXPORTED:-missing}"'
        self.assertEqual(await self.output(command), b"local-only")
        os.environ["RDR_LOGIN_SHELL_CACHE"] = "1"
        process._LOGIN_ENV = None
        process._LOGIN_ENV_FAILED = False
        self.assertEqual(await self.output(command), b"missing")


if __name__ == "__main__":
    unittest.main()
