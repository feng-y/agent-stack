"""The gateway E2E with a real OAuth provider (Keycloak) instead of the test issuer.

Opt-in: set ``RDR_KEYCLOAK_URL`` (e.g. ``http://127.0.0.1:18080``) and
``RDR_KEYCLOAK_ADMIN_PASSWORD`` for the ``admin`` user of a running Keycloak.
The test provisions a fresh realm through the admin REST API; device scopes
are Keycloak client scopes. The legacy test uses the client credentials grant.
Set ``RDR_KEYCLOAK_BROWSER=1`` with Playwright and Chromium installed to run the
public device grant through Keycloak's browser login and consent forms.
"""

from __future__ import annotations

import json
import os
import unittest
import urllib.parse
import urllib.request
import uuid

import test_gateway
from test_gateway import AUDIENCE, ClientSession
from test_account import ALICE, BOB, CLIENT_ID, CONNECT_SCOPE, ENROLL_SCOPE, AccountPairingFixture

KEYCLOAK = os.environ.get("RDR_KEYCLOAK_URL", "").rstrip("/")


def _request(method: str, url: str, *, token: str | None = None, form: dict | None = None,
             body: object = None) -> object:
    headers, data = {}, None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=30) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


class KeycloakIssuer:
    """One throwaway realm. Clients map to scopes: `all` → rdr:device:*, `only-a` → rdr:device:a,
    `no-aud` → rdr:device:* without the gateway audience."""

    def __init__(self, base: str, admin_password: str) -> None:
        self.base = base
        self.realm = f"rdr-e2e-{uuid.uuid4().hex[:8]}"
        self.url = f"{base}/realms/{self.realm}"
        self.secret = uuid.uuid4().hex
        self._password = admin_password
        admin = self._admin_token(admin_password)
        api = f"{base}/admin/realms"
        _request("POST", api, token=admin, body={"realm": self.realm, "enabled": True})
        scope_ids = {}
        for name in ("rdr:device:*", "rdr:device:a"):
            _request("POST", f"{api}/{self.realm}/client-scopes", token=admin, body={
                "name": name, "protocol": "openid-connect",
                "attributes": {"include.in.token.scope": "true"},
            })
        for scope in _request("GET", f"{api}/{self.realm}/client-scopes", token=admin):
            scope_ids[scope["name"]] = scope["id"]
        audience = {"name": "gateway-audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
                    "config": {"included.custom.audience": AUDIENCE, "access.token.claim": "true"}}
        for client, scope, mappers in (("all", "rdr:device:*", [audience]), ("only-a", "rdr:device:a", [audience]),
                                       ("no-aud", "rdr:device:*", [])):
            _request("POST", f"{api}/{self.realm}/clients", token=admin, body={
                "clientId": client, "secret": self.secret, "publicClient": False, "serviceAccountsEnabled": True,
                "standardFlowEnabled": False, "directAccessGrantsEnabled": False, "protocolMappers": mappers,
            })
            client_id = _request("GET", f"{api}/{self.realm}/clients?clientId={client}", token=admin)[0]["id"]
            _request("PUT", f"{api}/{self.realm}/clients/{client_id}/default-client-scopes/{scope_ids[scope]}",
                     token=admin)

    def _admin_token(self, password: str) -> str:
        return _request("POST", f"{self.base}/realms/master/protocol/openid-connect/token", form={
            "grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": password,
        })["access_token"]

    def token(self, scope: str, *, audience: str = AUDIENCE) -> str:
        client = "no-aud" if audience != AUDIENCE else {"rdr:device:*": "all", "rdr:device:a": "only-a"}[scope]
        return _request("POST", f"{self.url}/protocol/openid-connect/token", form={
            "grant_type": "client_credentials", "client_id": client, "client_secret": self.secret,
        })["access_token"]

    def close(self) -> None:
        _request("DELETE", f"{self.base}/admin/realms/{self.realm}", token=self._admin_token(self._password))


@unittest.skipUnless(KEYCLOAK and ClientSession is not None, "set RDR_KEYCLOAK_URL to run against Keycloak")
class KeycloakGatewayTest(test_gateway.GatewayTest):
    """Reruns the two-device scenario (routing, revocation, scope isolation) on Keycloak tokens."""

    async def asyncSetUp(self) -> None:
        issuer = KeycloakIssuer(KEYCLOAK, os.environ["RDR_KEYCLOAK_ADMIN_PASSWORD"])
        original = test_gateway.Issuer
        test_gateway.Issuer = lambda: issuer
        try:
            await super().asyncSetUp()
        finally:
            test_gateway.Issuer = original

    async def test_keycloak_tokens_are_verified(self) -> None:
        import base64

        import httpx

        good = self.issuer.token("rdr:device:*")
        claims = json.loads(base64.urlsafe_b64decode(good.split(".")[1] + "=="))
        self.assertEqual(claims["iss"], self.issuer.url)
        self.assertIn("rdr:device:*", claims["scope"].split())
        header, payload, signature = good.split(".")
        tampered = ".".join((header, payload, signature[:-4] + ("AAAA" if signature[-4:] != "AAAA" else "BBBB")))
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "kc-e2e", "version": "0"}}}
        accept = {"Accept": "application/json, text/event-stream"}
        async with httpx.AsyncClient() as http:
            ok = await http.post(self.mcp_url, json=body, headers={**accept, "Authorization": f"Bearer {good}"})
            self.assertEqual(ok.status_code, 200, ok.text)
            for bad in (self.issuer.token("rdr:device:*", audience="someone-else"), tampered):
                response = await http.post(self.mcp_url, json=body, headers={**accept, "Authorization": f"Bearer {bad}"})
                self.assertEqual(response.status_code, 401)

    async def test_transport_and_token_checks(self) -> None:
        self.skipTest("transport checks do not depend on the issuer; covered by test_gateway")


