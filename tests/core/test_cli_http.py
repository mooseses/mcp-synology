"""`serve --transport http` and `hash-password`: the settings are checked before anything
starts, and the passphrase hash is made from two matching entries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from mcp_synology.cli import main
from mcp_synology.web.passphrase import verify_passphrase
from tests.conftest import make_test_config

if TYPE_CHECKING:
    from pathlib import Path

_HTTP_VARS = (
    "LISTEN_HOST",
    "LISTEN_PORT",
    "PUBLIC_HOSTS",
    "OAUTH_ISSUER_URL",
    "OWNER_PASSWORD_HASH",
    "DATA_DIR",
    "HTTP_WITHHELD_TOOLS",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _HTTP_VARS:
        monkeypatch.delenv(name, raising=False)


def test_serve_help_offers_both_transports() -> None:
    result = CliRunner().invoke(main, ["serve", "--help"])
    assert result.exit_code == 0
    assert "[stdio|http]" in result.output


def test_a_public_listener_without_sign_in_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LISTEN_HOST", "0.0.0.0")
    monkeypatch.setenv("LISTEN_PORT", "eighty")
    result = CliRunner().invoke(main, ["serve", "--transport", "http"])
    assert result.exit_code == 2
    assert "Configuration error: LISTEN_PORT must be a whole number" in result.output
    assert "OAUTH_ISSUER_URL must be set" in result.output


def test_good_settings_serve_the_loaded_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: list[Any] = []
    config = make_test_config()
    import sys

    monkeypatch.setattr(sys.modules["mcp_synology.cli.main"], "load_or_exit", lambda _p: config)
    monkeypatch.setattr(
        "mcp_synology.web.app.run", lambda cfg, settings: served.append((cfg, settings))
    )
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(main, ["serve", "--transport", "http", "-c", "x.yaml"])
    assert result.exit_code == 0, result.output
    assert served[0][0] is config
    assert served[0][1].listen_port == 8767


def _answers(monkeypatch: pytest.MonkeyPatch, *entries: str) -> None:
    it = iter(entries)
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": next(it))


def test_hash_password_prints_a_hash_of_the_passphrase(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, "a long owner passphrase", "a long owner passphrase")
    result = CliRunner().invoke(main, ["hash-password"])
    assert result.exit_code == 0, result.output
    stored = result.output.strip().splitlines()[-1]
    assert verify_passphrase("a long owner passphrase", stored)


@pytest.mark.parametrize(
    "entries", [("a long owner passphrase", "another passphrase!!"), ("short", "short")]
)
def test_hash_password_refuses_a_mismatch_or_a_short_passphrase(
    monkeypatch: pytest.MonkeyPatch, entries: tuple[str, str]
) -> None:
    _answers(monkeypatch, *entries)
    result = CliRunner().invoke(main, ["hash-password"])
    assert result.exit_code == 1
    assert "shorter than 16 characters" in result.output
