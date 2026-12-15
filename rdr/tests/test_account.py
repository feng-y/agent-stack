from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import test_gateway
from rdr.client import RDRClient
from rdr.oidc import CONNECT_SCOPE, DEVICE_GRANT, ENROLL_SCOPE
from test_gateway import AUDIENCE, ClientSession, GatewayFixture, Issuer

CLIENT_ID = "rdr-public-device-client"
WEB_CLIENT_ID = "chatgpt-web-client"  # a second, pre-registered authorization-code client
ALICE, BOB, UNKNOWN = "person-a", "person-b", "person-c"
SCOPES = f"{CONNECT_SCOPE} {ENROLL_SCOPE} rdr:device:*"


class AccountIssuer(Issuer):
    """Signed access tokens and a device grant for loopback tests."""

    def __init__(self) -> None:
        self.grants = {}
        self.refreshes = {}
        self.forms = []
        super().__init__()

    def metadata(self) -> dict:
        return {"device_authorization_endpoint": self.url + "/device",
                "token_endpoint": self.url + "/token"}

    def user_token(self, subject: str, scope: str = SCOPES, **claims) -> str:
        additional = {"client_id": CLIENT_ID, "sub": subject, "email": "shared@example.test", **claims}
        return self.token(scope, typ=additional.pop("typ", "at+jwt"), **additional)

    def post(self, path: str, form: dict) -> tuple[int, dict]:
        self.forms.append(form)
        if form.get("client_id") != CLIENT_ID:
            return 400, {"error": "invalid_client"}
        if path == "/device":
            code = secrets.token_urlsafe(24)
            user_code = secrets.token_hex(4)
            self.grants[code] = {"user_code": user_code, "scope": form["scope"]}
            return 200, {"device_code": code, "user_code": user_code, "expires_in": 30, "interval": 1,
                         "verification_uri": self.url + "/confirm"}
        if path == "/token" and form.get("grant_type") == DEVICE_GRANT:
            grant = self.grants[form["device_code"]]
            if "subject" not in grant:
                return 400, {"error": "authorization_pending"}
            return 200, self._token_response(grant)
        if path == "/token" and form.get("grant_type") == "refresh_token":
            grant = self.refreshes.pop(form["refresh_token"], None)
            if grant is not None:
                return 200, self._token_response(grant)
        return 400, {"error": "invalid_grant"}

    def approve(self, code: str, subject: str) -> None:
        for grant in self.grants.values():
            if grant["user_code"] == code:
                grant["subject"] = subject
                return
        raise AssertionError("unknown user code")

    def _token_response(self, grant: dict) -> dict:
        refresh = secrets.token_urlsafe(24)
        self.refreshes[refresh] = grant
        return {"access_token": self.user_token(grant["subject"], grant["scope"]), "token_type": "Bearer",
                "refresh_token": refresh, "id_token": "ignore-id-token", "expires_in": 600}


