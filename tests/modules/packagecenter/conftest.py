"""These tests run as a server that isn't in a container itself, wherever they really run."""

from __future__ import annotations

import pytest

from mcp_synology.core import own_container


@pytest.fixture(autouse=True)
def _not_in_a_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(own_container, "own_container_ids", lambda: frozenset())
