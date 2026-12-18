"""Wrong passphrases per source: the lock, the overall ceiling, the record on disk, and the
address a request counts as coming from."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from mcp_synology.web import lockout as lockout_mod
from mcp_synology.web.lockout import (
    LOCKOUT_FAILURES,
    LOCKOUT_GLOBAL_FAILURES,
    LOCKOUT_WINDOW,
    Lockout,
    client_source,
    parse_trusted_proxies,
)

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_000_000.0


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "oauth-lockout.json"


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # _load drops entries older than the window, measured from time.time().
    monkeypatch.setattr(lockout_mod.time, "time", lambda: NOW)


def test_a_source_is_locked_after_five_failures_for_the_window(path: Path) -> None:
    lock = Lockout(path)
    for i in range(LOCKOUT_FAILURES - 1):
        lock.record("1.2.3.4", NOW + i)
        assert lock.wait("1.2.3.4", NOW + i) == 0
    lock.record("1.2.3.4", NOW + 10)
    assert lock.wait("1.2.3.4", NOW + 10) == pytest.approx(LOCKOUT_WINDOW - 10)
    assert lock.wait("5.6.7.8", NOW + 10) == 0
    assert lock.wait("1.2.3.4", NOW + LOCKOUT_WINDOW + 11) == 0
    assert lock.failures == {}


def test_past_the_overall_ceiling_only_sources_that_failed_are_locked(path: Path) -> None:
    lock = Lockout(path)
    for i in range(LOCKOUT_GLOBAL_FAILURES):
        lock.record(f"10.0.0.{i}", NOW + i)
    assert lock.wait("10.0.0.0", NOW + 30) > 0
    assert lock.wait("192.0.2.1", NOW + 30) == 0  # the owner, with no failure


def test_the_record_survives_a_restart_and_drops_old_entries(path: Path) -> None:
    lock = Lockout(path)
    for i in range(LOCKOUT_FAILURES):
        lock.record("1.2.3.4", NOW + i)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert Lockout(path).wait("1.2.3.4", NOW + 5) > 0
    data = json.loads(path.read_text())
    data["failures"]["old"] = [NOW - LOCKOUT_WINDOW - 1]
    path.write_text(json.dumps(data))
    assert "old" not in Lockout(path).failures


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"failures": []}', '{"failures": {"a": "x", "b": ["x"], "c": []}}'],
)
def test_a_damaged_record_starts_empty(path: Path, content: str) -> None:
    path.write_text(content)
    assert Lockout(path).failures == {}


def test_one_source_keeps_at_most_the_ceiling_of_entries(path: Path) -> None:
    lock = Lockout(path)
    for i in range(LOCKOUT_GLOBAL_FAILURES + 5):
        lock.record("1.2.3.4", NOW + i)
    assert len(lock.failures["1.2.3.4"]) == LOCKOUT_GLOBAL_FAILURES


def test_the_oldest_source_goes_when_there_are_too_many(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lockout_mod, "MAX_LOCKOUT_SOURCES", 2)
    lock = Lockout(path)
    for i, source in enumerate(("a", "b", "c")):
        lock.record(source, NOW + i)
    assert set(lock.failures) == {"b", "c"}


def test_a_failed_save_keeps_the_record_in_memory(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = Lockout(path)

    def refuse(*_args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(lockout_mod.os, "replace", refuse)
    for i in range(LOCKOUT_FAILURES):
        lock.record("1.2.3.4", NOW + i)
    assert lock.wait("1.2.3.4", NOW + 5) > 0
    assert not path.exists()
    assert [p for p in path.parent.iterdir() if p.name.startswith(".oauth-lockout.")] == []


def test_a_refused_chmod_still_saves(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(lockout_mod.os, "fchmod", refuse)
    Lockout(path).record("1.2.3.4", NOW)
    assert "1.2.3.4" in json.loads(path.read_text())["failures"]


def test_trusted_proxies_skip_what_is_not_a_network(caplog: pytest.LogCaptureFixture) -> None:
    nets = parse_trusted_proxies("127.0.0.1/32, ,nonsense,::1")
    assert [str(n) for n in nets] == ["127.0.0.1/32", "::1/128"]
    assert "nonsense" in caplog.text


def _request(peer: str | None, forwarded: str = "") -> Any:
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer) if peer else None, headers=headers)


TRUSTED = parse_trusted_proxies("127.0.0.1/32,::1/128")


@pytest.mark.parametrize(
    ("peer", "forwarded", "source"),
    [
        ("127.0.0.1", "6.6.6.6, 203.0.113.9", "203.0.113.9"),  # right-most, from the proxy
        ("127.0.0.1", "203.0.113.9:4444", "203.0.113.9"),
        ("127.0.0.1", "[2001:db8::1]:443", "2001:db8::/64"),
        ("127.0.0.1", "not an address", "127.0.0.1"),
        ("127.0.0.1", "", "127.0.0.1"),
        ("198.51.100.7", "203.0.113.9", "198.51.100.7"),  # untrusted peer: header ignored
        ("::ffff:198.51.100.7", "", "198.51.100.7"),
        ("2001:db8:1:2:3:4:5:6", "", "2001:db8:1:2::/64"),
        (None, "203.0.113.9", "unknown"),
        ("testclient", "", "unknown"),
    ],
)
def test_the_source_of_a_request(peer: str | None, forwarded: str, source: str) -> None:
    assert client_source(_request(peer, forwarded), TRUSTED) == source


def test_the_save_is_atomic_with_no_temporary_file_left(path: Path) -> None:
    Lockout(path).record("1.2.3.4", NOW)
    assert sorted(os.listdir(path.parent)) == ["oauth-lockout.json"]
