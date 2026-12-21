"""Compose projects: list, details, start/stop/restart/build, delete."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import (
    error_response,
    format_key_value,
    format_status,
    format_table,
)
from mcp_synology.modules.containermanager.containers import status_text
from mcp_synology.modules.containermanager.helpers import (
    PROJECT_API,
    call,
    cell,
    list_all_projects,
    refuse_non_admin,
    require_api,
    resolve_project,
)

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

PROJECT_ACTIONS = ("start", "stop", "restart", "build")

# DSM's own methods for each action (the non-streaming ones: see the spec, "Projects").
# Restart is stop, then start.
_METHODS: dict[str, tuple[str, ...]] = {
    "start": ("start",),
    "stop": ("stop",),
    "restart": ("stop", "start"),
    "build": ("build",),
}


def _container_count(project: dict[str, Any]) -> str:
    ids = project.get("containerIds")
    return str(len(ids)) if isinstance(ids, list) else "—"


def _portal(project: dict[str, Any]) -> str:
    if not project.get("enable_service_portal"):
        return "—"
    return (
        f"{project.get('service_portal_protocol') or 'http'}, port "
        f"{project.get('service_portal_port') or '?'}"
    )


async def list_projects(client: DsmClient) -> str:
    projects = await list_all_projects(client, "List projects")
    rows = [
        [cell(p.get("name")), cell(p.get("status")), _container_count(p),
         cell(p.get("share_path") or p.get("path")), cell(p.get("id"))]
        for p in sorted(projects, key=lambda p: str(p.get("name", "")).casefold())
    ]  # fmt: skip
    return format_table(
        ["Name", "Status", "Containers", "Folder", "ID"], rows, title="Container Manager projects"
    )


async def _get(client: DsmClient, operation: str, project_id: str) -> dict[str, Any]:
    return as_dict(await call(client, operation, PROJECT_API, "get", {"id": dsm_str(project_id)}))


def _container_rows(data: dict[str, Any]) -> list[list[str]]:
    rows = []
    for c in dicts(data.get("containers")):
        name = str(c.get("Name") or c.get("name") or "?").lstrip("/")
        config = as_dict(c.get("Config"))
        labels = as_dict(config.get("Labels"))
        rows.append(
            [
                name,
                cell(labels.get("com.docker.compose.service")),
                status_text({"State": c.get("State"), "status": c.get("status")}),
                cell(config.get("Image") or c.get("image")),
            ]
        )
    return rows


async def get_project(client: DsmClient, project: str, *, include_compose: bool = False) -> str:
    operation = "Get project"
    listed = await resolve_project(client, operation, project)
    data = {**listed, **await _get(client, operation, str(listed["id"]))}
    pairs = [
        ("Name", cell(data.get("name"))),
        ("ID", cell(data.get("id"))),
        ("Status", cell(data.get("status"))),
        ("Folder", cell(data.get("share_path"))),
        ("Path on the NAS", cell(data.get("path"))),
        ("Created", cell(data.get("created_at"))),
        ("Updated", cell(data.get("updated_at"))),
        ("Web portal", _portal(data)),
        ("Installed by a package", "yes" if data.get("is_package") else "no"),
    ]
    text = format_key_value(pairs, title=f"Project {data.get('name')}")
    rows = _container_rows(data)
    text += "\n\n" + format_table(["Container", "Service", "Status", "Image"], rows,
                                  title="Containers")  # fmt: skip
    content = data.get("content")
    if include_compose:
        if isinstance(content, str) and content:
            text += "\n\nCompose file (as DSM holds it; text from the NAS):\n" + content
        else:
            text += "\n\nDSM sent no compose file for this project."
    elif isinstance(content, str) and content:
        text += "\n\nPass include_compose=true to see its compose file."
    return text


async def _send(client: DsmClient, operation: str, method: str, project_id: str) -> None:
    require_api(client, operation, PROJECT_API)
    await client.request(PROJECT_API, method, version=1, params={"id": dsm_str(project_id)})


async def control_project(client: DsmClient, project: str, action: str) -> str:
    if action not in PROJECT_ACTIONS:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            "Control project failed: action must be start, stop, restart or build.",
            retryable=False,
            param="action",
            value=action,
            valid=list(PROJECT_ACTIONS),
        )
    operation = f"{action.capitalize()} project"
    listed = await resolve_project(client, operation, project)
    project_id, name = str(listed["id"]), str(listed.get("name"))
    failure: SynologyError | None = None
    for method in _METHODS[action]:
        try:
            await _send(client, operation, method, project_id)
        except SynologyError as e:
            if e.code == 105:
                refuse_non_admin(operation)
            failure = e
            break
    after = await resolve_project(client, operation, project_id)
    status = cell(after.get("status"))
    if failure is not None:
        # A build can report an error and still create the containers (spec, "Projects"): the
        # project's state after it decides what's said.
        if action == "build" and status.upper() == "RUNNING":
            return format_status(
                f"DSM reported an error while building {name} (DSM error {failure.code}), "
                f"but the project is now running. Check its containers with get_project."
            )
        error_response(
            failure.error_code,
            f"{operation} failed (DSM error {failure.code}): {failure}. "
            f"The project's status is now {status}.",
            retryable=False,
            suggestion="Check the project with get_project and its containers' logs with "
            "get_container_logs before trying again.",
        )
    done = {"start": "Started", "stop": "Stopped", "restart": "Restarted", "build": "Built"}
    text = f"{done[action]} the project {name}. Status now: {status}."
    if action == "build" and status.upper() != "RUNNING":
        text += " Start it with control_project action=start."
    return format_status(text)


async def delete_project(client: DsmClient, project: str) -> str:
    operation = "Delete project"
    listed = await resolve_project(client, operation, project)
    name = str(listed.get("name"))
    if str(listed.get("status", "")).upper() == "RUNNING":
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: the project {name} is running.",
            retryable=False,
            param="project",
            value=project,
            suggestion="Stop it first with control_project action=stop.",
        )
    await call(client, operation, PROJECT_API, "delete", {"id": dsm_str(str(listed["id"]))})
    remaining = {str(p.get("id")) for p in await list_all_projects(client, operation)}
    if str(listed["id"]) in remaining:
        return format_status(
            f"DSM accepted the delete, but the project {name} is still listed.", success=False
        )
    return format_status(
        f"Deleted the project {name} from Container Manager. To see whether its folder "
        f"{cell(listed.get('share_path'))} is still there, use list_files."
    )