@unittest.skipIf(ClientSession is None, "optional MCP dependency not installed")
class AccountGatewayTest(GatewayFixture):
    def new_issuer(self):
        return AccountIssuer()

    async def asyncSetUp(self) -> None:
        original = test_gateway.Issuer
        test_gateway.Issuer = self.new_issuer
        try:
            await super().asyncSetUp()
        finally:
            test_gateway.Issuer = original
        self.profile = self.dir / "profile" / "session.json"

    def account_subjects(self):
        return ALICE, BOB

    def start_gateway(self, agent_port: int = 0, http_port: int = 0, *options: str) -> tuple[int, str]:
        allowlist = [value for subject in self.account_subjects() for value in ("--account-subject", subject)]
        return super().start_gateway(
            agent_port, http_port,
            "--http-tls-cert", str(self.cert), "--http-tls-key", str(self.key),
            "--account-client-id", CLIENT_ID, "--account-client-id", WEB_CLIENT_ID, *allowlist, *options,
        )

    def cli_args(self, *args: str, profile: Path | None = None) -> list[str]:
        if os.environ.get("RDR_EXPECT_INSTALLED") == "1":
            rdr = [str(Path(sys.executable).with_name("rdr"))]
        else:
            rdr = [sys.executable, "-m", "rdr.cli"]
        return [*rdr, "account", "--profile", str(profile or self.profile), *args]

    async def cli(self, *args: str, profile: Path | None = None) -> subprocess.CompletedProcess:
        return await asyncio.to_thread(
            subprocess.run, self.cli_args(*args, profile=profile), env=self.env(),
            capture_output=True, timeout=30, text=True,
        )

    @property
    def gateway_url(self) -> str:
        return self.mcp_url.removesuffix("/mcp")

    async def login(self, subject: str, *, profile: Path | None = None, scope: str = SCOPES,
                    audience: str | None = AUDIENCE):
        audience_option = ("--audience", audience) if audience is not None else ()
        proc = await asyncio.create_subprocess_exec(
            *self.cli_args("login", "--issuer", self.issuer.url, "--gateway", self.gateway_url,
                           "--ca", str(self.cert), "--client-id", CLIENT_ID, *audience_option,
                           "--scope", scope, "--timeout", "40", profile=profile),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=self.env(),
        )
        try:
            prompt = (await asyncio.wait_for(proc.stderr.readline(), 10)).decode()
            verification = re.fullmatch(r"Open (\S+) and enter code ([^.]+)\.\n", prompt)
            self.assertIsNotNone(verification, prompt)
            await self.approve(verification[1], verification[2], subject)
            out, err = await asyncio.wait_for(proc.communicate(), 25)
            return proc.returncode, out.decode(), prompt + err.decode()
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def approve(self, verification_uri: str, code: str, subject: str) -> None:
        self.issuer.approve(code, subject)

    @asynccontextmanager
    async def account_session(self, token: str):
        import ssl

        import httpx
        from mcp.client.streamable_http import streamable_http_client

        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert)),
                                     headers={"Authorization": "Bearer " + token}) as http:
            async with streamable_http_client(self.mcp_url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session


class AccountLoginTest(AccountGatewayTest):
    async def test_device_login_list_refresh_logout(self) -> None:
        code, out, err = await self.login(ALICE)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["subject"], ALICE)
        record = json.loads(self.profile.read_text())
        self.assertEqual(self.profile.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.profile.parent.stat().st_mode & 0o777, 0o700)
        result = await self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"devices": []})
        self.assertEqual(self.issuer.forms[0]["audience"], AUDIENCE)
        record["expires_at"] = 0
        self.profile.write_text(json.dumps(record))
        gateway = self.procs["gateway"]
        gateway.kill()
        gateway.wait()
        self.assertEqual((await self.cli("status")).returncode, 1)
        self.start_gateway(self.agent_port, urlsplit(self.mcp_url).port)
        result = await self.cli("status")  # the rotated refresh token survived the Gateway outage
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["subject"], ALICE)
        self.assertNotEqual(json.loads(self.profile.read_text())["refresh_token"], record["refresh_token"])
        code, output, error = await self.login(UNKNOWN)
        self.assertEqual(code, 1, error)
        self.assertEqual(output, "")
        self.assertIn("401", error)
        self.assertEqual(json.loads(self.profile.read_text())["subject"], ALICE)
        self.assertEqual((await self.cli("logout")).returncode, 0)
        self.assertFalse(self.profile.exists())
        self.assertEqual((await self.cli("status")).returncode, 1)
        logs = out + err + "".join(p.read_text(errors="replace") for p in self.dir.glob("*.log"))
        for secret in (record["access_token"], record["refresh_token"], "ignore-id-token", *self.issuer.grants):
            self.assertNotIn(secret, logs)

    async def test_verified_subject_and_access_token_type(self) -> None:
        import ssl

        import httpx
        from cryptography.hazmat.primitives.asymmetric import rsa

        issuer = self.issuer
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert))) as http:
            # RFC 9728 discovery as an MCP client (ChatGPT) sees it: 401 challenge, then the PRM document.
            challenge = await http.post(self.mcp_url, json={})
            self.assertEqual(challenge.status_code, 401)
            metadata_url = re.search(r'resource_metadata="([^"]+)"', challenge.headers["www-authenticate"])[1]
            self.assertEqual(metadata_url, self.gateway_url + "/.well-known/oauth-protected-resource/mcp")
            metadata = (await http.get(metadata_url)).json()
            self.assertEqual(metadata["resource"], self.mcp_url)
            # The SDK turns the bare loopback issuer into ".../"; an Auth0 issuer already ends in "/".
            self.assertEqual(metadata["authorization_servers"], [issuer.url + "/"])
            self.assertEqual(metadata["scopes_supported"], [CONNECT_SCOPE])
            skewed = {"iat": int(time.time()) + 2}  # IdP clock ahead of the Gateway
            for subject, expected in ((ALICE, 200), (BOB, 200), (UNKNOWN, 401)):
                token = issuer.user_token(subject, **skewed)
                response = await http.get(self.gateway_url + "/account", headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(response.status_code, expected)
                if expected == 200:
                    self.assertEqual(response.json()["subject"], subject)
            web = issuer.user_token(ALICE, client_id=WEB_CLIENT_ID)
            response = await http.get(self.gateway_url + "/account", headers={"Authorization": f"Bearer {web}"})
            self.assertEqual((response.status_code, response.json()["subject"]), (200, ALICE))
            for token in (
                issuer.user_token(ALICE, typ="JWT"),
                # Auth0 native profile: typ=JWT and azp instead of client_id.
                issuer.user_token(ALICE, typ="JWT", client_id=None, azp=WEB_CLIENT_ID),
                # ID token: audience is the client, not the API.
                issuer.user_token(ALICE, typ="JWT", client_id=None, azp=WEB_CLIENT_ID, audience=WEB_CLIENT_ID),
                # M2M token of an allowed client.
                issuer.user_token(f"{WEB_CLIENT_ID}@clients", client_id=WEB_CLIENT_ID),
                issuer.user_token(ALICE, iss=issuer.url + "/"),
                issuer.user_token(ALICE, client_id="other-client"),
                issuer.user_token(ALICE, gty="client-credentials"),
                issuer.user_token(ALICE, preferred_username="service-account-client"),
                issuer.user_token(ALICE, iss="https://other-issuer.test/"),
                issuer.user_token(ALICE, audience="other-audience"),
                issuer.user_token(ALICE, ttl=-1),
                issuer.user_token(ALICE, key=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            ):
                response = await http.get(self.gateway_url + "/account", headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(response.status_code, 401)
            token = issuer.user_token(ALICE, scope="rdr:device:*")
            response = await http.get(self.gateway_url + "/account", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(response.status_code, 403)

    async def test_rejected_token_diagnostics_are_non_secret(self) -> None:
        import ssl

        import httpx

        tokens = {
            "opaque": "not-a-jwt",
            "native": self.issuer.user_token(ALICE, typ="JWT", client_id=None, azp=WEB_CLIENT_ID),
            "wrong-audience": self.issuer.user_token(ALICE, audience="other-audience"),
            "other-client": self.issuer.user_token(ALICE, client_id="other-client"),
            "list-client": self.issuer.user_token(ALICE, client_id=["not-a-string"]),
            "list-sub": self.issuer.user_token(ALICE, sub=["not-a-string"]),
        }
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert))) as http:
            for token in tokens.values():
                response = await http.get(self.gateway_url + "/account",
                                          headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(response.status_code, 401)
        log = (self.dir / "gateway.log").read_text(errors="replace")
        rejected = [line for line in log.splitlines()
                    if line.startswith("{") and '"event": "gateway.token_rejected"' in line]
        events = [json.loads(line) for line in rejected]
        self.assertTrue(any(event.get("segments") == 1 and event["reason"] == "DecodeError"
                            for event in events), events)
        self.assertTrue(any(event["reason"] == "account_profile_mismatch"
                            and event.get("header_typ") == "jwt" for event in events), events)
        self.assertTrue(any(event["reason"] == "InvalidAudienceError"
                            and event.get("aud_matches") is False for event in events), events)
        self.assertTrue(any(event["reason"] == "account_profile_mismatch"
                            and event.get("client_id_allowed") is False for event in events), events)
        self.assertTrue(any(event.get("has_sub") is False
                            and event["reason"] in ("invalid_subject", "InvalidSubjectError")
                            for event in events), events)
        self.assertFalse(any("detail" in event for event in events), events)
        for secret in (ALICE, BOB, CLIENT_ID, WEB_CLIENT_ID, *tokens.values()):
            self.assertNotIn(secret, "\n".join(rejected))

    async def test_tool_metadata_and_access_log(self) -> None:
        token = self.issuer.user_token(ALICE)
        async with self.account_session(token) as mcp:
            listed = (await mcp.list_tools()).tools
            by_name = {tool.name: tool for tool in listed}
            self.assertGreaterEqual(len(listed), 30)
            self.assertIn("list_devices", by_name)
            for tool in listed:
                self.assertEqual(tool.meta["securitySchemes"],
                                 [{"type": "oauth2", "scopes": [CONNECT_SCOPE]}], tool.name)
                self.assertIsNotNone(tool.annotations, tool.name)
            self.assertTrue(by_name["list_devices"].annotations.readOnlyHint)
            self.assertFalse(by_name["start_process"].annotations.readOnlyHint)
            self.assertTrue(by_name["start_process"].annotations.destructiveHint)
            self.assertTrue(by_name["start_process"].annotations.openWorldHint)
            self.assertFalse(by_name["read_file"].annotations.destructiveHint)
        log = (self.dir / "gateway.log").read_text(errors="replace")
        self.assertIn('"event": "gateway.http"', log)
        events = [json.loads(line) for line in log.splitlines()
                  if line.startswith("{") and '"event": "gateway.http"' in line]
        listing = next(event for event in events if event.get("rpc") == ["tools/list"])
        self.assertEqual((listing["status"], listing["rpc_state"]), (200, "body"))
        self.assertEqual(listing["tools_count"], len(listed))
        self.assertIsInstance(listing["request_id"], str)
        self.assertTrue(any(event.get("rpc") == ["initialize"] for event in events))
        self.assertNotIn(token, log)

    async def test_unauthenticated_request_still_logs_rpc_method(self) -> None:
        import ssl

        import httpx

        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert))) as http:
            response = await http.post(self.mcp_url, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "pre-auth-probe", "version": "1"}},
            })
            self.assertEqual(response.status_code, 401)
        log = (self.dir / "gateway.log").read_text(errors="replace")
        events = [json.loads(line) for line in log.splitlines()
                  if line.startswith("{") and '"event": "gateway.http"' in line]
        probe = next(event for event in events if event.get("rpc") == ["initialize"])
        self.assertEqual((probe["status"], probe["rpc_state"]), (401, "body"))


