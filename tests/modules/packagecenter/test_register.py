"""Package Center's registration, and each tool called through the server."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
import respx
from mcp.server.mcpserver import MCPServer

from mcp_synology.modules import PermissionTier, RegisterContext
from mcp_synology.modules.packagecenter import MODULE_INFO, instructions, register
from tests.modules.containermanager.dsm import FakeDsm, ok
from tests.modules.packagecenter.fixtures import APIS, CATALOG, FEEDS, INSTALLED

READ = {"list_packages", "browse_packages", "list_package_sources"}
WRITE = {"control_package", "update_package", "install_package", "uninstall_package",
         "add_package_source", "delete_package_source"}  # fmt: skip


def _server(allowed: set[str], client: object = None) -> MCPServer:
    server = MCPServer("test-pc")
    manager = MagicMock()
    manager.get_client = AsyncMock(return_value=client or MagicMock())
    register(RegisterContext(server, manager, allowed, {}, "test-nas"))
    return server


def test_module_info() -> None:
    tiers = {t.name: t.permission_tier for t in MODULE_INFO.tools}
    assert {n for n, t in tiers.items() if t is PermissionTier.READ} == READ
    assert {n for n, t in tiers.items() if t is PermissionTier.WRITE} == WRITE
    assert all("administrator" in t.description for t in MODULE_INFO.tools)


def test_instructions() -> None:
    assert "Confirm" not in instructions.section(writes=False)
    assert "Confirm with the user" in instructions.section(writes=True)


async def test_registers_only_allowed_tools() -> None:
    assert {t.name for t in await _server(READ).list_tools()} == READ


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("list_packages", {}, "Installed packages"),
        ("browse_packages", {"query": "jelly"}, "Jellyfin"),
        ("list_package_sources", {}, "SynoCommunity"),
        ("control_package", {"package": "ContainerManager", "action": "start"}, "Started"),
        ("update_package", {"package": "ContainerManager"}, "up to date"),
        ("install_package", {"package": "tvheadend"}, "already installed"),
        ("uninstall_package", {"package": "PlexMediaServer"}, "Plex"),
        (
            "add_package_source",
            {"name": "a", "url": "https://packages.synocommunity.com"},
            "already",
        ),
        ("delete_package_source", {"source": "SynoCommunity"}, "packages.synocommunity.com"),
    ],
)
async def test_tool_through_the_server(name: str, args: dict[str, object], expected: str) -> None:
    dsm = FakeDsm(
        APIS,
        {
            ("SYNO.Core.Package", "list"): ok(INSTALLED),
            ("SYNO.Core.Package", "get"): ok({"additional": {"status": "running"}}),
            ("SYNO.Core.Package.Server", "list"): ok(CATALOG),
            ("SYNO.Core.Package.Feed", "list"): ok(FEEDS),
            ("SYNO.Core.Package.Feed", "delete"): ok(),
            ("SYNO.Core.Package.Control", "start"): ok(),
            ("SYNO.Core.Package.Uninstallation", "uninstall"): ok(),
        },
    )
    with respx.mock:
        client = dsm.client()
        async with client:
            result = await _server(READ | WRITE, client).call_tool(name, args)
    assert expected in str(result)
    assert dsm.unmatched == []
