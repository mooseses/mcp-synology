"""Container Manager helpers: DSM calls, name and ID resolution, shared formatting.

Every ``SYNO.Docker.*`` API is a JSON-format API, so free text goes through ``dsm_str()``
and booleans as JSON (docs/specs/containermanager-module-spec.md). Every call is pinned to
v1, the version every client the spec draws on sends. Container Manager answers only DSM
administrators: a 105 is the account, never the session.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import httpx

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import (
    error_response,
    format_size,
    format_timestamp,
    synology_error_response,
)
from mcp_synology.core.transport_errors import failure

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

logger = logging.getLogger(__name__)

CONTAINER_API = "SYNO.Docker.Container"
RESOURCE_API = "SYNO.Docker.Container.Resource"
LOG_API = "SYNO.Docker.Container.Log"
PROJECT_API = "SYNO.Docker.Project"
IMAGE_API = "SYNO.Docker.Image"

ADMIN_SUGGESTION = (
    "Container Manager's APIs answer only DSM administrators. Configure this connection with "
    "an administrator account to use the containermanager tools."
)
NOT_INSTALLED_SUGGESTION = (
    "Check that Container Manager (DSM 7.2 and later; Docker on older DSM) is installed and "
    "running in Package Center."
)

# The label Docker Compose puts on each container it creates: the project it belongs to.
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"


def refuse_non_admin(operation: str) -> None:
    error_response(
        ErrorCode.PERMISSION_DENIED,
        f"{operation} failed: Container Manager needs a DSM administrator account.",
        retryable=False,
        suggestion=ADMIN_SUGGESTION,
    )


def require_api(client: DsmClient, operation: str, api: str) -> None:
    if api not in client.apis:
        error_response(
            ErrorCode.API_NOT_FOUND,
            f"{operation} failed: {api} isn't available on this NAS.",
            retryable=False,
            suggestion=NOT_INSTALLED_SUGGESTION,
        )


async def call(
    client: DsmClient,
    operation: str,
    api: str,
    method: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """A call the tool can't do without: any DSM error fails the tool. 105 names the
    administrator requirement."""
    require_api(client, operation, api)
    try:
        return await client.request(api, method, version=1, params=params)
    except SynologyError as e:
        if e.code == 105:
            refuse_non_admin(operation)
        synology_error_response(operation, e)


async def optional(
    client: DsmClient,
    api: str,
    method: str,
    params: dict[str, Any] | None,
    notes: list[str],
    label: str,
) -> Any:
    """A call a reply can do without: on any failure, a note instead of its part."""
    if api not in client.apis:
        notes.append(f"{label}: not available on this NAS")
        return None
    try:
        return await client.request(api, method, version=1, params=params)
    except SynologyError as e:
        logger.debug("%s %s/%s failed: %s", label, api, method, e)
        notes.append(f"{label}: couldn't be read ({failure(e)})")
        return None
    except httpx.TransportError as e:
        # The error's type only, never its text.
        logger.debug("%s %s/%s got no answer: %r", label, api, method, e)
        notes.append(f"{label}: no answer ({type(e).__name__})")
        return None


# --- containers ---------------------------------------------------------------------


async def list_all_containers(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    data = await call(
        client,
        operation,
        CONTAINER_API,
        "list",
        {"limit": -1, "offset": 0, "type": dsm_str("all")},
    )
    return dicts(as_dict(data).get("containers"))


def container_names(containers: list[dict[str, Any]]) -> list[str]:
    return sorted(str(c.get("name")) for c in containers if c.get("name"))


async def resolve_container(client: DsmClient, operation: str, name: str) -> dict[str, Any]:
    """The listed container ``name`` names, matched exactly (a leading ``/`` and Docker's
    ID, or its first 12 characters, are taken too). DSM addresses containers by name."""
    return pick_container(operation, await list_all_containers(client, operation), name)


def pick_container(operation: str, containers: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """``resolve_container`` in a list already read."""
    wanted = name.strip().lstrip("/")
    for c in containers:
        if str(c.get("name")) == wanted:
            return c
    if len(wanted) >= 12:
        for c in containers:
            if str(c.get("id") or "").startswith(wanted):
                return c
    valid = container_names(containers)
    error_response(
        ErrorCode.NOT_FOUND,
        f"{operation} failed: no container {name!r} in Container Manager.",
        retryable=False,
        param="name",
        value=name,
        valid=valid,
        suggestion="Use a name list_containers shows (names are case-sensitive).",
    )


async def container_details(client: DsmClient, operation: str, name: str) -> dict[str, Any]:
    """``Container get``'s ``details`` (Docker's inspect output), {} when DSM sends none."""
    data = await call(client, operation, CONTAINER_API, "get", {"name": dsm_str(name)})
    return as_dict(as_dict(data).get("details"))


def labels_of(container: dict[str, Any]) -> dict[str, Any] | None:
    """A container's Docker labels, from a listed container or its details; None when neither
    form of them is there, so "no labels" is never read into a reply that left them out."""
    if isinstance(container.get("Labels"), dict):
        return as_dict(container["Labels"])
    config = as_dict(container.get("Config"))
    # Docker writes a container without labels as `{}` or null.
    return as_dict(config["Labels"]) if "Labels" in config else None


def compose_project(container: dict[str, Any]) -> str:
    return str((labels_of(container) or {}).get(COMPOSE_PROJECT_LABEL) or "")


# --- projects -----------------------------------------------------------------------


async def list_all_projects(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    """``Project list``'s projects: DSM sends a dict keyed by project ID."""
    data = await call(client, operation, PROJECT_API, "list")
    if isinstance(data, dict):
        return [p for p in data.values() if isinstance(p, dict)]
    return dicts(data)


async def resolve_project(client: DsmClient, operation: str, project: str) -> dict[str, Any]:
    """The project ``project`` names: its name (case ignored when only one matches) or ID."""
    wanted = project.strip()
    projects = await list_all_projects(client, operation)
    for p in projects:
        if str(p.get("id")) == wanted or str(p.get("name")) == wanted:
            return p
    folded = [p for p in projects if str(p.get("name", "")).casefold() == wanted.casefold()]
    if len(folded) == 1:
        return folded[0]
    valid = sorted(str(p.get("name")) for p in projects if p.get("name"))
    error_response(
        ErrorCode.NOT_FOUND,
        f"{operation} failed: no project {project!r} in Container Manager.",
        retryable=False,
        param="project",
        value=project,
        valid=valid,
        suggestion="Use a name or ID list_projects shows.",
    )


# --- formatting ---------------------------------------------------------------------


def cell(value: object) -> str:
    """A table cell or a plain value; a missing one is "—", never "None"."""
    return "—" if value is None or value == "" else str(value)


def size(value: object) -> str:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return "—"
    return format_size(number) if number >= 0 else "—"


def epoch(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return format_timestamp(value)
    return "—"


def duration(seconds: float) -> str:
    """'3d 4h', '5h 12m', '42m', '18s'."""
    total = max(int(seconds), 0)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"


def percent(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.1f}%"
    return "—"