class TransportHostTest(AccountGatewayTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        port = int(urlsplit(self.mcp_url).port)
        self.stop("gateway")
        # Keep self.mcp_url on https://127.0.0.1:<port>/mcp; only the Host header is public.
        self.agent_port, _ = self.start_gateway(
            self.agent_port, port, "--public-url", "https://public.example/mcp"
        )

    async def test_public_host_origin_and_scope_are_enforced(self) -> None:
        import ssl

        import httpx

        token = self.issuer.user_token(ALICE)
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "host-test", "version": "1"}}}
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert)),
                                     trust_env=False) as http:
            async def post(body, extra):
                return await http.post(self.mcp_url, headers={**headers, **extra}, json=body)

            legal = await post(init, {"Host": "public.example", "Authorization": f"Bearer {token}"})
            self.assertEqual(legal.status_code, 200, legal.text)
            tools = await post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                               {"Host": "public.example", "Authorization": f"Bearer {token}"})
            self.assertEqual(tools.status_code, 200, tools.text)
            self.assertGreaterEqual(len(self._jsonrpc(tools)["result"]["tools"]), 34)

            evil_host = await post(init, {"Host": "evil.example", "Authorization": f"Bearer {token}"})
            self.assertEqual(evil_host.status_code, 421)
            evil_origin = await post(
                init,
                {"Host": "public.example", "Origin": "https://evil.example",
                 "Authorization": f"Bearer {token}"},
            )
            self.assertEqual(evil_origin.status_code, 403)
            public_origin = await post(
                init,
                {"Host": "public.example", "Origin": "https://public.example",
                 "Authorization": f"Bearer {token}"},
            )
            self.assertEqual(public_origin.status_code, 200)
            unauthenticated = await post(init, {"Host": "public.example"})
            self.assertEqual(unauthenticated.status_code, 401)

            weak = self.issuer.user_token(ALICE, scope="rdr:device:*")
            denied = await post(init, {"Host": "public.example", "Authorization": f"Bearer {weak}"})
            self.assertIn(denied.status_code, (401, 403))

            discover = await post({"jsonrpc": "2.0", "id": 3, "method": "server/discover", "params": {}},
                                  {"Host": "public.example", "Authorization": f"Bearer {token}"})
            self.assertNotIn(discover.status_code, (421, 403))

    @staticmethod
    def _jsonrpc(response) -> dict:
        text = response.text
        if text.lstrip().startswith("{"):
            return json.loads(text)
        for line in text.splitlines():
            if line.startswith("data: "):
                return json.loads(line[6:])
        raise AssertionError(text)

    def test_public_url_parser_is_strict(self) -> None:
        from rdr.gateway import _transport_security

        for value in (
            "ftp://public.example/mcp",
            "https://*/mcp",
            "https://user:pass@public.example/mcp",
        ):
            with self.assertRaises(SystemExit):
                _transport_security(value)


class CredentialStoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_refused_first_write_falls_back_to_private_file(self) -> None:
        import tempfile
        from unittest.mock import patch

        from rdr import account

        class LockedKeychain:
            def get_password(self, *_):
                raise RuntimeError("locked")

            def set_password(self, *_):
                raise RuntimeError("locked")

        record = {"issuer": "https://issuer.example/", "subject": ALICE, "client_id": CLIENT_ID,
                  "gateway": "https://gateway.example", "ca": None, "access_token": "access",
                  "refresh_token": None, "expires_at": 2**40}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(account, "_native_keyring", LockedKeychain):
            profile = account.Account(Path(directory) / "account" / "session.json")
            async with account.private_directory(profile.path.parent):
                profile._save(record)
            self.assertEqual(json.loads(profile.path.read_text()), record)
            self.assertEqual(profile.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual((await profile._current())["subject"], ALICE)
            await profile.logout()
            self.assertFalse(profile.path.exists())


class DeviceGrantTest(unittest.IsolatedAsyncioTestCase):
    async def test_poll_slow_down_deadline_and_optional_audience(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        from rdr import oidc

        issuer = "https://issuer.example"
        clock = 0
        intervals = []

        async def sleep(seconds):
            nonlocal clock
            intervals.append(seconds)
            clock += seconds

        discover = {"issuer": issuer, "device_authorization_endpoint": issuer + "/device",
                    "token_endpoint": issuer + "/token"}
        grant = {"device_code": "private-device-code", "user_code": "USER-CODE",
                 "verification_uri": issuer + "/confirm", "expires_in": 25, "interval": 2}
        prompts = []
        replies = [
            discover, grant, oidc.HTTPError(400, "authorization_pending"), oidc.HTTPError(400, "slow_down"),
            {"token_type": "Bearer", "access_token": "access", "id_token": "id", "expires_in": 180},
        ]
        request = AsyncMock(side_effect=replies)
        with (patch.object(oidc, "time", SimpleNamespace(monotonic=lambda: clock, time=lambda: 1000)),
              patch.object(oidc.asyncio, "sleep", sleep), patch.object(oidc, "request_json", request)):
            tokens = await oidc.device_login(issuer, CLIENT_ID, SCOPES, None,
                                             lambda uri, code: prompts.append((uri, code)))
        self.assertEqual(intervals, [2, 2, 7])
        self.assertEqual(prompts, [(issuer + "/confirm", "USER-CODE")])
        self.assertNotIn("audience", request.call_args_list[1].kwargs["form"])
        self.assertEqual(tokens, {"access_token": "access", "refresh_token": None, "expires_at": 1180})

        request = AsyncMock(side_effect=[discover, grant])
        with patch.object(oidc, "request_json", request):
            with self.assertRaisesRegex(oidc.OIDCError, "expired"):
                await oidc.device_login(issuer, CLIENT_ID, SCOPES, None, lambda *_: None, max_wait=1)
        self.assertEqual(request.call_count, 2)
        with self.assertRaisesRegex(oidc.OIDCError, "HTTPS"):
            oidc.provider_endpoint(issuer, "http://127.0.0.1/steal-credentials")


class AccountPairingFixture(AccountGatewayTest):
    def pair_args(self, device: str, runtime: str, token_file: Path) -> list[str]:
        return [
            "pair", "--gateway", f"127.0.0.1:{self.agent_port}", "--ca", str(self.cert),
            "--device", device, "--device-token-file", str(token_file), "--runtime",
            f"127.0.0.1:{self.runtime_port[runtime]}", "--access-config", str(self.dir / f"access-{runtime}.json"),
            "--max-backoff", "1", "--yes",
        ]

    async def start_pair(self, device: str, args: list[str], token_file: Path, *, profile: Path | None = None) -> None:
        argv = self.cli_args(*args, profile=profile)
        log_path = self.dir / f"pair-{device}.log"
        with log_path.open("ab") as log:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=log, env=self.env())
        self.procs[f"pair-{device}"] = proc
        line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 15)
        self.assertTrue(line, log_path.read_text())
        self.assertEqual(json.loads(line), {"device": device, "relay_token_file": str(token_file)})