class KeycloakDeviceIssuer(KeycloakIssuer):
    """A fresh realm with a public device-grant client and two browser logins."""

    def __init__(self, base: str, admin_password: str) -> None:
        super().__init__(base, admin_password)
        admin = self._admin_token(admin_password)
        api = f"{base}/admin/realms/{self.realm}"
        self.passwords = {}
        self.subjects = {}
        for name in (ALICE, BOB):
            password = uuid.uuid4().hex
            _request("POST", f"{api}/users", token=admin, body={
                "username": name, "email": f"{name}@example.test", "firstName": name, "lastName": "test",
                "enabled": True, "emailVerified": True,
                "credentials": [{"type": "password", "value": password, "temporary": False}],
            })
            [user] = _request("GET", f"{api}/users?username={name}&exact=true", token=admin)
            self.subjects[name] = user["id"]
            self.passwords[name] = password
        _request("POST", f"{api}/clients", token=admin, body={
            "clientId": CLIENT_ID, "publicClient": True, "serviceAccountsEnabled": False,
            "standardFlowEnabled": False, "directAccessGrantsEnabled": False, "consentRequired": True,
            "attributes": {"oauth2.device.authorization.grant.enabled": "true"},
            "protocolMappers": [{
                "name": "gateway-audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
                "config": {"included.custom.audience": AUDIENCE, "access.token.claim": "true"},
            }],
        })
        [client] = _request("GET", f"{api}/clients?clientId={CLIENT_ID}", token=admin)
        for scope in (CONNECT_SCOPE, ENROLL_SCOPE):
            _request("POST", f"{api}/client-scopes", token=admin, body={
                "name": scope, "protocol": "openid-connect",
                "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "true",
                               "consent.screen.text": scope},
            })
        for scope in _request("GET", f"{api}/client-scopes", token=admin):
            if scope["name"] in (CONNECT_SCOPE, ENROLL_SCOPE):
                _request("PUT", f"{api}/clients/{client['id']}/optional-client-scopes/{scope['id']}", token=admin)


@unittest.skipUnless(KEYCLOAK and ClientSession is not None and os.environ.get("RDR_KEYCLOAK_BROWSER") == "1",
                     "set RDR_KEYCLOAK_URL and RDR_KEYCLOAK_BROWSER=1 to run Keycloak device grant with Chromium")
class KeycloakDeviceGrantTest(AccountPairingFixture):
    def new_issuer(self):
        return KeycloakDeviceIssuer(KEYCLOAK, os.environ["RDR_KEYCLOAK_ADMIN_PASSWORD"])

    def account_subjects(self):
        return self.issuer.subjects.values()

    async def approve(self, verification_uri: str, code: str, subject: str) -> None:
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=os.environ.get("RDR_CHROMIUM") or None)
            try:
                page = await browser.new_page()
                page.set_default_timeout(10000)
                await page.goto(verification_uri)
                await page.locator("#device-user-code").fill(code)
                await page.locator("input[type='submit'], button[type='submit']").first.click()
                await page.locator("#username").fill(subject)
                await page.locator("#password").fill(self.issuer.passwords[subject])
                await page.locator("#kc-login").click()
                await page.locator("#kc-login").click()  # OAuth consent
                await page.get_by_text("Device Login Successful", exact=False).wait_for()
            finally:
                await browser.close()

    async def test_browser_login_pair_owner_isolation_and_revoke(self) -> None:
        import ssl

        import httpx
        bob = self.dir / "bob" / "session.json"
        scope = f"openid {CONNECT_SCOPE} {ENROLL_SCOPE}"
        for name, profile in ((ALICE, self.profile), (BOB, bob)):
            code, out, err = await self.login(name, profile=profile, scope=scope, audience=None)
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["subject"], self.issuer.subjects[name])
        relay_file = self.profile.parent / "relay.token"
        await self.start_pair("keycloak-device", self.pair_args("keycloak-device", "a", relay_file), relay_file)
        account_a = json.loads(self.profile.read_text())
        account_b = json.loads(bob.read_text())
        account_a["expires_at"] = 0
        self.profile.write_text(json.dumps(account_a))
        refreshed = await self.cli("status")
        self.assertEqual(refreshed.returncode, 0, refreshed.stderr)
        self.assertEqual(json.loads(refreshed.stdout)["subject"], self.issuer.subjects[ALICE])
        account_a = json.loads(self.profile.read_text())
        async with self.account_session(account_a["access_token"]) as mcp:
            await self.until(mcp, lambda devices: devices["keycloak-device"]["ready"])
            doctor = await self.call(mcp, "doctor", device="keycloak-device")
            self.assertEqual(doctor["device"], "keycloak-device")
        async with self.account_session(account_b["access_token"]) as mcp:
            self.assertEqual(await self.devices(mcp), {})
            self.assertIn("[denied]", await self.call_error(mcp, "doctor", device="keycloak-device"))
        legacy_machine = self.issuer.token("rdr:device:*")
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(self.cert))) as http:
            response = await http.get(self.gateway_url + "/account",
                                      headers={"Authorization": f"Bearer {legacy_machine}"})
            self.assertEqual(response.status_code, 401)
        result = await self.cli("revoke", "keycloak-device", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(await self.exit_code("pair-keycloak-device"), 3)
        self.assertIsNone(self.procs["runtime-a"].poll())


if __name__ == "__main__":
    unittest.main()
