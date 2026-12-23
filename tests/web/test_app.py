"""The web app end to end: Claude's OAuth flow from registration to a tools/list call, the
Host check, the liveness route, and what the HTTP transport holds back."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from mcp_synology.web import app as app_mod
from mcp_synology.web.app import access_note, build_app
from mcp_synology.web.settings import HttpSettings
from tests.conftest import make_test_config
from tests.web.conftest import HOST, ISSUER, MCP_HEADERS, RESOURCE, sign_in

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mcp_synology.core.config.models import AppConfig

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def _client(config: AppConfig, settings: HttpSettings) -> TestClient:
    return TestClient(build_app(config, settings), base_url=f"https://{HOST}")


@pytest.fixture
def client(settings: HttpSettings) -> Iterator[TestClient]:
    with _client(make_test_config(), settings) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {**MCP_HEADERS, "authorization": f"Bearer {token}"}


def _tools(client: TestClient, token: str) -> list[str]:
    reply = client.post("/mcp", json=LIST, headers=_bearer(token))
    assert reply.status_code == 200, reply.text
    return [tool["name"] for tool in reply.json()["result"]["tools"]]


def test_mcp_without_a_token_is_refused_with_where_to_sign_in(client: TestClient) -> None:
    reply = client.post("/mcp", json=LIST, headers=MCP_HEADERS)
    assert reply.status_code == 401
    assert "/.well-known/oauth-protected-resource/mcp" in reply.headers["www-authenticate"]
    meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == RESOURCE
    assert meta["authorization_servers"] == [ISSUER]
    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["registration_endpoint"] == f"{ISSUER}/register"
    assert server["code_challenge_methods_supported"] == ["S256"]


def test_the_whole_sign_in_ends_in_a_working_mcp_session(client: TestClient) -> None:
    token = sign_in(client)
    assert token["access_token"].startswith("smcp_at_")
    assert token["scope"] == "synology"
    reply = client.post("/mcp", json=INIT, headers=_bearer(token["access_token"]))
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("application/json")
    instructions = reply.json()["result"]["instructions"]
    held = instructions.split("PERMISSIONS:", 1)[1]
    assert "Held back over HTTP: " in held
    assert "delete_files" in held.split("Held back over HTTP: ", 1)[1]
    tools = _tools(client, token["access_token"])
    assert "list_files" in tools
    assert "create_folder" in tools  # the test config grants write
    for held in ("delete_files", "restore_from_recycle_bin", "upload_file", "download_file"):
        assert held not in tools
    assert "read_file_content" in tools  # how a remote client gets a file, download_file held


def test_a_discovery_tool_names_the_held_back_tools_apart_from_permission(
    client: TestClient,
) -> None:
    """#904's description rule over HTTP: the tools HTTP holds back aren't put down to
    `permission: write`, which the test config already grants."""
    token = sign_in(client)["access_token"]
    reply = client.post("/mcp", json=LIST, headers=_bearer(token))
    tools = {t["name"]: t for t in reply.json()["result"]["tools"]}
    description = tools["list_shares"]["description"]
    assert "Held back over HTTP: " in description
    assert "delete_files" in description.split("Held back over HTTP: ", 1)[1]
    assert "write-only here" not in description
    assert "set `permission: write`" not in description


def test_a_refreshed_token_works_and_the_old_one_does_not(client: TestClient) -> None:
    first = sign_in(client)
    reply = client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": first["refresh_token"],
            "client_id": first["client_id"],
        },
    )
    assert reply.status_code == 200, reply.text
    second = reply.json()
    assert _tools(client, second["access_token"])
    assert client.post("/mcp", json=LIST, headers=_bearer(first["access_token"])).status_code == 401


def test_a_revoked_token_stops_working(client: TestClient) -> None:
    token = sign_in(client)
    reply = client.post(
        "/revoke",
        data={
            "token": token["access_token"],
            "client_id": token["client_id"],
            "client_secret": "",  # the SDK's form model requires the field
        },
    )
    assert reply.status_code == 200
    assert client.post("/mcp", json=LIST, headers=_bearer(token["access_token"])).status_code == 401


def test_a_token_survives_a_restart(settings: HttpSettings) -> None:
    with _client(make_test_config(), settings) as c:
        token = sign_in(c)["access_token"]
    with _client(make_test_config(), settings) as c:
        assert _tools(c, token)


def test_nothing_is_held_back_when_the_setting_says_none(settings: HttpSettings) -> None:
    with _client(make_test_config(), replace(settings, withheld_tools=frozenset())) as c:
        assert "delete_files" in _tools(c, sign_in(c)["access_token"])


@pytest.mark.parametrize("host", ["evil.example", "nas.example.ts.net.evil.example", ""])
def test_a_foreign_host_is_refused_on_every_route(client: TestClient, host: str) -> None:
    for path in ("/healthz", "/login", "/mcp", "/.well-known/oauth-authorization-server"):
        assert client.get(path, headers={"host": host}).status_code == 421


@pytest.mark.parametrize("host", [HOST, f"{HOST}:443", "localhost:8767", "127.0.0.1", "[::1]:8767"])
def test_this_server_s_names_pass_the_host_check(client: TestClient, host: str) -> None:
    reply = client.get("/healthz", headers={"host": host})
    assert reply.status_code == 200
    assert reply.text == "ok\n"
    assert reply.headers["cache-control"] == "no-store"


def test_a_websocket_to_a_foreign_host_is_closed(client: TestClient) -> None:
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect("/mcp", headers={"host": "evil.example"}),
    ):
        pass
    assert closed.value.code == 1008


def test_a_local_server_with_no_sign_in_answers_without_a_token() -> None:
    settings = HttpSettings()
    with TestClient(build_app(make_test_config(), settings), base_url="http://localhost") as c:
        reply = c.post("/mcp", json=LIST, headers=MCP_HEADERS)
        assert reply.status_code == 200
        assert c.get("/login").status_code == 404


def test_a_state_file_that_cannot_be_written_answers_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp_synology.web import oauth

    def refuse(*_args: Any) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(oauth.os, "replace", refuse)
    reply = client.post(
        "/register",
        json={
            "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert reply.status_code == 503
    assert reply.json()["error"] == "temporarily_unavailable"
    assert "Read-only file system" in reply.json()["error_description"]


def test_the_access_note_names_each_module_and_what_is_held_back() -> None:
    note = access_note(make_test_config(), frozenset({"delete_files", "not_a_tool"}))
    assert note.startswith("Use the NAS through this server's tools: filestation (write).")
    assert note.endswith("Held back on this server: delete_files.")
    assert "Held back" not in access_note(make_test_config(), frozenset())


def test_host_only_strips_the_port() -> None:
    assert app_mod._host_only("[::1]:80") == "::1"
    assert app_mod._host_only("[::1") == "[::1"
    assert app_mod._host_only("Example.COM:443") == "example.com"
    assert app_mod._host_only("2001:db8::1") == "2001:db8::1"


def test_serving_a_default_withheld_tool_is_warned_about(
    settings: HttpSettings, caplog: pytest.LogCaptureFixture
) -> None:
    """HTTP_WITHHELD_TOOLS replaces the whole default list, so a list written before a tool
    joined the defaults serves that tool."""
    build_app(make_test_config(), settings)
    assert "HTTP_WITHHELD_TOOLS" not in caplog.text
    build_app(
        make_test_config(), replace(settings, withheld_tools=frozenset({"upload_file", "rename"}))
    )
    (warning,) = [r for r in caplog.records if "HTTP_WITHHELD_TOOLS" in r.getMessage()]
    assert warning.levelname == "WARNING"
    text = warning.getMessage()
    assert "delete_files" in text and "download_file" in text
    assert "upload_file" not in text  # held back
    assert "delete_container" not in text  # its module isn't enabled
