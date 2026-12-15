"""`rdr-gateway`: self-hosted Remote MCP endpoint for devices behind NAT.

Devices run ``rdr-relay`` and dial out to the gateway's TLS agent listener;
the gateway serves the same MCP tool set as ``rdr-mcp`` over streamable HTTP.
Each tool call reaches the device runtime over a relay data channel that
speaks the plain RDR protocol, so execution truth (processes, terminals,
epochs, files) stays on the device. The gateway keeps presence, readiness and
observability only.

Trust boundary:
- Agent listener: TLS always; a device authenticates with its registry token
  (stored as SHA-256). Revoking a device in the registry closes its control
  and data connections within one poll and refuses reconnects.
- MCP HTTP: bearer JWTs from an OIDC provider, verified against the issuer's
  discovery document and JWKS (iss, aud, exp, signature). Scopes
  ``rdr:device:<id>`` or ``rdr:device:*`` select reachable devices. HTTP binds
  loopback by default; a non-loopback bind needs a TLS certificate.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import os
import secrets
import socket
import ssl
import sys
import time
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import oidc
from .client import RDRClient, RDRClientError
from .config import write_private
from .protocol import ProtocolError, enable_keepalive, read_frame, write_frame
from .relay import DEVICE_ID, event

DEVICE_SCOPE = "rdr:device:"
_HELLO_TIMEOUT = 10.0
# Connections that have not yet sent a valid hello; more are closed on accept.
_MAX_UNAUTHENTICATED = 64


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default
_ALLOWED_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "PS256"})
_RPC_PEEK_BYTES = 64 * 1024
_RPC_PEEK_TIMEOUT = 1.0  # shortcut: bound the pre-read wait; a slow body is replayed to the app
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("rdr_request_id", default=None)
_tools_count: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar(
    "rdr_tools_count", default=None
)


# -- device registry --------------------------------------------------------


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_registry(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        record = json.load(f)
    if not isinstance(record, dict):
        raise ValueError(f"{path}: expected a registry object")
    devices = record.get("devices", {})
    if not isinstance(devices, dict) or any(not isinstance(entry, dict) for entry in devices.values()):
        raise ValueError(f"{path}: 'devices' must map device IDs to objects")
    return devices


def _save_registry(path: Path, devices: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private(path, json.dumps({"devices": devices}, indent=2, sort_keys=True) + "\n")


@contextmanager
def _edit_registry(path: Path):
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        devices = _load_registry(path)
        yield devices
        _save_registry(path, devices)
    finally:
        os.close(directory)


def _new_device(alias: str | None) -> tuple[dict[str, Any], str]:
    token = secrets.token_urlsafe(32)
    return {"alias": alias, "token_sha256": _digest(token), "created_at": time.time()}, token


def _revoke(entry: dict[str, Any]) -> None:
    if not entry.get("revoked"):
        entry.update(revoked=True, revoked_at=time.time())


class Registry:
    """Registered devices, reloaded when the file changes so revocation needs no restart."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: tuple[int, int, int, int] | None = None
        self._bad_stamp: tuple[int, int, int, int] | None = None
        self.devices: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> bool:
        try:
            st = self.path.stat()
            stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp == self._stamp or (stamp is not None and stamp == self._bad_stamp):
            return False
        try:
            self.devices = _load_registry(self.path)
        except (OSError, ValueError) as exc:
            # Keep the last good registry; a half-edited file must not open access.
            # Logged once per file version, not on every poll.
            self._bad_stamp = stamp
            event("gateway.registry_error", error=str(exc))
            return False
        self._stamp = stamp
        return True

    def active(self, device: str) -> bool:
        entry = self.devices.get(device)
        return entry is not None and not entry.get("revoked")

    def check(self, device: Any, token: Any) -> str | None:
        """None when the device may connect, else the reason (never echoing the token)."""
        entry = self.devices.get(device) if isinstance(device, str) else None
        if entry is None or not isinstance(token, str):
            return "unknown device or bad token"
        if not hmac.compare_digest(_digest(token), str(entry.get("token_sha256", ""))):
            return "unknown device or bad token"
        if entry.get("revoked"):
            return "device revoked"
        return None


# -- device links -------------------------------------------------------------


@dataclass
class DeviceLink:
    device: str
    writer: asyncio.StreamWriter
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.monotonic)
    status: dict[str, Any] = field(default_factory=lambda: {"ready": False, "error": "no heartbeat yet"})
    pending: dict[str, asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]]] = field(default_factory=dict)
    channels: set[asyncio.StreamWriter] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, header: dict[str, Any]) -> None:
        async with self.lock:
            await write_frame(self.writer, header)

    def close(self) -> None:
        self.writer.close()
        for writer in self.channels:
            writer.close()
        for future in self.pending.values():
            if not future.done():
                future.set_exception(ConnectionError(f"{self.device} relay closed"))


