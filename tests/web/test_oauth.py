"""The owner's OAuth provider: which clients may register, what a sign-in page accepts, and
how tokens are kept, rotated and revoked."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    RegistrationError,
)
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from starlette.testclient import TestClient

from mcp_synology.web import lockout as lockout_mod
from mcp_synology.web import oauth
from mcp_synology.web.app import build_app
from mcp_synology.web.oauth import OwnerOAuthProvider, StateSaveError
from tests.conftest import make_test_config
from tests.web.conftest import (
    CALLBACK,
    HOST,
    ISSUER,
    PASSPHRASE,
    RESOURCE,
    pkce,
    register,
    start_sign_in,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from mcp_synology.web.settings import HttpSettings


def _provider(data_dir: Path, password_hash: str, **changes: Any) -> OwnerOAuthProvider:
    kwargs: dict[str, Any] = {
        "issuer_url": ISSUER,
        "resource_url": RESOURCE,
        "password_hash": password_hash,
        "data_dir": data_dir,
        "access_note": "Use the NAS.",
        "extra_redirect_uris": [],
        "allow_loopback_redirects": True,
        "access_ttl": 3600,
        "refresh_ttl": 7200,
        "trusted_proxies": "127.0.0.1/32",
        **changes,
    }
    return OwnerOAuthProvider(**kwargs)


@pytest.fixture
def provider(tmp_path: Path, password_hash: str) -> OwnerOAuthProvider:
    return _provider(tmp_path, password_hash)


def _info(*uris: str, grants: tuple[str, ...] = ("authorization_code",)) -> Any:
    return OAuthClientInformationFull(
        client_id=f"client-{len(uris)}-{'-'.join(grants)}",
        redirect_uris=[AnyUrl(u) for u in uris],
        grant_types=list(grants),  # type: ignore[arg-type]
        token_endpoint_auth_method="none",
    )


def _params(**changes: Any) -> AuthorizationParams:
    return AuthorizationParams(
        **{
            "state": "st",
            "scopes": ["synology"],
            "code_challenge": "x" * 43,
            "redirect_uri": AnyUrl(CALLBACK),
            "redirect_uri_provided_explicitly": True,
            "resource": RESOURCE,
            **changes,
        }
    )


# ---------------- registration ----------------


@pytest.mark.parametrize(
    "uri",
    [
        CALLBACK,
        "https://claude.com/api/mcp/auth_callback",
        "http://localhost:6274/oauth/callback",
        "http://127.0.0.1/cb",
        "http://[::1]:9999/cb",
    ],
)
async def test_claude_and_loopback_callbacks_may_register(
    provider: OwnerOAuthProvider, uri: str
) -> None:
    await provider.register_client(_info(uri))
    assert await provider.get_client(_info(uri).client_id) is not None


@pytest.mark.parametrize(
    "uri", ["https://evil.example/cb", "http://localhost.evil.example/cb", "https://claude.ai/x"]
)
async def test_any_other_callback_is_refused(provider: OwnerOAuthProvider, uri: str) -> None:
    with pytest.raises(RegistrationError, match="not allowed"):
        await provider.register_client(_info(uri))
    log = (provider.audit_path).read_text()
    assert "register_rejected" in log


async def test_loopback_can_be_turned_off_and_extra_callbacks_added(
    tmp_path: Path, password_hash: str
) -> None:
    provider = _provider(
        tmp_path,
        password_hash,
        allow_loopback_redirects=False,
        extra_redirect_uris=["https://other.example/cb"],
    )
    with pytest.raises(RegistrationError):
        await provider.register_client(_info("http://localhost/cb"))
    await provider.register_client(_info("https://other.example/cb"))


CHATGPT = "https://chatgpt.com/connector/oauth/"
GOOGLE = "https://oauth-redirect.googleusercontent.com/r/"


@pytest.mark.parametrize("uri", [f"{CHATGPT}aB3_x-9", f"{GOOGLE}my-project", f"{CHATGPT}a/b"])
async def test_an_entry_ending_in_a_star_accepts_callbacks_below_it(
    tmp_path: Path, password_hash: str, uri: str
) -> None:
    provider = _provider(tmp_path, password_hash, extra_redirect_uris=[f"{CHATGPT}*", f"{GOOGLE}*"])
    await provider.register_client(_info(uri))
    assert await provider.get_client(_info(uri).client_id) is not None


@pytest.mark.parametrize(
    ("entry", "uri"),
    [
        (f"{CHATGPT}*", CHATGPT),
        (f"{CHATGPT}*", f"{CHATGPT}*"),
        (f"{CHATGPT}*", f"{CHATGPT}../../x"),
        (f"{CHATGPT}*", f"{CHATGPT}%2e%2e/x"),
        (f"{CHATGPT}*", f"{CHATGPT}a?next=https://evil.example"),
        (f"{CHATGPT}*", f"{CHATGPT}a#b"),
        (f"{CHATGPT}*", "https://chatgpt.com.evil.example/connector/oauth/a"),
        (f"{CHATGPT}*", "http://chatgpt.com/connector/oauth/a"),
        ("https://chatgpt.com/con*", "https://chatgpt.com/connector"),
        ("https://*", "https://intranet/cb"),
        ("https://*/cb/*", "https://evil.example/cb/a"),
        ("http://a.example/*", "http://a.example/cb"),
    ],
)
async def test_a_star_entry_opens_nothing_else(
    tmp_path: Path, password_hash: str, entry: str, uri: str
) -> None:
    provider = _provider(tmp_path, password_hash, extra_redirect_uris=[entry])
    with pytest.raises(RegistrationError, match="not allowed"):
        await provider.register_client(_info(uri))


async def test_only_code_and_refresh_grants_are_accepted(provider: OwnerOAuthProvider) -> None:
    with pytest.raises(RegistrationError, match="grant_types"):
        await provider.register_client(_info(CALLBACK, grants=("client_credentials",)))


async def test_registrations_are_limited_per_hour(
    provider: OwnerOAuthProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_REGISTRATIONS_PER_HOUR", 2)
    for i in range(2):
        info = _info(CALLBACK)
        info.client_id = f"c{i}"
        await provider.register_client(info)
    with pytest.raises(RegistrationError, match="Too many registrations"):
        await provider.register_client(_info(CALLBACK))


async def test_the_least_recently_used_client_goes_past_the_cap(
    provider: OwnerOAuthProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_CLIENTS", 2)
    for i in range(3):
        info = _info(CALLBACK)
        info.client_id = f"c{i}"
        await provider.register_client(info)
        provider._state["clients"][f"c{i}"]["last_used"] = i
    assert sorted(provider._state["clients"]) == ["c1", "c2"]


async def test_an_unknown_client_is_none(provider: OwnerOAuthProvider) -> None:
    assert await provider.get_client("nobody") is None


# ---------------- authorization ----------------


async def test_authorize_sends_the_browser_to_the_sign_in_page(
    provider: OwnerOAuthProvider,
) -> None:
    await provider.register_client(_info(CALLBACK))
    client = await provider.get_client(_info(CALLBACK).client_id)
    assert client is not None
    url = await provider.authorize(client, _params(resource=f"{RESOURCE}/"))
    assert url.startswith(f"{ISSUER}/login?req=")
    assert await provider.authorize(client, _params(scopes=None, resource=None))


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"resource": "https://other.example/mcp"}, "Unknown resource"),
        ({"scopes": ["synology", "admin"]}, "scope is not available"),
    ],
)
async def test_authorize_refuses_another_resource_or_scope(
    provider: OwnerOAuthProvider, changes: dict[str, Any], error: str
) -> None:
    await provider.register_client(_info(CALLBACK))
    client = await provider.get_client(_info(CALLBACK).client_id)
    assert client is not None
    with pytest.raises(AuthorizeError, match=error):
        await provider.authorize(client, _params(**changes))


async def test_pending_sign_ins_are_capped(
    provider: OwnerOAuthProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_PENDING", 2)
    await provider.register_client(_info(CALLBACK))
    client = await provider.get_client(_info(CALLBACK).client_id)
    assert client is not None
    for _ in range(4):
        await provider.authorize(client, _params())
    assert len(provider._pending) == 2


async def test_a_code_belongs_to_one_client_and_expires(provider: OwnerOAuthProvider) -> None:
    from mcp.server.auth.provider import AuthorizationCode

    await provider.register_client(_info(CALLBACK))
    client = await provider.get_client(_info(CALLBACK).client_id)
    assert client is not None
    provider._codes["c"] = AuthorizationCode(
        code="c",
        scopes=["synology"],
        expires_at=0,
        client_id=str(client.client_id),
        code_challenge="x" * 43,
        redirect_uri=AnyUrl(CALLBACK),
        redirect_uri_provided_explicitly=True,
    )
    assert await provider.load_authorization_code(client, "c") is None  # expired
    other = _info(CALLBACK)
    other.client_id = "someone-else"
    assert await provider.load_authorization_code(other, "c") is None


# ---------------- tokens ----------------


async def _signed_in(provider: OwnerOAuthProvider) -> tuple[Any, Any]:
    await provider.register_client(_info(CALLBACK))
    client = await provider.get_client(_info(CALLBACK).client_id)
    assert client is not None
    return client, provider._issue(str(client.client_id), ["synology"])


async def test_tokens_are_kept_only_as_hashes(provider: OwnerOAuthProvider) -> None:
    _client, token = await _signed_in(provider)
    text = provider.state_path.read_text()
    assert token.access_token not in text
    assert token.refresh_token not in text
    assert oct(provider.state_path.stat().st_mode & 0o777) == "0o600"


async def test_a_rotated_refresh_token_that_comes_back_revokes_the_client(
    provider: OwnerOAuthProvider,
) -> None:
    client, token = await _signed_in(provider)
    refresh = await provider.load_refresh_token(client, token.refresh_token)
    assert refresh is not None
    new = await provider.exchange_refresh_token(client, refresh, [])
    assert await provider.load_refresh_token(client, token.refresh_token) is None
    assert await provider.load_access_token(new.access_token) is None  # all revoked
    assert "refresh_reuse_detected" in provider.audit_path.read_text()


async def _refreshed_twice(provider: OwnerOAuthProvider, *callbacks: str) -> tuple[Any, list[Any]]:
    """The client and its three tokens: from the sign-in and from two refreshes with the
    newest refresh token."""
    await provider.register_client(_info(*callbacks))
    client = await provider.get_client(_info(*callbacks).client_id)
    assert client is not None
    tokens = [provider._issue(str(client.client_id), ["synology"])]
    for _ in range(2):
        refresh = await provider.load_refresh_token(client, tokens[-1].refresh_token or "")
        assert refresh is not None
        tokens.append(await provider.exchange_refresh_token(client, refresh, []))
    return client, tokens


async def test_googles_refresh_token_stays_the_same(tmp_path: Path, password_hash: str) -> None:
    """Google's account linking stores one refresh token and doesn't take a new one."""
    provider = _provider(tmp_path, password_hash, extra_redirect_uris=[f"{GOOGLE}*"])
    client, tokens = await _refreshed_twice(provider, f"{GOOGLE}my-project")
    assert len({t.refresh_token for t in tokens}) == 1
    assert len({t.access_token for t in tokens}) == 3
    alive = [await provider.load_access_token(t.access_token) is not None for t in tokens]
    assert alive == [False, False, True]
    refresh = await provider.load_refresh_token(client, tokens[0].refresh_token)
    assert refresh is not None
    await provider.revoke_token(refresh)
    assert await provider.load_refresh_token(client, tokens[0].refresh_token) is None
    assert await provider.load_access_token(tokens[-1].access_token) is None


@pytest.mark.parametrize("callbacks", [[f"{CHATGPT}abc"], [f"{GOOGLE}my-project", CALLBACK]])
async def test_every_other_clients_refresh_token_rotates(
    tmp_path: Path, password_hash: str, callbacks: list[str]
) -> None:
    provider = _provider(tmp_path, password_hash, extra_redirect_uris=[f"{CHATGPT}*", f"{GOOGLE}*"])
    client, tokens = await _refreshed_twice(provider, *callbacks)
    assert len({t.refresh_token for t in tokens}) == 3
    assert await provider.load_refresh_token(client, tokens[0].refresh_token) is None
    assert "refresh_reuse_detected" in provider.audit_path.read_text()


async def test_a_refresh_token_works_for_its_own_client_only_and_until_it_expires(
    provider: OwnerOAuthProvider,
) -> None:
    client, token = await _signed_in(provider)
    other = _info(CALLBACK)
    other.client_id = "someone-else"
    assert await provider.load_refresh_token(other, token.refresh_token) is None
    assert await provider.load_refresh_token(client, "smcp_rt_unknown") is None
    for rec in provider._state["refresh"].values():
        rec["expires_at"] = 0
    assert await provider.load_refresh_token(client, token.refresh_token) is None


async def test_an_expired_access_token_is_refused(provider: OwnerOAuthProvider) -> None:
    _client, token = await _signed_in(provider)
    access = await provider.load_access_token(token.access_token)
    assert access is not None
    assert access.resource == RESOURCE
    for rec in provider._state["access"].values():
        rec["expires_at"] = 0
    assert await provider.load_access_token(token.access_token) is None


async def test_revoking_a_refresh_token_revokes_its_access_token(
    provider: OwnerOAuthProvider,
) -> None:
    client, token = await _signed_in(provider)
    refresh = await provider.load_refresh_token(client, token.refresh_token)
    assert refresh is not None
    await provider.revoke_token(refresh)
    assert await provider.load_access_token(token.access_token) is None


async def test_expired_entries_are_dropped_on_save(provider: OwnerOAuthProvider) -> None:
    await _signed_in(provider)
    provider._state["rotated"]["old"] = {"client_id": "x", "expires_at": 0}
    provider._save()
    assert "old" not in json.loads(provider.state_path.read_text())["rotated"]


# ---------------- state on disk ----------------


@pytest.mark.parametrize("content", ["not json", "[]", '{"clients": [], "access": 3}'])
def test_a_damaged_state_file_starts_empty(
    tmp_path: Path, password_hash: str, content: str
) -> None:
    (tmp_path / "oauth-state.json").write_text(content)
    state = _provider(tmp_path, password_hash)._state
    assert state == {"clients": {}, "access": {}, "refresh": {}, "rotated": {}}


def test_a_bad_passphrase_hash_stops_the_provider(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown format"):
        _provider(tmp_path, "plain text")


async def test_a_failed_save_rolls_back_and_says_why(
    provider: OwnerOAuthProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(oauth.os, "replace", refuse)
    with pytest.raises(StateSaveError, match="Read-only file system"):
        await provider.register_client(_info(CALLBACK))
    assert provider._state["clients"] == {}
    assert [p.name for p in provider.state_path.parent.iterdir() if p.name.startswith(".")] == []


async def test_a_refused_chmod_or_audit_write_is_only_logged(
    provider: OwnerOAuthProvider,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(oauth.os, "fchmod", refuse)
    provider.audit_path = provider.state_path.parent  # a directory: the append fails
    await provider.register_client(_info(CALLBACK))
    assert provider.state_path.exists()
    assert "Cannot set mode 0600" in caplog.text
    assert "Cannot write the auth audit log" in caplog.text


# ---------------- the sign-in page ----------------


@pytest.fixture
def web(settings: HttpSettings) -> Iterator[TestClient]:
    with TestClient(build_app(make_test_config(), settings), base_url=f"https://{HOST}") as c:
        yield c


def _pending(web: TestClient) -> str:
    return start_sign_in(web, register(web), pkce())


def _post(web: TestClient, req: str, **data: str) -> Any:
    return web.post("/login", data={"req": req, **data}, follow_redirects=False)


def test_the_page_names_the_client_and_what_it_gets(web: TestClient) -> None:
    reply = web.get("/login", params={"req": _pending(web)})
    assert reply.status_code == 200
    assert "Claude" in reply.text
    assert "filestation (write)" in reply.text
    assert "Held back on this server: delete_files" in reply.text
    assert reply.headers["x-frame-options"] == "DENY"
    assert "form-action 'self'" in reply.headers["content-security-policy"]


def test_an_unknown_request_shows_the_expired_page(web: TestClient) -> None:
    assert web.get("/login", params={"req": "nope"}).status_code == 400
    assert _post(web, "nope", action="allow", passphrase=PASSPHRASE).status_code == 400


def test_deny_sends_access_denied_back_to_the_client(web: TestClient) -> None:
    req = _pending(web)
    reply = _post(web, req, action="deny")
    assert reply.status_code == 303
    query = parse_qs(urlparse(reply.headers["location"]).query)
    assert query == {"error": ["access_denied"], "state": ["st"]}
    assert _post(web, req, action="allow", passphrase=PASSPHRASE).status_code == 400


def test_three_wrong_passphrases_end_the_request(web: TestClient) -> None:
    req = _pending(web)
    for _ in range(2):
        reply = _post(web, req, action="allow", passphrase="wrong")
        assert reply.status_code == 403
        assert "Wrong passphrase." in reply.text
    reply = _post(web, req, action="allow", passphrase="wrong")
    assert reply.status_code == 403
    assert "Too many wrong passphrases" in reply.text
    assert _post(web, req, action="allow", passphrase=PASSPHRASE).status_code == 400


def test_a_locked_source_cannot_sign_in_even_with_the_passphrase(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lockout_mod, "LOCKOUT_FAILURES", 1)
    _post(web, _pending(web), action="allow", passphrase="wrong")
    reply = _post(web, _pending(web), action="allow", passphrase=PASSPHRASE)
    assert reply.status_code == 429
    assert "locked" in reply.text


def test_the_audit_log_records_each_step_without_secrets(
    web: TestClient, settings: HttpSettings
) -> None:
    req = _pending(web)
    _post(web, req, action="allow", passphrase="wrong")
    _post(web, req, action="allow", passphrase=PASSPHRASE)
    log = (settings.data_dir / "auth-log.jsonl").read_text()
    events = [json.loads(line)["event"] for line in log.splitlines()]
    assert events == ["client_registered", "sign_in_failed", "sign_in_ok"]
    assert PASSPHRASE not in log
    assert "wrong" not in log


async def test_a_request_that_vanished_mid_check_shows_the_expired_page(
    provider: OwnerOAuthProvider,
) -> None:
    assert provider._allow("gone", "1.2.3.4").status_code == 400
    assert provider._wrong_passphrase("gone", "1.2.3.4").status_code == 400
