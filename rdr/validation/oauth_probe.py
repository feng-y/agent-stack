#!/usr/bin/env python3
"""Real-OAuth probe for an RDR account Gateway.

Run this on a machine you control, with your own Auth0 client credentials. It
performs Authorization Code + PKCE against the configured issuer, keeps the
access token in memory, and uses the official MCP SDK to call:

  initialize -> tools/list -> list_devices

It prints only non-secret facts: server name/version, tool count/names,
device count and each device's online/ready state. It never prints the
access token, refresh token, authorization code, or client secret.

Prerequisites:
  pip install 'mcp>=1.26,<2' httpx
  Add the exact --redirect-uri to the Auth0 application's Allowed Callback URLs.
  Request scopes: openid email offline_access rdr:connect

Example:
  python3 oauth_probe.py \
    --gateway https://GATEWAY/mcp \
    --issuer https://TENANT.us.auth0.com/ \
    --client-id CLIENT_ID \
    --audience https://GATEWAY/mcp \
    --redirect-uri http://127.0.0.1:8765/callback \
    --check-refresh

The client secret is read with getpass (or RDR_OAUTH_CLIENT_SECRET) and is
never echoed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import json
import os
import queue
import secrets
import ssl
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from mcp import ClientSession

try:
    from mcp.client.streamable_http import streamable_http_client
except ImportError:  # mcp 1.26 uses the older spelling
    from mcp.client.streamable_http import streamablehttp_client as streamable_http_client


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        self.server.results.put(parse_qs(parsed.query))
        body = b"Authorization received. You can close this tab."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    return verifier, challenge


def discovery(issuer: str, ca: str | None) -> dict:
    verify = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    with httpx.Client(verify=verify, trust_env=False, timeout=20) as client:
        response = client.get(issuer.rstrip("/") + "/.well-known/openid-configuration")
        response.raise_for_status()
        return response.json()


def authorize_url(document: dict, args: argparse.Namespace, challenge: str, state: str) -> str:
    query = {
        "response_type": "code",
        "client_id": args.client_id,
        "redirect_uri": args.redirect_uri,
        "scope": args.scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if args.audience:
        query["audience"] = args.audience
    return document["authorization_endpoint"] + "?" + urlencode(query)


def wait_for_code(args: argparse.Namespace, url: str) -> str:
    parsed = urlparse(args.redirect_uri)
    server = HTTPServer((parsed.hostname or "127.0.0.1", parsed.port or 80), CallbackHandler)
    server.results = queue.Queue()  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print("Open this URL in a browser and complete the login:", flush=True)
    print(url, flush=True)
    if args.open_browser:
        webbrowser.open(url)
    try:
        params = server.results.get(timeout=args.callback_timeout)  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()
    if "error" in params:
        raise SystemExit(
            f"authorization failed: {params['error'][0]}: "
            f"{params.get('error_description', [''])[0]}"
        )
    if params.get("state", [None])[0] != args.state:
        raise SystemExit("authorization state mismatch")
    code = params.get("code", [None])[0]
    if not code:
        raise SystemExit("authorization response did not contain a code")
    return code


async def token_request(document: dict, data: dict, args: argparse.Namespace) -> dict:
    verify = ssl.create_default_context(cafile=args.ca) if args.ca else ssl.create_default_context()
    async with httpx.AsyncClient(verify=verify, trust_env=False, timeout=30) as client:
        response = await client.post(document["token_endpoint"], data=data)
    if response.status_code != 200:
        try:
            body = response.json()
        except ValueError:
            body = {}
        raise SystemExit(
            f"token endpoint returned HTTP {response.status_code}: "
            f"{body.get('error', 'unknown')}: {body.get('error_description', '')}"
        )
    return response.json()


async def probe(gateway: str, token: str, ca: str | None, label: str) -> None:
    verify = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    headers = {"Authorization": "Bearer " + token}
    async with httpx.AsyncClient(headers=headers, verify=verify, trust_env=False, timeout=40) as http:
        async with streamable_http_client(gateway, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                tools = await session.list_tools()
                devices = await session.call_tool("list_devices", {})
    info = initialized.serverInfo
    print(f"[{label}] initialize: server={info.name!r} version={info.version!r}")
    print(f"[{label}] tools_count: {len(tools.tools)}")
    print(f"[{label}] tools: {', '.join(tool.name for tool in tools.tools)}")
    structured = devices.structuredContent
    if structured is None:
        text = devices.content[0].text if devices.content else "{}"
        structured = json.loads(text)
    rows = structured.get("devices", []) if isinstance(structured, dict) else []
    print(f"[{label}] devices_count: {len(rows)}")
    for row in rows:
        print(
            f"[{label}] device: {row.get('device')} alias={row.get('alias')!r} "
            f"online={row.get('online')} ready={row.get('ready')} epoch={row.get('epoch')}"
        )


def client_secret(args: argparse.Namespace) -> str:
    if args.client_secret_env:
        value = os.environ.get(args.client_secret_env)
        if not value:
            raise SystemExit(f"{args.client_secret_env} is not set")
        return value
    return getpass.getpass("OAuth client secret (not echoed): ")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Probe an RDR account Gateway with real OAuth")
    parser.add_argument("--gateway", required=True, help="MCP endpoint, e.g. https://host/mcp")
    parser.add_argument("--issuer", required=True, help="exact OIDC issuer URL")
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--audience", help="API audience; defaults to --gateway")
    parser.add_argument("--scope", default="openid email offline_access rdr:connect")
    parser.add_argument("--redirect-uri", default="http://127.0.0.1:8765/callback")
    parser.add_argument("--ca", help="PEM CA bundle for the issuer and Gateway")
    parser.add_argument("--callback-timeout", type=float, default=300)
    parser.add_argument("--client-secret-env", help="read the secret from this env var instead of getpass")
    parser.add_argument("--check-refresh", action="store_true", help="also exercise the refresh-token grant")
    parser.add_argument("--no-open", dest="open_browser", action="store_false", default=True)
    args = parser.parse_args()
    args.audience = args.audience or args.gateway
    args.state = secrets.token_urlsafe(24)

    document = discovery(args.issuer, args.ca)
    if document.get("issuer", "").rstrip("/") != args.issuer.rstrip("/"):
        raise SystemExit("issuer discovery returned a different issuer")
    verifier, challenge = pkce()
    url = authorize_url(document, args, challenge, args.state)
    code = await asyncio.to_thread(wait_for_code, args, url)
    secret = client_secret(args)

    tokens = await token_request(
        document,
        {
            "grant_type": "authorization_code",
            "client_id": args.client_id,
            "client_secret": secret,
            "code": code,
            "redirect_uri": args.redirect_uri,
            "code_verifier": verifier,
        },
        args,
    )
    access = tokens.get("access_token")
    print("token_received: true")
    print(f"expires_in: {tokens.get('expires_in', 'unknown')}")
    print(f"refresh_token_received: {bool(tokens.get('refresh_token'))}")
    if not access:
        raise SystemExit("token endpoint returned no access token")
    await probe(args.gateway, access, args.ca, "access")

    refresh = tokens.get("refresh_token")
    if args.check_refresh and refresh:
        refreshed = await token_request(
            document,
            {
                "grant_type": "refresh_token",
                "client_id": args.client_id,
                "client_secret": secret,
                "refresh_token": refresh,
            },
            args,
        )
        new_access = refreshed.get("access_token")
        print(f"refresh_ok: {bool(new_access)}")
        if new_access:
            await probe(args.gateway, new_access, args.ca, "refreshed")


if __name__ == "__main__":
    asyncio.run(main())
