"""The web app for `serve --transport http`: the MCP server at `/mcp`, the sign-in layer, a
liveness check at `/healthz`, and a Host check in front of all of it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse, PlainTextResponse

from mcp_synology.core.config.warnings import _warn_always
from mcp_synology.server import create_server
from mcp_synology.server.registry import _module_plan
from mcp_synology.web.oauth import SCOPE, OwnerOAuthProvider, StateSaveError
from mcp_synology.web.settings import DEFAULT_WITHHELD_TOOLS

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.types import ASGIApp, Receive, Scope, Send

    from mcp_synology.core.config.models import AppConfig
    from mcp_synology.web.settings import HttpSettings

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"


def _host_only(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):  # [v6]:port
        return host[1 : host.index("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


class HostCheckMiddleware:
    """Answer 421 to a request whose Host isn't this server's: localhost or a PUBLIC_HOSTS
    name. It covers every route (the sign-in pages included), which the SDK's own DNS
    rebinding check, kept for `/mcp`, doesn't."""

    def __init__(self, app: ASGIApp, allowed: frozenset[str]) -> None:
        self.app = app
        self.allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = next(
                (v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"host"), ""
            )
            if _host_only(host) not in self.allowed:
                logger.warning("Rejected request with Host %r", host[:200])
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                body = b"Misdirected Request: Host not allowed\n"
                headers = [
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(body)).encode()),
                ]
                await send({"type": "http.response.start", "status": 421, "headers": headers})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


async def _healthz(_request: Request) -> PlainTextResponse:
    """Liveness only: it says the process answers, and nothing about the NAS or the sign-in."""
    return PlainTextResponse("ok\n", headers={"Cache-Control": "no-store"})


async def _state_save_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"error": "temporarily_unavailable", "error_description": str(exc)},
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )


def access_note(config: AppConfig, withheld: frozenset[str]) -> str:
    """What the sign-in page says a connection gets: each module with its permission, and the
    tools held back over HTTP."""
    parts: list[str] = []
    held: list[str] = []
    for name, _module, mod_config, allowed in _module_plan(config):
        parts.append(f"{name} ({mod_config.permission})")
        held.extend(sorted(allowed & withheld))
    note = "Use the NAS through this server's tools: " + (", ".join(parts) or "none") + "."
    if held:
        note += " Held back on this server: " + ", ".join(held) + "."
    return note


def _warn_served_defaults(config: AppConfig, withheld: frozenset[str]) -> None:
    """Say which tools held back by default this server does serve. HTTP_WITHHELD_TOOLS
    replaces the whole default list, so one written for an earlier version leaves out, without a
    word, whatever joined the defaults since."""
    served = sorted(
        name
        for *_, allowed in _module_plan(config)
        for name in (allowed & DEFAULT_WITHHELD_TOOLS) - withheld
    )
    if served:
        _warn_always(
            f"HTTP_WITHHELD_TOOLS replaces the default list, so these tools, held back by default, "
            f"are served over HTTP: {', '.join(served)}. Add any that remote clients shouldn't "
            "have to HTTP_WITHHELD_TOOLS."
        )


def _provider(config: AppConfig, settings: HttpSettings) -> OwnerOAuthProvider:
    return OwnerOAuthProvider(
        issuer_url=settings.issuer_url,
        resource_url=settings.resource_url,
        password_hash=settings.password_hash,
        data_dir=settings.data_dir,
        access_note=access_note(config, settings.withheld_tools),
        extra_redirect_uris=list(settings.extra_redirect_uris),
        allow_loopback_redirects=settings.allow_loopback_redirects,
        access_ttl=settings.access_ttl,
        refresh_ttl=settings.refresh_ttl,
        trusted_proxies=settings.trusted_proxies,
    )


def _auth_settings(settings: HttpSettings) -> AuthSettings:
    return AuthSettings(
        issuer_url=settings.issuer_url,  # type: ignore[arg-type]  # pydantic parses the str
        resource_server_url=settings.resource_url,  # type: ignore[arg-type]
        validate_token_resource=True,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
        ),
        revocation_options=RevocationOptions(enabled=True),
    )


def build_app(config: AppConfig, settings: HttpSettings) -> ASGIApp:
    """The whole web app. Call only after ``settings.problems()`` came back empty."""
    _warn_served_defaults(config, settings.withheld_tools)
    provider = _provider(config, settings) if settings.auth_enabled else None
    server = create_server(
        config,
        auth=_auth_settings(settings) if provider else None,
        auth_server_provider=provider,
        withheld_tools=settings.withheld_tools,
    )
    if provider is not None:
        server.custom_route("/login", methods=["GET", "POST"], include_in_schema=False)(
            provider.login
        )
    server.custom_route("/healthz", methods=["GET"], include_in_schema=False)(_healthz)
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        # The Host check below covers every route; the SDK's would cover /mcp only, and would
        # also refuse the public name unless repeated here.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host=settings.listen_host,
    )
    app.add_exception_handler(StateSaveError, _state_save_error)
    return HostCheckMiddleware(app, settings.allowed_hosts)


def run(config: AppConfig, settings: HttpSettings) -> None:  # pragma: no cover - blocks
    """Serve until SIGTERM or SIGINT; uvicorn's shutdown runs the lifespan, which logs out of
    DSM. Forwarded headers are read only by the sign-in lockout, from trusted proxies."""
    import uvicorn

    app = build_app(config, settings)
    logger.info(
        "Serving MCP over HTTP on %s:%s%s; sign-in: %s; held back: %s",
        settings.listen_host,
        settings.listen_port,
        MCP_PATH,
        f"OAuth, issuer {settings.issuer_url}" if settings.auth_enabled else "off (local only)",
        ", ".join(sorted(settings.withheld_tools)) or "nothing",
    )
    uvicorn.run(
        app,
        host=settings.listen_host,
        port=settings.listen_port,
        proxy_headers=False,
        server_header=False,
        log_level="warning",
    )
