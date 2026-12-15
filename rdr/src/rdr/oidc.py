"""OIDC discovery and the RFC 8628 public-client grant."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import ssl
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
CONNECT_SCOPE = "rdr:connect"
ENROLL_SCOPE = "rdr:enroll"
_HTTP_TIMEOUT = 10
_MAX_RESPONSE = 1024 * 1024


class OIDCError(RuntimeError):
    pass


class HTTPError(OIDCError):
    def __init__(self, status: int, error: str | None = None) -> None:
        super().__init__(f"HTTP {status}" + (f" ({error})" if error else ""))
        self.status = status
        self.error = error


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint_url(value: Any, *, allow_loopback_http: bool = False, query: bool = False) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        raise OIDCError("invalid endpoint URL")
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise OIDCError("invalid endpoint URL") from None
    if (not parsed.hostname or parsed.username is not None or parsed.fragment or "\\" in value
            or (parsed.query and not query)):
        raise OIDCError("invalid endpoint URL")
    if parsed.scheme == "https":
        return value
    if parsed.scheme == "http" and allow_loopback_http and is_loopback(parsed.hostname):
        return value
    raise OIDCError("endpoint must use HTTPS (HTTP is allowed for loopback fixture issuers)")


async def request_json(
    url: str, *, form: dict[str, str] | None = None, body: dict[str, Any] | None = None,
    token: str | None = None, method: str = "GET", ca: str | None = None,
) -> dict[str, Any]:
    import httpx

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None or body is not None:
        method = "POST"
    try:
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=ca), trust_env=False,
                                     timeout=_HTTP_TIMEOUT) as client:
            async with client.stream(method, url, data=form, json=body, headers=headers) as response:
                status = response.status_code
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > _MAX_RESPONSE:
                        raise OIDCError("JSON response too large")
    except httpx.TimeoutException:
        raise asyncio.TimeoutError from None
    except httpx.TransportError:
        raise OIDCError("could not reach endpoint with verified transport") from None

    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        value = None
    if status >= 300:
        error = value.get("error") if isinstance(value, dict) else None
        known = ("authorization_pending", "slow_down", "access_denied", "expired_token", "invalid_grant",
                 "device_id_in_use", "unknown_device", "insufficient_scope", "registry_unavailable")
        raise HTTPError(status, error if error in known else None)
    if not isinstance(value, dict):
        raise OIDCError("expected a JSON object")
    return value


async def discovery(issuer: str, *, ca: str | None = None) -> dict[str, Any]:
    endpoint_url(issuer, allow_loopback_http=True)
    document = await asyncio.wait_for(
        request_json(issuer.rstrip("/") + "/.well-known/openid-configuration", ca=ca), _HTTP_TIMEOUT,
    )
    if document.get("issuer") != issuer:
        raise OIDCError("discovery issuer does not match the configured issuer")
    return document


def provider_endpoint(issuer: str, value: Any, *, query: bool = False) -> str:
    return endpoint_url(value, allow_loopback_http=urlsplit(issuer).scheme == "http", query=query)


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise OIDCError(f"invalid {name} in OAuth response")
    return value


def _token_fields(response: dict[str, Any], refresh_token: str | None = None) -> dict[str, Any]:
    access = response.get("access_token")
    refresh = response.get("refresh_token", refresh_token)
    token_type = response.get("token_type")
    if (not isinstance(access, str) or not access or not access.isascii()
            or any(ord(c) <= 32 or ord(c) >= 127 for c in access)
            or not isinstance(token_type, str) or token_type.lower() != "bearer"
            or (refresh is not None and (not isinstance(refresh, str) or not refresh))):
        raise OIDCError("provider did not return a bearer access token")
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": int(time.time()) + _positive_int(response.get("expires_in"), "expires_in"),
    }


async def device_login(
    issuer: str, client_id: str, scope: str, audience: str | None,
    show_code: Callable[[str, str], None], *, ca: str | None = None,
    max_wait: float = 900,
) -> dict[str, Any]:
    document = await discovery(issuer, ca=ca)
    code_url = provider_endpoint(issuer, document.get("device_authorization_endpoint"))
    token_url = provider_endpoint(issuer, document.get("token_endpoint"))
    form = {"client_id": client_id, "scope": scope}
    if audience is not None:
        form["audience"] = audience
    grant = await asyncio.wait_for(request_json(code_url, form=form, ca=ca), _HTTP_TIMEOUT)
    device_code, user_code = grant.get("device_code"), grant.get("user_code")
    if (not isinstance(device_code, str) or not device_code or not isinstance(user_code, str)
            or not user_code or not user_code.isascii() or not user_code.isprintable()):
        raise OIDCError("invalid device authorization response")
    verification_uri = provider_endpoint(issuer, grant.get("verification_uri"), query=True)
    interval = _positive_int(grant.get("interval", 5), "interval")
    deadline = time.monotonic() + min(_positive_int(grant.get("expires_in"), "expires_in"), max_wait)
    show_code(verification_uri, user_code)
    while (remaining := deadline - time.monotonic()) > interval:
        await asyncio.sleep(interval)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            response = await asyncio.wait_for(request_json(
                token_url, ca=ca,
                form={"grant_type": DEVICE_GRANT, "client_id": client_id, "device_code": device_code},
            ), min(_HTTP_TIMEOUT, remaining))
        except asyncio.TimeoutError:
            interval *= 2
        except HTTPError as exc:
            if exc.error == "slow_down":
                interval += 5
            elif exc.error != "authorization_pending":
                raise
        else:
            return _token_fields(response)
    raise OIDCError("device authorization expired or reached the login time limit")


async def refresh(
    issuer: str, client_id: str, refresh_token: str, *, ca: str | None = None,
) -> dict[str, Any]:
    document = await discovery(issuer, ca=ca)
    token_url = provider_endpoint(issuer, document.get("token_endpoint"))
    response = await asyncio.wait_for(request_json(token_url, ca=ca, form={
        "grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token,
    }), _HTTP_TIMEOUT)
    return _token_fields(response, refresh_token)