class AccountPairingTest(AccountPairingFixture):
    async def test_pair_reconnect_retained_process_and_revoke(self) -> None:
        import signal

        code, _, err = await self.login(ALICE)
        self.assertEqual(code, 0, err)
        bob = self.dir / "bob" / "session.json"
        code, _, err = await self.login(BOB, profile=bob)
        self.assertEqual(code, 0, err)

        # The account and Relay files can share a directory without recursive locking.
        alice_relay = self.profile.parent / "relay-a.token"
        bob_relay = bob.parent / "relay-b.token"
        pair_a = self.pair_args("owned-a", "a", alice_relay)
        pair_b = self.pair_args("owned-b", "b", bob_relay)
        incomplete = await self.cli(*pair_a[:-1])
        self.assertNotEqual(incomplete.returncode, 0)
        self.assertFalse(alice_relay.exists())
        await self.start_pair("owned-a", pair_a, alice_relay)
        await self.start_pair("owned-b", pair_b, bob_relay, profile=bob)
        for path, subject, device in ((alice_relay, ALICE, "owned-a"), (bob_relay, BOB, "owned-b")):
            import hashlib

            entry = json.loads(self.registry.read_text())["devices"][device]
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(entry["owner"], {"issuer": self.issuer.url, "subject": subject})
            self.assertEqual(entry["token_sha256"], hashlib.sha256(path.read_bytes().strip()).hexdigest())
        self.assertEqual(self.registry.stat().st_mode & 0o777, 0o600)
        duplicate = await self.cli(*self.pair_args("owned-a", "b", bob_relay.with_name("collision.token")), profile=bob)
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("409", duplicate.stderr)
        legacy = await self.cli(*self.pair_args("a", "a", alice_relay.with_name("claim.token")))
        self.assertIn("409", legacy.stderr)

        token_a = self.issuer.user_token(ALICE, azp=CLIENT_ID)
        token_b = self.issuer.user_token(BOB)
        async with self.account_session(token_a) as mcp:
            await self.until(mcp, lambda ds: ds["owned-a"]["ready"])
            self.assertEqual(list(await self.devices(mcp)), ["owned-a"])
            account = await self.call(mcp, "get_account")
            self.assertEqual((account["issuer"], account["subject"], account["client_id"]),
                             (self.issuer.url, ALICE, CLIENT_ID))
            self.assertIn(CONNECT_SCOPE, account["scopes"])
            self.assertNotIn(token_a, json.dumps(account))
            identity = await self.call(mcp, "who_am_i")
            self.assertEqual(identity["provider"], "rdr")
            self.assertEqual(identity["account"], account)
            self.assertNotIn(token_a, json.dumps(identity))
            self.assertIn("[denied]", await self.call_error(mcp, "doctor", device="owned-b"))
            process = (await self.call(mcp, "start_process", device="owned-a", command="printf retained",
                                       wait_seconds=1))["process"]
        async with self.account_session(token_b) as mcp:
            await self.until(mcp, lambda ds: ds["owned-b"]["ready"])
            self.assertEqual(list(await self.devices(mcp)), ["owned-b"])
            identity = await self.call(mcp, "who_am_i")
            self.assertEqual(identity["account"]["subject"], BOB)
            self.assertNotIn(token_b, json.dumps(identity))
            self.assertIn("[denied]", await self.call_error(mcp, "list_processes", device="owned-a"))
            self.assertEqual((await self.call(mcp, "get_usage_stats"))["calls"], {})
            self.assertEqual((await self.call(mcp, "get_recent_tool_calls"))["calls"], [])
        status = await self.cli("doctor", "owned-a")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["epoch"], process["epoch"])

        port = int(urlsplit(self.mcp_url).port)
        self.stop("gateway", signal.SIGTERM)
        self.agent_port, self.mcp_url = self.start_gateway(self.agent_port, port)
        async with self.account_session(token_a) as mcp:
            await self.until(mcp, lambda ds: ds["owned-a"]["ready"])
            self.assertEqual(await self.read_all(mcp, "owned-a", process["execution_id"]), "retained")
            self.assertEqual((await self.call(mcp, "doctor", device="owned-a"))["epoch"], process["epoch"])
            running = (await self.call(mcp, "start_process", device="owned-a",
                                       command='read line; printf "%s" "$line"', stdin=True,
                                       timeout_seconds=30, wait_seconds=0))["process"]

        denied = await self.cli("revoke", "owned-a", "--yes", profile=bob)
        self.assertEqual(denied.returncode, 1)
        self.assertIn("404", denied.stderr)
        revoked = await self.cli("revoke", "owned-a", "--yes")
        self.assertEqual(revoked.returncode, 0, revoked.stderr)
        self.assertEqual(await self.exit_code("pair-owned-a"), 3)
        direct = RDRClient("127.0.0.1", self.runtime_port["a"], test_gateway.RUNTIME_TOKEN["a"])
        try:
            await direct.connect()
            execution, epoch = running["execution_id"], running["epoch"]
            self.assertEqual((await direct.get_process(execution, epoch=epoch))["state"], "running")
            await direct.write_process(execution, b"retained-after-revoke\n", eof=True, epoch=epoch)
            _, output = await direct.read_process(execution, wait=5, epoch=epoch)
            self.assertEqual(output, b"retained-after-revoke")
        finally:
            await direct.close()
        result = await self.cli("list")
        self.assertEqual(json.loads(result.stdout), {"devices": []})
        self.assertEqual((await self.cli("revoke", "owned-a", "--yes")).returncode, 0)
        self.assertIn("409", (await self.cli(*self.pair_args("owned-a", "a", alice_relay.with_name("retry.token")))).stderr)

        self.spawn("revoked-relay", ["-m", "rdr.relay", *pair_a[1:-1]], self.env())
        self.assertEqual(await self.exit_code("revoked-relay"), 3)
        logs = "".join(p.read_text(errors="replace") for p in self.dir.glob("*.log"))
        for path in (alice_relay, bob_relay):
            self.assertNotIn(path.read_text().strip(), logs)
        for profile in (self.profile, bob):
            credentials = json.loads(profile.read_text())
            self.assertNotIn(credentials["access_token"], logs)
            self.assertNotIn(credentials["refresh_token"], logs)
        for credential in test_gateway.RUNTIME_TOKEN.values():
            self.assertNotIn(credential, logs)

    async def test_registry_concurrency_scopes_and_legacy_admin_bind(self) -> None:
        import ssl

        import httpx

        a, b = self.issuer.user_token(ALICE), self.issuer.user_token(BOB)
        connect = self.issuer.user_token(ALICE, CONNECT_SCOPE + " rdr:device:*")
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert))) as http:
            async def enroll(device, token, confirm=True):
                return await http.post(self.gateway_url + "/account/devices/enroll", json={
                    "device": device, "confirm": confirm,
                }, headers={"Authorization": "Bearer " + token})

            self.assertEqual((await enroll("scope-denied", connect)).status_code, 403)
            self.assertEqual((await enroll("unconfirmed", a, False)).status_code, 400)
            self.assertEqual((await enroll("unknown-subject", self.issuer.user_token(UNKNOWN))).status_code, 401)
            self.assertEqual((await enroll("a", a)).status_code, 409)
            results = await asyncio.gather(
                *(enroll(f"remote-{i}", a) for i in range(5)), enroll("race", a), enroll("race", b),
                *(asyncio.to_thread(self.device_cli, "add", f"admin-{i}") for i in range(5)),
                asyncio.to_thread(self.device_cli, "revoke", "b"),
                asyncio.to_thread(self.device_cli, "bind-owner", "a", "--issuer", self.issuer.url, "--subject", ALICE),
            )
        self.assertEqual([r.status_code for r in results[:5]], [201] * 5)
        self.assertEqual(sorted(r.status_code for r in results[5:7]), [201, 409])
        devices = json.loads(self.registry.read_text())["devices"]
        self.assertEqual(set(devices), {"a", "b", "race", *(f"remote-{i}" for i in range(5)),
                                        *(f"admin-{i}" for i in range(5))})
        self.assertTrue(devices["b"]["revoked"])
        import hashlib

        self.assertEqual(devices["a"]["token_sha256"], hashlib.sha256(self.device_token["a"].encode()).hexdigest())
        other = subprocess.run([sys.executable, "-m", "rdr.gateway", "device", "--registry", str(self.registry),
                                "bind-owner", "a", "--issuer", self.issuer.url, "--subject", BOB],
                               env=self.env(), capture_output=True)
        self.assertEqual(other.returncode, 1)
        async with self.account_session(a) as mcp:
            await self.until(mcp, lambda ds: ds["a"]["ready"])
            self.assertEqual((await self.call(mcp, "doctor", device="a"))["device"], "a")
        async with self.account_session(b) as mcp:
            self.assertNotIn("a", await self.devices(mcp))
            self.assertIn("[denied]", await self.call_error(mcp, "doctor", device="a"))
        # Owner binding is (issuer, subject), whichever allowed client obtained the token.
        async with self.account_session(self.issuer.user_token(ALICE, client_id=WEB_CLIENT_ID)) as mcp:
            self.assertEqual((await self.call(mcp, "doctor", device="a"))["device"], "a")
        async with self.account_session(self.issuer.user_token(BOB, client_id=WEB_CLIENT_ID)) as mcp:
            self.assertIn("[denied]", await self.call_error(mcp, "doctor", device="a"))


