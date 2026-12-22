"""Refusing to stop this server's own container, or what it's reached through."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

from mcp_synology.core import own_container
from mcp_synology.core.dsm_values import as_dict
from mcp_synology.core.errors import ErrorCode
from mcp_synology.core.formatting import error_response
from mcp_synology.modules.containermanager.helpers import (
    compose_project,
    container_details,
    list_all_containers,
)

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from mcp_synology.core.client import DsmClient


@dataclass
class OwnServer:
    """What on this NAS the server runs in: Docker IDs and Compose projects (case ignored, as
    Compose lower-cases a name that Container Manager keeps). Empty when it runs elsewhere."""

    ids: AbstractSet[str] = frozenset()
    projects: set[str] = field(default_factory=set)

    def __bool__(self) -> bool:
        return bool(self.ids)

    def holds(self, container_id: object) -> bool:
        return own_container.is_own(container_id, self.ids)


def _shared_network(details: dict[str, Any]) -> str:
    """The ID of the container whose network this one shares (the Tailscale sidecar), or ''."""
    mode = str(as_dict(details.get("HostConfig")).get("NetworkMode") or "")
    return mode.removeprefix("container:") if mode.startswith("container:") else ""


async def find_own_server(
    client: DsmClient, operation: str, containers: list[dict[str, Any]] | None = None
) -> OwnServer:
    """The server's own container and those it depends on. No call unless it runs in Docker."""
    ids = own_container.own_container_ids()
    if not ids:
        return OwnServer()
    if containers is None:
        containers = await list_all_containers(client, operation)
    own = [c for c in containers if own_container.is_own(c.get("id"), ids)]
    if not own:
        return OwnServer()  # in Docker on another machine
    found = OwnServer({str(c.get("id")) for c in own})
    for container in own:
        details = await container_details(client, operation, str(container["name"]))
        if network := _shared_network(details):
            found.ids = {*found.ids, network}
        if project := compose_project(details) or compose_project(container):
            found.projects.add(project.casefold())
    return found


async def refuse_own_container(
    client: DsmClient,
    operation: str,
    listed: dict[str, Any],
    containers: list[dict[str, Any]],
) -> None:
    """Refuse when ``listed`` is this server's container, its sidecar, or of their project."""
    own = await find_own_server(client, operation, containers)
    if not own:
        return
    name = str(listed["name"])
    if own.holds(listed.get("id")):
        _refuse(operation, name)
    if own.projects:
        # The list may leave the labels out (spec, open item 9).
        project = compose_project(listed) or compose_project(
            await container_details(client, operation, name)
        )
        if project.casefold() in own.projects:
            _refuse(operation, name)


async def refuse_own_project(client: DsmClient, operation: str, listed: dict[str, Any]) -> None:
    """Refuse when ``listed`` is the project this server or its sidecar runs in."""
    own = await find_own_server(client, operation)
    if not own:
        return
    ids = listed.get("containerIds")
    name = str(listed.get("name"))
    if name.casefold() in own.projects or any(
        own.holds(i) for i in (ids if isinstance(ids, list) else [])
    ):
        _refuse(operation, f"the project {name}")


def _refuse(operation: str, what: str) -> NoReturn:
    error_response(
        ErrorCode.NOT_SUPPORTED,
        f"{operation} failed: {what} runs this server, or the network it's reached through. "
        "Stopping it would cut this connection, and nothing here could start it again.",
        retryable=False,
        suggestion="The user can do this in Container Manager on the NAS itself.",
    )
