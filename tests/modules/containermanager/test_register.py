"""Container Manager's registration, and each tool called through the server."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
import respx
from mcp.server.mcpserver import MCPServer

from mcp_synology.modules import PermissionTier, RegisterContext
from mcp_synology.modules.containermanager import MODULE_INFO, instructions, register
from tests.modules.containermanager.dsm import FakeDsm, ok
from tests.modules.containermanager.fixtures import (
    APIS,
    CONTAINERS,
    IMAGES,
    LOGS,
    PROJECT,
    PROJECTS,
    container_details,
)

READ = {"list_containers", "get_container", "get_container_logs", "get_container_usage",
        "list_projects", "get_project", "list_images"}  # fmt: skip
WRITE = {"control_container", "control_project", "pull_image", "delete_container",
         "delete_project", "delete_image"}  # fmt: skip


def _server(allowed: set[str], client: object = None) -> MCPServer:
    server = MCPServer("test-cm")
    manager = MagicMock()
    manager.get_client = AsyncMock(return_value=client or MagicMock())
    register(RegisterContext(server, manager, allowed, {}, "test-nas"))
    return server


def test_module_info() -> None:
    tiers = {t.name: t.permission_tier for t in MODULE_INFO.tools}
    assert {n for n, t in tiers.items() if t is PermissionTier.READ} == READ
    assert {n for n, t in tiers.items() if t is PermissionTier.WRITE} == WRITE
    assert all("administrator" in t.description for t in MODULE_INFO.tools)
    deletes = [t for t in MODULE_INFO.tools if t.name.startswith("delete_")]
    # A build creates the containers again: what they stored outside their mounts is lost.
    deletes += [t for t in MODULE_INFO.tools if t.name == "control_project"]
    assert len(deletes) == 4
    assert all(t.annotations and t.annotations.destructive_hint for t in deletes)


def test_instructions() -> None:
    assert "control_project" not in instructions.section(writes=False)
    assert "Confirm with the user" in instructions.section(writes=True)


async def test_registers_only_allowed_tools() -> None:
    tools = await _server(READ).list_tools()
    assert {t.name for t in tools} == READ
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("list_containers", {}, "Containers (2 of 3 running)"),
        ("get_container", {"name": "web"}, "Container web"),
        ("get_container_logs", {"name": "web"}, "Logs of web"),
        ("get_container_usage", {}, "Container resource use"),
        ("list_projects", {}, "Container Manager projects"),
        ("get_project", {"project": "site", "include_compose": True}, "Project site"),
        ("list_images", {}, "Images (2)"),
        ("control_container", {"name": "web", "action": "restart"}, "Restarted web"),
        ("control_project", {"project": "site", "action": "start"}, "Started the project site"),
        ("pull_image", {"repository": "nginx"}, "nginx:latest"),
        ("delete_container", {"name": "plex"}, "Deleted the container plex"),
        ("delete_project", {"project": "Media"}, "Media"),
        ("delete_image", {"repository": "caddy", "tag": "alpine"}, "caddy:alpine"),
    ],
)
async def test_tool_through_the_server(name: str, args: dict[str, object], expected: str) -> None:
    c, p, i = "SYNO.Docker.Container", "SYNO.Docker.Project", "SYNO.Docker.Image"
    dsm = FakeDsm(
        APIS,
        {
            (c, "list"): ok(CONTAINERS), (c, "get"): container_details, (c, "restart"): ok(),
            (c, "delete"): ok(), ("SYNO.Docker.Container.Log", "get"): ok(LOGS),
            ("SYNO.Docker.Container.Resource", "get"): ok({"resources": []}),
            (p, "list"): ok(PROJECTS), (p, "get"): ok(PROJECT), (p, "start"): ok(),
            (p, "delete"): ok(), (i, "list"): ok(IMAGES), (i, "delete"): ok(),
            (i, "pull_start"): ok({"task_id": "T"}), (i, "pull_status"): ok({"finished": True}),
        },
    )  # fmt: skip
    with respx.mock:
        client = dsm.client()
        async with client:
            result = await _server(READ | WRITE, client).call_tool(name, args)
    assert expected in str(result)
    assert dsm.unmatched == []
