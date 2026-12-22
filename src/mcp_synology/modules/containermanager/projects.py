"""Compose projects: list, details, start/stop/restart/build, delete."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import httpx

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import (
    error_response,
    format_key_value,
    format_status,
    format_table,
)
from mcp_synology.core.transport_errors import failure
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
from mcp_synology.modules.containermanager.own_server import refuse_own_project
from mcp_synology.modules.write_replies import read_back, unconfirmed

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# How long an action waits for DSM in all, under an MCP client's usual 60 s: Compose gives each
# container 10 s to stop, so the client's default 30 s is short for a project. A restart's
# start gets at least MIN_WAIT, even after a slow stop.
ACTION_WAIT = 45.0
MIN_WAIT = 10.0
# The request never reached DSM.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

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


def _compose_file(content: str) -> str:
    """The compose file with its lines back, each indented so none can pass for a line of the
    reply. Every reply's line breaks come escaped (`core/client/replies.py` `_loads`), and an
    escape can't be told from a real `\\n` in the file (`printf "a\\n"`), which breaks too;
    any other escape stays as it is."""
    lines = content.replace("\\r\\n", "\\n").rstrip().removesuffix("\\n").split("\\n")
    return "\n".join(f"  {line}" for line in lines)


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
            text += "\n\nCompose file (as DSM holds it; text from the NAS):\n" + _compose_file(
                content
            )
        else:
            text += "\n\nDSM sent no compose file for this project."
    elif isinstance(content, str) and content:
        text += "\n\nPass include_compose=true to see its compose file."
    return text


async def _is_stopped(client: DsmClient, operation: str, project_id: str) -> bool:
    after = await read_back(resolve_project(client, operation, project_id))
    return after is not None and str(after.get("status", "")).upper() == "STOPPED"


async def _run(
    client: DsmClient, operation: str, action: str, project_id: str
) -> tuple[str, SynologyError | httpx.TransportError] | None:
    """Send the action's methods; the one that failed with its error, or None."""
    require_api(client, operation, PROJECT_API)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ACTION_WAIT
    first = True
    for method in _METHODS[action]:
        wait = max(deadline - loop.time(), MIN_WAIT)
        params = {"id": dsm_str(project_id)}
        try:
            await client.request(PROJECT_API, method, version=1, params=params, read_timeout=wait)
        except SynologyError as e:
            if e.code == 105 and first:
                refuse_non_admin(operation)
            return method, e
        except httpx.TransportError as e:
            if first and isinstance(e, _NOT_SENT):
                raise  # nothing was changed: the server's own "couldn't be reached"
            # DSM may have stopped it all the same: then the restart goes on.
            if not (action == "restart" and method == "stop"
                    and await _is_stopped(client, operation, project_id)):  # fmt: skip
                return method, e
        first = False
    return None


def _failed_action(
    operation: str, action: str, name: str, status: str,
    method: str, error: SynologyError | httpx.TransportError,
) -> str:  # fmt: skip
    """The reply, or the error, for an action one of whose methods failed."""
    left = f"The project's status is now {status}."
    # A restart that stopped the project and didn't start it says so.
    start = "start it with control_project action=start"
    if isinstance(error, httpx.TransportError):
        text = (
            f"There was no answer to the {method} of the project {name} "
            f"({type(error).__name__}), so it may still be under way. {left}"
        )
        if action == "restart" and method == "stop":
            text += f" The restart's start hasn't been sent: once the project is stopped, {start}."
        elif method == "start":
            text += f" Check it with get_project; if it stays stopped, {start}."
        else:
            text += " Check it with get_project before trying again."
        return format_status(text, success=False)
    if action == "build" and status.upper() == "RUNNING":
        # A build can report an error and still create the containers (spec, "Projects"): the
        # project's state after it decides what's said.
        return format_status(
            f"DSM reported an error while building {name} ({failure(error)}), "
            f"but the project is now running. Check its containers with get_project."
        )
    if action == "restart" and method == "start":
        left += f" It was stopped for the restart: {start}."
    error_response(
        error.error_code,
        f"{operation} failed ({failure(error)}): {error}. {left}",
        retryable=False,
        suggestion="Check the project with get_project and its containers' logs with "
        "get_container_logs before trying again.",
    )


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
    if action != "start":
        await refuse_own_project(client, operation, listed)
    failed = await _run(client, operation, action, project_id)
    after = await read_back(resolve_project(client, operation, project_id))
    if failed is not None:
        status = "unknown (it couldn't be read)" if after is None else cell(after.get("status"))
        return _failed_action(operation, action, name, status, *failed)
    if after is None:
        return unconfirmed(f"the {action} of the project {name}", "get_project")
    status = cell(after.get("status"))
    done = {"start": "Started", "stop": "Stopped", "restart": "Restarted", "build": "Built"}
    text = f"{done[action]} the project {name}. Status now: {status}."
    if action == "build" and status.upper() != "RUNNING":
        text += " Start it with control_project action=start."
    return format_status(text)


async def delete_project(client: DsmClient, project: str, *, delete_content: bool = False) -> str:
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
    await refuse_own_project(client, operation, listed)
    # Always sent: a published client's default for it is false, which removes the files.
    params = {
        "id": dsm_str(str(listed["id"])),
        "preserve_content": "false" if delete_content else "true",
    }
    await call(client, operation, PROJECT_API, "delete", params)
    remaining = await read_back(list_all_projects(client, operation))
    if remaining is None:
        return unconfirmed(f"the delete of the project {name}", "list_projects")
    if str(listed["id"]) in {str(p.get("id")) for p in remaining}:
        return format_status(
            f"DSM accepted the delete, but the project {name} is still listed.", success=False
        )
    asked = "DSM was asked to delete" if delete_content else "DSM was asked to keep"
    return format_status(
        f"Deleted the project {name} from Container Manager. {asked} the files in its folder "
        f"{cell(listed.get('share_path'))}: check with list_files."
    )