class AccountRefreshWindowTest(unittest.IsolatedAsyncioTestCase):
    """The local profile refreshes only inside its 15 s skew window, once per expiry."""

    def _record(self, expires_at: int, refresh_token: str | None = "refresh-1") -> dict:
        return {"issuer": "https://issuer.example/", "subject": ALICE, "client_id": CLIENT_ID,
                "gateway": "https://gateway.example", "ca": None, "access_token": "access-old",
                "refresh_token": refresh_token, "expires_at": expires_at}

    async def test_access_token_lifetimes_reuse_until_the_skew_window(self) -> None:
        import tempfile
        from unittest.mock import AsyncMock, patch

        from rdr import account

        now = 1_000_000
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(account, "_native_keyring", lambda: None), \
                patch.object(account.time, "time", return_value=now), \
                patch.object(account, "_gateway_request",
                             AsyncMock(return_value={"issuer": "https://issuer.example/", "subject": ALICE})), \
                patch.object(account.oidc, "refresh", AsyncMock(return_value={
                    "access_token": "access-new", "refresh_token": "refresh-2",
                    "expires_at": now + 3600})) as refresh:
            profile = account.Account(Path(directory) / "account" / "session.json")
            # Access tokens good for 1 h, 8 h and 24 h are all reused without a refresh.
            for lifetime in (3600, 8 * 3600, 24 * 3600):
                async with account.private_directory(profile.path.parent):
                    profile._save(self._record(now + lifetime))
                self.assertEqual((await profile._current())["access_token"], "access-old")
            # At the window edge (expires_at == now + 15) the profile refreshes once.
            async with account.private_directory(profile.path.parent):
                profile._save(self._record(now + 15))
            self.assertEqual((await profile._current())["access_token"], "access-new")
            self.assertEqual(refresh.await_count, 1)
            self.assertEqual(json.loads(profile.path.read_text())["refresh_token"], "refresh-2")

    async def test_concurrent_expiry_refreshes_once(self) -> None:
        import tempfile
        from unittest.mock import AsyncMock, patch

        from rdr import account

        now = 1_000_000
        calls = []

        async def rotated(*_args, **_kwargs):
            calls.append(1)
            await asyncio.sleep(0.1)  # let the other caller wait on the profile lock
            return {"access_token": "access-new", "refresh_token": "refresh-2", "expires_at": now + 3600}

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(account, "_native_keyring", lambda: None), \
                patch.object(account.time, "time", return_value=now), \
                patch.object(account, "_gateway_request",
                             AsyncMock(return_value={"issuer": "https://issuer.example/", "subject": ALICE})), \
                patch.object(account.oidc, "refresh", rotated):
            profile = account.Account(Path(directory) / "account" / "session.json")
            async with account.private_directory(profile.path.parent):
                profile._save(self._record(now - 1))
            first, second = await asyncio.gather(profile._current(), profile._current())
            self.assertEqual(len(calls), 1)
            self.assertEqual({first["access_token"], second["access_token"]}, {"access-new"})
