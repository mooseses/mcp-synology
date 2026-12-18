"""Shared pieces for the HTTP transport's tests: one passphrase hash (scrypt is slow on
purpose), settings for a public host, and a test client that has gone through the sign-in."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

import pytest

from mcp_synology.web.passphrase import hash_passphrase
from mcp_synology.web.settings import HttpSettings

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient

PASSPHRASE = "correct horse battery staple"
HOST = "nas.example.ts.net"
ISSUER = f"https://{HOST}"
RESOURCE = f"{ISSUER}/mcp"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
MCP_HEADERS = {"accept": "application/json, text/event-stream"}


@pytest.fixture(scope="session")
def password_hash() -> str:
    return hash_passphrase(PASSPHRASE)


@pytest.fixture
def settings(tmp_path: Path, password_hash: str) -> HttpSettings:
    return HttpSettings(
        listen_host="0.0.0.0",
        public_hosts=(HOST,),
        issuer_url=ISSUER,
        password_hash=password_hash,
        data_dir=tmp_path,
    )


@dataclass
class Pkce:
    verifier: str
    challenge: str


def pkce() -> Pkce:
    verifier = secrets.token_urlsafe(40)
    digest = hashlib.sha256(verifier.encode()).digest()
    return Pkce(verifier, base64.urlsafe_b64encode(digest).decode().rstrip("="))


def register(client: TestClient, redirect_uri: str = CALLBACK) -> str:
    reply = client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "client_name": "Claude",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert reply.status_code == 201, reply.text
    return str(reply.json()["client_id"])


def start_sign_in(client: TestClient, client_id: str, code: Pkce, **extra: str) -> str:
    """The `req` value of the sign-in page that /authorize sends the browser to."""
    reply = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_challenge": code.challenge,
            "code_challenge_method": "S256",
            "state": "st",
            "resource": RESOURCE,
            **extra,
        },
        follow_redirects=False,
    )
    assert reply.status_code == 302, reply.text
    location = urlparse(reply.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{ISSUER}/login"
    return parse_qs(location.query)["req"][0]


def sign_in(client: TestClient) -> dict[str, str]:
    """Register, approve on the sign-in page and exchange the code: the token reply."""
    client_id = register(client)
    code = pkce()
    req = start_sign_in(client, client_id, code)
    reply = client.post(
        "/login",
        data={"req": req, "action": "allow", "passphrase": PASSPHRASE},
        follow_redirects=False,
    )
    assert reply.status_code == 303, reply.text
    query = parse_qs(urlparse(reply.headers["location"]).query)
    assert query["state"] == ["st"]
    token = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": CALLBACK,
            "client_id": client_id,
            "code_verifier": code.verifier,
            "resource": RESOURCE,
        },
    )
    assert token.status_code == 200, token.text
    return {**token.json(), "client_id": client_id}
