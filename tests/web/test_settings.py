"""The HTTP settings: reading the environment, and refusing to start a public server without
the sign-in layer."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_synology.web.settings import DEFAULT_WITHHELD_TOOLS, HttpSettings
from tests.web.conftest import HOST, ISSUER


def test_with_nothing_set_it_is_a_local_server_with_no_sign_in() -> None:
    settings = HttpSettings.from_env({})
    assert settings.listen_host == "127.0.0.1"
    assert settings.listen_port == 8767
    assert not settings.auth_enabled
    assert settings.resource_url == ""
    assert settings.withheld_tools == DEFAULT_WITHHELD_TOOLS
    assert settings.data_dir == Path("data")
    assert settings.problems() == []


def test_deleting_and_changing_software_are_held_back_by_default() -> None:
    assert {
        "delete_files", "restore_from_recycle_bin", "upload_file", "download_file",
        "delete_container", "delete_project", "delete_image",
        "delete_container_image", "delete_unused_images", "delete_image_registry",
        "delete_container_network", "delete_container_project",
        "install_package", "uninstall_package", "add_package_source", "delete_package_source",
    } == DEFAULT_WITHHELD_TOOLS  # fmt: skip


def test_every_variable_is_read(tmp_path: Path) -> None:
    settings = HttpSettings.from_env(
        {
            "LISTEN_HOST": "0.0.0.0",
            "LISTEN_PORT": "9000",
            "PUBLIC_HOSTS": f"{HOST.upper()}, other.example",
            "OAUTH_ISSUER_URL": f"{ISSUER}/",
            "OWNER_PASSWORD_HASH": " h ",
            "ACCESS_TOKEN_TTL": "600",
            "REFRESH_TOKEN_TTL": "7200",
            "OAUTH_ALLOW_LOOPBACK_REDIRECTS": "off",
            "OAUTH_EXTRA_REDIRECT_URIS": "https://a.example/cb,https://b.example/cb",
            "OAUTH_TRUSTED_PROXIES": "10.0.0.0/8",
            "DATA_DIR": str(tmp_path),
            "HTTP_WITHHELD_TOOLS": "delete_files, rename",
        }
    )
    assert settings.listen_host == "0.0.0.0"
    assert settings.listen_port == 9000
    assert settings.public_hosts == (HOST, "other.example")
    assert settings.issuer_url == ISSUER
    assert settings.resource_url == f"{ISSUER}/mcp"
    assert settings.password_hash == "h"
    assert (settings.access_ttl, settings.refresh_ttl) == (600, 7200)
    assert settings.allow_loopback_redirects is False
    assert settings.extra_redirect_uris == ("https://a.example/cb", "https://b.example/cb")
    assert settings.trusted_proxies == "10.0.0.0/8"
    assert settings.data_dir == tmp_path
    assert settings.withheld_tools == {"delete_files", "rename"}
    assert settings.allowed_hosts >= {HOST, "other.example", "localhost", "127.0.0.1", "::1"}


def test_none_holds_nothing_back() -> None:
    assert HttpSettings.from_env({"HTTP_WITHHELD_TOOLS": "none"}).withheld_tools == frozenset()


@pytest.mark.parametrize(
    ("env", "problem"),
    [
        ({"LISTEN_PORT": "eighty"}, "LISTEN_PORT must be a whole number"),
        ({"LISTEN_PORT": "70000"}, "LISTEN_PORT must be between 1 and 65535"),
        ({"ACCESS_TOKEN_TTL": "5"}, "ACCESS_TOKEN_TTL must be between"),
        ({"REFRESH_TOKEN_TTL": "60"}, "REFRESH_TOKEN_TTL must be between"),
        ({"OAUTH_ALLOW_LOOPBACK_REDIRECTS": "maybe"}, "must be true or false"),
        ({"LISTEN_HOST": "0.0.0.0"}, "OAUTH_ISSUER_URL must be set"),
        ({"PUBLIC_HOSTS": HOST}, "a public host requires the sign-in layer"),
    ],
)
def test_a_bad_or_unsafe_value_is_a_problem(env: dict[str, str], problem: str) -> None:
    problems = HttpSettings.from_env(env).problems()
    assert any(problem in p for p in problems), problems


def test_the_true_spellings_turn_a_flag_on() -> None:
    for value in ("1", "true", "YES", "on"):
        env = {"OAUTH_ALLOW_LOOPBACK_REDIRECTS": value}
        assert HttpSettings.from_env(env).allow_loopback_redirects is True


def test_complete_sign_in_settings_pass(settings: HttpSettings) -> None:
    assert settings.problems() == []


def _auth(settings: HttpSettings, **changes: object) -> list[str]:
    from dataclasses import replace

    return replace(settings, **changes).problems()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"issuer_url": f"{ISSUER}/path"}, "must look like https://host"),
        ({"issuer_url": "ftp://nas.example.ts.net"}, "must look like https://host"),
        ({"issuer_url": f"http://{HOST}"}, "must use https unless it is localhost"),
        ({"issuer_url": "https://elsewhere.example"}, "must also be listed in PUBLIC_HOSTS"),
        ({"password_hash": ""}, "OWNER_PASSWORD_HASH is required"),
        ({"password_hash": "plain"}, "unknown format"),
        ({"data_dir": Path("/nonexistent/dir")}, "DATA_DIR /nonexistent/dir is not writable"),
    ],
)
def test_sign_in_settings_that_cannot_work_are_problems(
    settings: HttpSettings, changes: dict[str, object], problem: str
) -> None:
    problems = _auth(settings, **changes)
    assert any(problem in p for p in problems), problems


def test_http_on_localhost_is_allowed_for_testing(settings: HttpSettings) -> None:
    assert _auth(settings, issuer_url="http://localhost:8767", listen_host="127.0.0.1") == []