class RelayDevices:
    """`Devices` for mcp_tools: reaches runtimes through relay data channels."""

    def __init__(
        self, registry: Registry, usage: Any, *, heartbeat: float = 5.0,
        dial_timeout: float = 10.0, liveness_idle: float = 60.0,
        liveness_timeout: float = 2.0,
    ) -> None:
        from .mcp_tools import DeviceOffline

        self._offline = DeviceOffline
        self.registry = registry
        self.usage = usage
        self.heartbeat = heartbeat
        self.dial_timeout = dial_timeout
        self.liveness_idle = _env_float("RDR_DATA_LIVENESS_IDLE_SECONDS", liveness_idle)
        self.liveness_timeout = _env_float("RDR_DATA_LIVENESS_TIMEOUT_SECONDS", liveness_timeout)
        self.links: dict[str, DeviceLink] = {}
        self.sessions: Counter[str] = Counter()
        # Each client belongs to the control link it was dialed on; a client whose
        # link is gone must be redialed even if its socket has not reported the loss.
        self._clients: dict[str, tuple[DeviceLink, RDRClient, float, int]] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._dialed: set[str] = set()
        self._unauthenticated = 0
        self._closing: set[asyncio.Task[None]] = set()

    # Devices protocol -------------------------------------------------------

    def names(self) -> list[str]:
        self.refresh_registry()
        return sorted(self.registry.devices)

    async def client(self, name: str) -> RDRClient:
        if not self.registry.active(name):
            raise PermissionError(f"device {name} is revoked")
        async with self._locks[name]:
            current = self._clients.get(name)
            if current is not None and current[0] is self.links.get(name) and current[1].connected:
                link, cached, last_used, active = current
                # Do not probe a borrowed client: a long RPC may legitimately outlive
                # the idle window, and a probe timeout must not interrupt it.
                if active or time.monotonic() - last_used <= self.liveness_idle:
                    self._clients[name] = (link, cached, time.monotonic(), active)
                    return cached
                # An idle data channel can be half-open even when the control link
                # is ready. Probe it briefly; if it does not answer, redial.
                try:
                    await asyncio.wait_for(cached.get_identity(), self.liveness_timeout)
                    self._clients[name] = (link, cached, time.monotonic(), active)
                    return cached
                except (RDRClientError, OSError, EOFError, ProtocolError, asyncio.TimeoutError):
                    self.drop(name, cached)
                    current = None
            if current is not None:  # its link ended or its channel closed: release it
                self.drop(name, current[1])
            link = self.links.get(name)
            if link is None:
                raise self._offline(f"{name} has no relay connection")
            channel = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            link.pending[channel] = future
            try:
                await asyncio.wait_for(link.send({"type": "relay.dial", "channel": channel}), self.dial_timeout)
                reader, writer = await asyncio.wait_for(future, self.dial_timeout)
            except (OSError, asyncio.TimeoutError) as exc:
                raise self._offline(f"{name} relay dial failed: {type(exc).__name__}: {exc}") from exc
            finally:
                link.pending.pop(channel, None)
            client = RDRClient(name, 0, "")
            try:
                await asyncio.wait_for(client.connect_streams(reader, writer, authenticate=False), self.dial_timeout)
            except (RDRClientError, OSError, EOFError, ProtocolError, asyncio.TimeoutError) as exc:
                writer.close()
                raise self._offline(f"{name} runtime not ready: {type(exc).__name__}: {exc}") from exc
            if self.links.get(name) is not link or writer.is_closing():
                await client.close()
                raise self._offline(f"{name} relay closed while dialing")
            if name in self._dialed:
                self.usage.reconnects[name] += 1
            self._dialed.add(name)
            self._clients[name] = (link, client, time.monotonic(), 0)
            return client

    def borrow(self, name: str, client: RDRClient) -> None:
        entry = self._clients.get(name)
        if entry is not None and entry[1] is client:
            self._clients[name] = (entry[0], entry[1], time.monotonic(), entry[3] + 1)

    def release(self, name: str, client: RDRClient) -> None:
        entry = self._clients.get(name)
        if entry is not None and entry[1] is client:
            self._clients[name] = (
                entry[0], entry[1], time.monotonic(), max(0, entry[3] - 1)
            )

    async def status(self, name: str) -> dict[str, Any]:
        entry = self.registry.devices.get(name, {})
        link = self.links.get(name)
        status: dict[str, Any] = {
            "alias": entry.get("alias"),
            "revoked": bool(entry.get("revoked")),
            "online": link is not None,
            "ready": bool(link and link.status.get("ready")),
            "relay_sessions": self.sessions[name],
        }
        if link is not None:
            status.update(
                connected_since=link.connected_at,
                last_seen_seconds=round(time.monotonic() - link.last_seen, 3),
                epoch=link.status.get("epoch"),
                identity=link.status.get("identity"),
                error=link.status.get("error"),
                channels=sum(not w.is_closing() for w in link.channels),
            )
        return status

    def drop(self, name: str, client: RDRClient) -> None:
        if (entry := self._clients.get(name)) is not None and entry[1] is client:
            del self._clients[name]
        task = asyncio.get_running_loop().create_task(client.close())
        self._closing.add(task)  # the loop holds tasks only weakly
        task.add_done_callback(self._closing.discard)

    # agent side ---------------------------------------------------------------

    async def handle_agent(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        enable_keepalive(writer)
        if self._unauthenticated >= _MAX_UNAUTHENTICATED:
            writer.close()
            return
        self._unauthenticated += 1
        try:
            header, _ = await asyncio.wait_for(read_frame(reader, max_payload_bytes=0), _HELLO_TIMEOUT)
        except (OSError, EOFError, ProtocolError, asyncio.TimeoutError, ssl.SSLError):
            writer.close()
            return
        finally:
            self._unauthenticated -= 1
        device, role = header.get("device"), header.get("role")
        self.refresh_registry()
        reason = self.registry.check(device, header.get("token"))
        if header.get("type") != "relay.hello" or role not in ("control", "data"):
            reason = "expected relay.hello"
        if reason is not None:
            event("gateway.agent_denied", device=str(device)[:128], role=str(role), peer=str(peer), reason=reason)
            try:
                await write_frame(writer, {"type": "relay.denied", "error": reason})
            except OSError:
                pass
            writer.close()
            return
        if role == "data":
            self._accept_channel(device, header, reader, writer)
        else:
            await self._control(device, reader, writer, peer)

    def _accept_channel(self, device: str, header: dict[str, Any], reader: asyncio.StreamReader,
                        writer: asyncio.StreamWriter) -> None:
        link = self.links.get(device)
        future = link.pending.get(str(header.get("channel"))) if link else None
        if future is None or future.done():
            writer.close()
            return
        if header.get("error"):
            writer.close()
            future.set_exception(self._offline(f"{device} runtime not ready: {header['error']}"))
            return
        link.channels = {w for w in link.channels if not w.is_closing()}
        link.channels.add(writer)
        future.set_result((reader, writer))

    async def _control(self, device: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                       peer: Any) -> None:
        previous = self.links.get(device)
        if previous is not None:
            previous.close()  # newest control connection wins, e.g. after a NAT rebind
        link = DeviceLink(device, writer)
        self.links[device] = link
        self.sessions[device] += 1
        event("gateway.device_online", device=device, peer=str(peer), session=self.sessions[device])
        beats = 0
        try:
            await link.send({"type": "relay.welcome", "heartbeat": self.heartbeat})
            while True:
                header, _ = await asyncio.wait_for(read_frame(reader, max_payload_bytes=0), self.heartbeat * 3)
                if header.get("type") == "relay.status":
                    beats += 1
                    was_ready = link.status.get("ready")
                    link.status = {k: header.get(k) for k in ("ready", "error", "identity", "epoch")}
                    link.last_seen = time.monotonic()
                    if was_ready != link.status["ready"]:
                        event("gateway.device_ready" if link.status["ready"] else "gateway.device_not_ready",
                              device=device, error=link.status.get("error"))
                    await link.send({"type": "relay.pong"})
        except (OSError, EOFError, ProtocolError, asyncio.TimeoutError, ssl.SSLError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
        else:  # pragma: no cover - the loop only exits by exception
            reason = "closed"
        finally:
            if self.links.get(device) is link:
                del self.links[device]
            self._forget_client(device, link)
            link.close()
        # A long session with steady beats that then went silent points at host sleep
        # or a network stall; few beats points at the link never reporting readiness.
        event("gateway.device_offline", device=device, reason=reason,
              session_seconds=round(time.time() - link.connected_at, 3),
              last_seen_seconds=round(time.monotonic() - link.last_seen, 3),
              beats=beats)

    def _forget_client(self, device: str, link: DeviceLink | None = None) -> None:
        entry = self._clients.get(device)
        if entry is not None and (link is None or entry[0] is link):
            self.drop(device, entry[1])

    def refresh_registry(self) -> None:
        previous = self.registry.devices
        if not self.registry.reload():
            return
        for device, link in list(self.links.items()):
            before, after = previous.get(device, {}), self.registry.devices.get(device, {})
            if not self.registry.active(device):
                event("gateway.device_revoked", device=device)
            elif (before.get("token_sha256"), before.get("owner")) == (after.get("token_sha256"), after.get("owner")):
                continue
            self.links.pop(device)
            self._forget_client(device, link)
            link.close()

    async def watch_registry(self, interval: float = 1.0) -> None:
        while True:
            await asyncio.sleep(interval)
            self.refresh_registry()


# -- OAuth resource server ----------------------------------------------------


class OIDCVerifier:
    """Verify the issuer's JWT and retain its subject for account authorization."""

    def __init__(
        self, issuer: str, audience: str, *, account_subjects: frozenset[str] = frozenset(),
        account_client_ids: frozenset[str] = frozenset(),
    ) -> None:
        from mcp.server.auth.provider import AccessToken

        class VerifiedToken(AccessToken):
            issuer: str
            subject: str

        self.token_model = VerifiedToken
        self.issuer = oidc.endpoint_url(issuer, allow_loopback_http=True)
        self.audience = audience
        self.account_subjects = account_subjects
        self.account_client_ids = account_client_ids
        self._jwks: Any = None
        self._discovery_lock = asyncio.Lock()

    def _decode(self, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
        import jwt

        key = self._jwks.get_signing_key_from_jwt(token)
        verified = jwt.decode_complete(
            token, key.key,
            algorithms=["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"],
            audience=self.audience,
            issuer=self.issuer,
            leeway=0 if self.account_client_ids else 30,
            # A fresh token's iat is ahead of a Gateway whose clock trails the IdP; RFC 9068 only requires exp.
            options={"require": ["exp", "iss", "aud", "sub"], "verify_iat": False},
        )
        return verified["payload"], verified["header"]

    @staticmethod
    def _segments(token: str) -> tuple[int, bool]:
        count = token.count(".") + 1
        return (count, False) if count <= 4 else (4, True)

    @staticmethod
    def _header_kind(value: Any, allowed: frozenset[str], *, lower: bool = False) -> str | None:
        """A fixed category, never the header value itself."""
        if value is None:
            return None
        if not isinstance(value, str):
            return "other"
        normalized = value.lower() if lower else value
        return normalized if normalized in allowed else "other"

    def _shape(self, token: str) -> dict[str, Any]:
        """Fixed, non-secret rejection facts; diagnostics never change authorization."""
        try:
            return self._shape_fields(token)
        except Exception:
            segments, capped = self._segments(token)
            return {"segments": segments, "segments_capped": capped, "shape_error": True}

    def _shape_fields(self, token: str) -> dict[str, Any]:
        segments, capped = self._segments(token)
        shape: dict[str, Any] = {"segments": segments, "segments_capped": capped}
        if segments != 3:
            return shape
        import jwt

        header = jwt.get_unverified_header(token)
        claims = jwt.decode(
            token,
            options={"verify_signature": False, "verify_aud": False,
                     "verify_exp": False, "verify_iss": False},
        )
        audiences = claims.get("aud")
        if isinstance(audiences, str):
            audiences = [audiences]
        subject = claims.get("sub")
        client_id = claims.get("client_id")
        azp = claims.get("azp")
        issuer = claims.get("iss")
        shape.update(
            header_typ=self._header_kind(
                header.get("typ"), frozenset({"jwt", "at+jwt", "application/at+jwt"}), lower=True
            ),
            header_alg=self._header_kind(header.get("alg"), _ALLOWED_ALGORITHMS),
            has_kid=bool(header.get("kid")),
            has_iss=isinstance(issuer, str),
            iss_matches=issuer == self.issuer,
            aud_matches=isinstance(audiences, list) and self.audience in audiences,
            has_sub=isinstance(subject, str),
            has_exp="exp" in claims,
            client_id_allowed=isinstance(client_id, str) and client_id in self.account_client_ids,
            azp_allowed=isinstance(azp, str) and azp in self.account_client_ids,
            subject_allowed=isinstance(subject, str) and subject in self.account_subjects,
            has_gty="gty" in claims,
            has_username="preferred_username" in claims,
        )
        return shape

    def _account_allowed(self, claims: dict[str, Any], header: dict[str, Any]) -> bool:
        token_type = header.get("typ")
        if isinstance(token_type, str) and token_type.lower() in ("at+jwt", "application/at+jwt"):
            client_id = claims.get("client_id")
        elif token_type == "JWT" and claims.get("typ") == "Bearer":
            client_id = claims.get("azp")  # Keycloak access token
        else:
            return False
        subject = claims.get("sub")
        # Claims are attacker-controlled; a non-string value must fail closed, not raise.
        if not isinstance(client_id, str) or not isinstance(subject, str):
            return False
        grant_type = claims.get("gty")
        username = claims.get("preferred_username")
        return (
            client_id in self.account_client_ids
            and subject in self.account_subjects
            and subject != client_id
            and not subject.endswith("@clients")
            and grant_type not in ("client-credentials", "client_credentials")
            and not (isinstance(username, str) and username.startswith("service-account-"))
        )

    async def verify_token(self, token: str) -> Any:
        import jwt

        try:
            if self._jwks is None:
                async with self._discovery_lock:
                    if self._jwks is None:
                        document = await oidc.discovery(self.issuer)
                        uri = oidc.provider_endpoint(self.issuer, document.get("jwks_uri"))
                        self._jwks = jwt.PyJWKClient(uri, lifespan=300, timeout=10)
            claims, header = await asyncio.to_thread(self._decode, token)
            subject = claims["sub"]
            if not isinstance(subject, str) or not subject.strip():
                event("gateway.token_rejected", reason="invalid_subject", **self._shape(token))
                return None
            if self.account_client_ids and not self._account_allowed(claims, header):
                event("gateway.token_rejected", reason="account_profile_mismatch", **self._shape(token))
                return None
            scopes = claims.get("scope")
            scopes = scopes.split() if isinstance(scopes, str) else []
            scp = claims.get("scp")
            if isinstance(scp, str):
                scopes.extend(scp.split())
            elif isinstance(scp, list):
                scopes.extend(value for value in scp if isinstance(value, str))
            return self.token_model(
                token=token,
                client_id=str(claims.get("azp") or claims.get("client_id") or subject),
                scopes=scopes,
                expires_at=int(claims["exp"]),
                subject=subject,
                issuer=claims["iss"],
            )
        except Exception as exc:
            event("gateway.token_rejected", reason=type(exc).__name__, **self._shape(token))
            return None


def token_owner(token: Any) -> dict[str, str]:
    return {"issuer": token.issuer, "subject": token.subject}


def device_authorizer(devices: RelayDevices, *, oidc_enabled: bool, account_mode: bool):
    from mcp.server.auth.middleware.auth_context import get_access_token

    def authorize(device: str) -> None:
        devices.refresh_registry()
        entry = devices.registry.devices.get(device, {})
        if account_mode:
            token = get_access_token()
            if not token or oidc.CONNECT_SCOPE not in token.scopes:
                event("gateway.device_denied", device=device, reason="scope")
                raise PermissionError("device is not available to this account")
            if entry.get("revoked"):
                event("gateway.device_denied", device=device, reason="revoked")
                raise PermissionError("device is not available to this account")
            if entry.get("owner") != token_owner(token):
                event("gateway.device_denied", device=device,
                      reason="owner" if entry else "unknown")
                raise PermissionError("device is not available to this account")
            return
        if "owner" in entry:
            event("gateway.device_denied", device=device, reason="account_required")
            raise PermissionError("device requires account authorization")
        if oidc_enabled:
            token = get_access_token()
            scopes = token.scopes if token else ()
            if f"{DEVICE_SCOPE}*" not in scopes and f"{DEVICE_SCOPE}{device}" not in scopes:
                event("gateway.device_denied", device=device, reason="device_scope")
                raise PermissionError(f"token lacks scope {DEVICE_SCOPE}{device}")

    return authorize


def account_routes(app, devices: RelayDevices, required_scopes: set[str]) -> None:
    from mcp.server.auth.middleware.auth_context import get_access_token
    from starlette.responses import JSONResponse

    def response(body: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def authorized(scopes: set[str]):
        token = get_access_token()
        if token is None:
            return None, response({"error": "unauthorized"}, 401)
        granted = set(token.scopes)
        if not required_scopes <= granted or not scopes & granted:
            return None, response({"error": "insufficient_scope"}, 403)
        return token, None

    async def status(request):
        token, error = authorized({oidc.CONNECT_SCOPE, oidc.ENROLL_SCOPE})
        if error is not None:
            return error
        return response({**token_owner(token), "scopes": sorted(set(token.scopes))})

    async def change_device(request):
        token, error = authorized({oidc.ENROLL_SCOPE})
        if error is not None:
            return error
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 4096:
                return response({"error": "request_too_large"}, 413)
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return response({"error": "invalid_request"}, 400)
        if not isinstance(body, dict) or body.get("confirm") is not True:
            return response({"error": "confirmation_required"}, 400)
        device, alias = body.get("device"), body.get("alias")
        enroll = request.url.path.endswith("/enroll")
        if not isinstance(device, str) or not device or (enroll and not DEVICE_ID.fullmatch(device)):
            return response({"error": "invalid_device"}, 400)
        if alias is not None and (not isinstance(alias, str) or len(alias) > 128 or not alias.isprintable()):
            return response({"error": "invalid_alias"}, 400)

        owner = token_owner(token)

        def update():
            with _edit_registry(devices.registry.path) as registry:
                if enroll:
                    if device in registry:
                        raise FileExistsError
                    entry, relay_token = _new_device(alias)
                    registry[device] = {**entry, "owner": owner}
                    return response({"device": device, "relay_token": relay_token}, 201)
                entry = registry.get(device)
                if entry is None or entry.get("owner") != owner:
                    raise KeyError(device)
                _revoke(entry)
                return response({"device": device, "revoked": True})

        try:
            result = await asyncio.to_thread(update)
        except FileExistsError:
            return response({"error": "device_id_in_use"}, 409)
        except KeyError:
            return response({"error": "unknown_device"}, 404)
        except (OSError, ValueError) as exc:
            event("gateway.registry_error", error=type(exc).__name__)
            return response({"error": "registry_unavailable"}, 503)
        devices.refresh_registry()
        return result

    app.add_route("/account", status, methods=["GET"])
    app.add_route("/account/devices/enroll", change_device, methods=["POST"])
    app.add_route("/account/devices/revoke", change_device, methods=["POST"])


# -- serve ----------------------------------------------------------------------


def _endpoint(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit():
        raise SystemExit(f"expected HOST:PORT, got {value!r}")
    return host.strip("[]") or "0.0.0.0", int(port)


def _user_agent(scope: dict[str, Any]) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == b"user-agent":
            return value.decode("latin-1")[:200]
    return None


def _jsonrpc_methods(body: bytes) -> list[str]:
    """MCP method names only; tool arguments and result bodies are never logged."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    methods: list[str] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("method"), str):
            continue
        method = item["method"]
        if method == "tools/call" and isinstance(item.get("params"), dict):
            name = item["params"].get("name")
            if isinstance(name, str):
                method = f"{method}:{name}"
        methods.append(method[:128])
    return methods


class AccessLog:
    """One event per MCP HTTP request with methods and status, never tokens or arguments."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex[:12]
        holder: dict[str, int] = {}
        request_token = _request_id.set(request_id)
        count_token = _tools_count.set(holder)
        buffered: list[dict[str, Any]] = []
        body = bytearray()
        rpc_state = "skipped"
        methods: list[str] = []
        path = scope.get("path") or ""
        # Only the MCP JSON-RPC POST needs a bounded method peek; GET/SSE and
        # account routes pass straight through without pre-reading.
        if scope.get("method") == "POST" and path.rstrip("/") == "/mcp":
            rpc_state = "empty"
            try:
                # Read a bounded prefix before the app runs. The auth middleware can
                # return 401 without reading the body; the method must still be observable.
                deadline = time.monotonic() + _RPC_PEEK_TIMEOUT
                while len(body) < _RPC_PEEK_BYTES:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        rpc_state = "unknown"
                        break
                    try:
                        message = await asyncio.wait_for(receive(), remaining)
                    except asyncio.TimeoutError:
                        rpc_state = "unknown"
                        break
                    buffered.append(message)
                    if message.get("type") != "http.request":
                        rpc_state = "unknown"
                        break
                    body.extend(message.get("body") or b"")
                    if not message.get("more_body", False):
                        break
                peek = bytes(body[:_RPC_PEEK_BYTES])
                methods = _jsonrpc_methods(peek)
                if rpc_state != "unknown":
                    rpc_state = "body" if methods else "unknown" if peek else "empty"
            except Exception:
                methods = []
                rpc_state = "unknown"

        index = 0

        async def replay() -> dict[str, Any]:
            nonlocal index
            if index < len(buffered):
                message = buffered[index]
                index += 1
                return message
            return await receive()

        status: int | None = None

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = message.get("status")
            await send(message)

        started = time.monotonic()
        try:
            await self.app(scope, replay, send_wrapper)
        finally:
            tools_count = holder.get("count") if "tools/list" in methods else None
            event("gateway.http", request_id=request_id, method=scope.get("method"),
                  path=scope.get("path"), status=status, rpc=methods[:10],
                  rpc_state=rpc_state, tools_count=tools_count,
                  elapsed_ms=int((time.monotonic() - started) * 1000),
                  user_agent=_user_agent(scope))
            _tools_count.reset(count_token)
            _request_id.reset(request_token)


def _transport_security(public_url: str) -> Any:
    """Allow the exact public authority behind a reverse proxy; keep DNS-rebinding checks on."""
    from mcp.server.transport_security import TransportSecuritySettings

    parsed = urlsplit(public_url)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host or "*" in host:
        raise SystemExit("rdr-gateway: --public-url must be an http(s) URL with a concrete hostname")
    if parsed.username or parsed.password:
        raise SystemExit("rdr-gateway: --public-url must not contain credentials")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # IPv6 literal
    default_port = 443 if parsed.scheme == "https" else 80
    allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", host, f"{host}:{parsed.port or default_port}"]
    origin = f"{parsed.scheme}://{host}"
    if parsed.port:
        origin += f":{parsed.port}"
    allowed_origins = [
        "http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*",
        origin,
    ]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(dict.fromkeys(allowed_hosts)),
        allowed_origins=list(dict.fromkeys(allowed_origins)),
    )


def _bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(128)
    sock.setblocking(False)
    return sock


def _server_tls(cert: str, key: str) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


async def serve(args: argparse.Namespace) -> None:
    import uvicorn
    from mcp.server.auth.settings import AuthSettings

    from .mcp_tools import RDRTools, Usage, build_server, icon_bytes

    http_host, http_port = _endpoint(args.http_listen)
    http_tls = bool(args.http_tls_cert)
    if not oidc.is_loopback(http_host) and not http_tls:
        raise SystemExit("rdr-gateway: a non-loopback --http-listen needs --http-tls-cert/--http-tls-key")
    if bool(args.oidc_issuer) == bool(args.no_auth):
        raise SystemExit("rdr-gateway: pass --oidc-issuer and --audience, or --no-auth (loopback only)")
    if args.no_auth and not oidc.is_loopback(http_host):
        raise SystemExit("rdr-gateway: --no-auth is only allowed on a loopback --http-listen")
    if args.oidc_issuer and not args.audience:
        raise SystemExit("rdr-gateway: --audience is required with --oidc-issuer")

    account_mode = bool(args.account_client_id)
    if bool(args.account_subject) != account_mode:
        raise SystemExit("rdr-gateway: account mode requires --account-client-id and --account-subject")
    if account_mode and (not args.oidc_issuer or not http_tls or not args.http_tls_key):
        raise SystemExit("rdr-gateway: account mode requires OIDC and HTTPS")
    if account_mode and (any(not client.strip() for client in args.account_client_id)
                         or args.audience in args.account_client_id
                         or any(not subject.strip() for subject in args.account_subject)):
        raise SystemExit("rdr-gateway: provide non-empty client IDs, a distinct API audience, and non-empty subjects")
    verifier = None
    if args.oidc_issuer:
        try:
            verifier = OIDCVerifier(args.oidc_issuer, args.audience, account_subjects=frozenset(args.account_subject),
                                   account_client_ids=frozenset(args.account_client_id))
        except oidc.OIDCError as exc:
            raise SystemExit(f"rdr-gateway: {exc}") from None

    agent_sock = _bind(*_endpoint(args.agent_listen))
    http_sock = _bind(http_host, http_port)
    http_port = http_sock.getsockname()[1]
    scheme = "https" if http_tls else "http"
    public_url = args.public_url or f"{scheme}://{http_host}:{http_port}/mcp"

    usage = Usage(scoped=account_mode, path=args.usage_history)
    devices = RelayDevices(Registry(Path(args.registry).resolve()), usage, heartbeat=args.heartbeat)
    settings: dict[str, Any] = {"host": http_host, "port": http_port}
    required_scopes = set(args.required_scope or ())
    if verifier:
        settings["token_verifier"] = verifier
        mcp_scopes = required_scopes | ({oidc.CONNECT_SCOPE} if account_mode else set())
        settings["auth"] = AuthSettings(
            issuer_url=args.oidc_issuer,
            resource_server_url=public_url,
            required_scopes=sorted(mcp_scopes) or None,
        )
    if account_mode:
        settings["stateless_http"] = True
    settings["transport_security"] = _transport_security(public_url)
    authorize = device_authorizer(devices, oidc_enabled=bool(verifier), account_mode=account_mode)
    mode = "account" if account_mode else "oidc" if verifier else "none"

    def account_info() -> dict[str, Any]:
        from mcp.server.auth.middleware.auth_context import get_access_token

        token = get_access_token()
        if token is None:
            return {"mode": mode, "authenticated": False}
        return {
            "mode": mode,
            "authenticated": True,
            "issuer": token.issuer,
            "subject": token.subject,
            "scopes": sorted(set(token.scopes)),
            "client_id": token.client_id,
        }

    tools = RDRTools(devices, authorize=authorize, usage=usage, account=account_info)
    security_schemes = [{"type": "oauth2", "scopes": [oidc.CONNECT_SCOPE]}] if account_mode else None

    def list_tools_hook(count: int) -> None:
        holder = _tools_count.get()
        if holder is not None:
            holder["count"] = count

    app = build_server(
        tools, name="rdr-gateway", security_schemes=security_schemes,
        list_tools_hook=list_tools_hook, public_url=public_url, **settings,
    ).streamable_http_app()

    from starlette.responses import Response

    async def icon_route(request):
        return Response(icon_bytes(), media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})

    app.add_route("/rdr-icon.svg", icon_route, methods=["GET"])
    if account_mode:
        account_routes(app, devices, required_scopes)
    app = AccessLog(app)

    agent_server = await asyncio.start_server(
        devices.handle_agent, sock=agent_sock, ssl=_server_tls(args.tls_cert, args.tls_key),
        ssl_handshake_timeout=_HELLO_TIMEOUT,
    )
    config = uvicorn.Config(
        app,
        log_level="warning",
        ssl_certfile=args.http_tls_cert,
        ssl_keyfile=args.http_tls_key,
        lifespan="on",
    )
    http_server = uvicorn.Server(config)
    print(
        json.dumps({
            "event": "gateway.listening",
            "agent": "%s:%d" % agent_sock.getsockname()[:2],
            "mcp": public_url,
            "auth": "oidc" if args.oidc_issuer else "none (loopback)",
        }),
        flush=True,
    )
    watcher = asyncio.create_task(devices.watch_registry(args.registry_poll))
    try:
        await http_server.serve(sockets=[http_sock])
    finally:
        watcher.cancel()
        agent_server.close()
        for link in list(devices.links.values()):
            link.close()


# -- CLI --------------------------------------------------------------------------


def device_command(args: argparse.Namespace) -> None:
    path = Path(args.registry).resolve()
    command = args.device_command
    if command == "list":
        for device, entry in sorted(_load_registry(path).items()):
            item = {"device": device, "alias": entry.get("alias"), "revoked": bool(entry.get("revoked"))}
            if "owner" in entry:
                item["owner"] = entry["owner"]
            print(json.dumps(item))
        return

    with _edit_registry(path) as devices:
        entry = devices.get(args.id)
        if command == "add":
            if entry is not None and not entry.get("revoked"):
                raise SystemExit(f"device {args.id} already registered; revoke it first to rotate the token")
            device, token = _new_device(args.alias)
            if entry is not None and "owner" in entry:
                device["owner"] = entry["owner"]
            devices[args.id] = device
        elif entry is None:
            raise SystemExit(f"unknown device {args.id}")
        elif command == "bind-owner":
            issuer = oidc.endpoint_url(args.issuer, allow_loopback_http=True)
            if not args.subject.strip():
                raise SystemExit("owner subject must be non-empty")
            owner = {"issuer": issuer, "subject": args.subject}
            if "owner" in entry and entry["owner"] != owner:
                raise SystemExit(f"device {args.id} already has an owner")
            entry["owner"] = owner
        else:
            _revoke(entry)

    if command == "add":
        print(token)  # shown once; the registry stores only the digest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Self-hosted Remote MCP gateway for RDR devices")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("serve", help="run the agent listener and the MCP endpoint")
    run.add_argument("--registry", required=True, help="device registry JSON (see `device add`)")
    run.add_argument("--agent-listen", required=True, metavar="HOST:PORT", help="TLS listener for rdr-relay agents")
    run.add_argument("--tls-cert", required=True, help="agent listener certificate chain (PEM)")
    run.add_argument("--tls-key", required=True, help="agent listener private key (PEM)")
    run.add_argument("--http-listen", default="127.0.0.1:8765", metavar="HOST:PORT",
                     help="MCP streamable HTTP listener (default loopback)")
    run.add_argument("--http-tls-cert", help="serve MCP over HTTPS with this certificate")
    run.add_argument("--http-tls-key")
    run.add_argument("--public-url", help="external MCP URL, used as the OAuth resource id")
    run.add_argument("--oidc-issuer", help="OIDC issuer URL whose JWKS signs bearer tokens")
    run.add_argument("--audience", help="required JWT audience")
    run.add_argument("--account-client-id", action="append", default=[],
                     help="allow tokens issued to this OAuth client ID in account mode (repeatable)")
    run.add_argument("--account-subject", action="append", default=[],
                     help="allow an exact subject of --oidc-issuer in account mode (repeatable)")
    run.add_argument("--required-scope", action="append", help="scope every token must carry")
    run.add_argument("--no-auth", action="store_true", help="no bearer auth; loopback HTTP only")
    run.add_argument("--heartbeat", type=float, default=5.0, help="agent heartbeat seconds (offline after 3 missed)")
    run.add_argument("--registry-poll", type=float, default=1.0, help="seconds between registry reloads")
    run.add_argument("--usage-history", metavar="PATH",
                     help="bounded JSONL call history that survives a restart; no commands or output")
    run.add_argument("-v", "--verbose", action="store_true")

    dev = sub.add_parser("device", help="register, list or revoke devices")
    dev.add_argument("--registry", required=True)
    dsub = dev.add_subparsers(dest="device_command", required=True)
    add = dsub.add_parser("add", help="register a device and print its token once")
    add.add_argument("id")
    add.add_argument("--alias")
    dsub.add_parser("list")
    revoke = dsub.add_parser("revoke", help="revoke a device; connected relays are closed")
    revoke.add_argument("id")
    owner = dsub.add_parser("bind-owner", help="bind a device to an issuer and subject without rotating its token")
    owner.add_argument("id")
    owner.add_argument("--issuer", required=True)
    owner.add_argument("--subject", required=True)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "device":
        try:
            device_command(args)
        except (oidc.OIDCError, OSError, ValueError) as exc:
            raise SystemExit(f"rdr-gateway: {exc}") from None
        return
    try:
        import mcp  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            f"rdr-gateway needs the optional MCP dependency ({exc.name}): pip install 'rdr-runtime[mcp]'"
        ) from exc
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr,
                        format="%(message)s")
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
