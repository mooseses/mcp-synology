"""The files `deploy/http` ships agree with the server's defaults and with docs/http.md."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from mcp_synology.web.settings import DEFAULT_WITHHELD_TOOLS

ROOT = Path(__file__).resolve().parents[2]


def test_the_shipped_config_needs_no_administrator() -> None:
    """docs/http.md section 2 creates an account outside `administrators`."""
    text = (ROOT / "deploy/http/config.yaml").read_text(encoding="utf-8")
    modules = yaml.safe_load(text)["modules"]
    assert {name for name, m in modules.items() if m["enabled"]} == {"filestation"}
    assert modules["filestation"]["permission"] == "read"


def test_the_env_example_lists_every_default() -> None:
    text = (ROOT / "deploy/http/env.example").read_text(encoding="utf-8")
    (value,) = re.findall(r"(?m)^# HTTP_WITHHELD_TOOLS=(\S+)$", text)
    assert set(value.split(",")) == DEFAULT_WITHHELD_TOOLS


def test_the_guides_example_only_drops_deleting_and_restoring() -> None:
    text = (ROOT / "docs/http.md").read_text(encoding="utf-8")
    (value,) = re.findall(r"`HTTP_WITHHELD_TOOLS=([^`\s]+)`", text)
    assert set(value.split(",")) == DEFAULT_WITHHELD_TOOLS - {
        "delete_files",
        "restore_from_recycle_bin",
    }
