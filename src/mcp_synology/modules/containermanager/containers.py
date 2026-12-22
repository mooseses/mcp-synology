"""Containers: list, details, logs, resource use, start/stop/restart, delete."""

from __future__ import annotations

import datetime
import re
import time
from typing import TYPE_CHECKING, Any

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode
from mcp_synology.core.formatting import (
    error_response,
    format_key_value,
    format_status,
    format_table,
    notes_block,
)
from mcp_synology.core.paging import check_range
from mcp_synology.modules.containermanager.helpers import (
    CONTAINER_API,
    LOG_API,
    RESOURCE_API,
    call,
    cell,
    compose_project,
    container_details,
    duration,
    labels_of,
    list_all_containers,
    optional,
    percent,
    pick_container,
    resolve_container,
    size,
)
from mcp_synology.modules.containermanager.own_server import refuse_own_container
from mcp_synology.modules.params import date_with_zone
from mcp_synology.modules.write_replies import read_back, unconfirmed

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# Docker's zero time, which DSM sends for a container that never stopped.
_ZERO_TIME = "0001-01-01T00:00:00Z"
_EPOCH_FLOOR = 1_000_000_000  # 2001: anything smaller in up_time is a count of seconds

CONTAINER_ACTIONS = ("start", "stop", "restart")


def _parse_time(value: object) -> float | None:
    """Docker's RFC 3339 time ('2025-05-25T17:57:06.296933361Z') as epoch seconds."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    text = value.rstrip("Z")
    head, _, frac = text.partition(".")
    if date_with_zone(head):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(head).replace(tzinfo=datetime.UTC)
    except ValueError:
        return None
    return parsed.timestamp() + (float(f"0.{frac[:6]}") if frac.isdigit() else 0.0)


def is_running(container: dict[str, Any]) -> bool:
    state = as_dict(container.get("State"))
    if isinstance(state.get("Running"), bool):
        return bool(state["Running"])
    return str(container.get("status", "")).lower() == "running"


def uptime(container: dict[str, Any], now: float) -> str:
    """How long a running container has been up, or '—'."""
    if not is_running(container):
        return "—"
    started = _parse_time(as_dict(container.get("State")).get("StartedAt"))
    if started is None:
        up = container.get("up_time")
        if isinstance(up, (int, float)) and not isinstance(up, bool) and up > 0:
            started = float(up) if up > _EPOCH_FLOOR else now - float(up)
    return duration(now - started) if started is not None else "—"


def status_text(container: dict[str, Any]) -> str:
    """'running', or 'exited (code 1)', with Docker's own wording when DSM sends it."""
    state = as_dict(container.get("State"))
    status = str(container.get("status") or state.get("Status") or "unknown")
    if not is_running(container) and isinstance(state.get("ExitCode"), int):
        status += f" (exit code {state['ExitCode']})"
    if state.get("Restarting") is True:
        status += ", restarting"
    if state.get("OOMKilled") is True:
        status += ", killed for lack of memory"
    return status


async def _resources(client: DsmClient, notes: list[str]) -> dict[str, dict[str, Any]]:
    data = await optional(client, RESOURCE_API, "get", None, notes, "CPU and memory")
    return {str(r.get("name")): r for r in dicts(as_dict(data).get("resources"))}


async def list_containers(client: DsmClient, *, status: str = "all") -> str:
    operation = "List containers"
    if status not in ("all", "running", "stopped"):
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: status must be all, running or stopped.",
            retryable=False,
            suggestion="Call list_containers again with status all, running or stopped.",
            param="status",
            value=status,
            valid=["all", "running", "stopped"],
        )
    containers = await list_all_containers(client, operation)
    notes: list[str] = []
    usage = await _resources(client, notes) if containers else {}
    now = time.time()
    rows = []
    for c in sorted(containers, key=lambda c: str(c.get("name"))):
        running = is_running(c)
        if (status == "running" and not running) or (status == "stopped" and running):
            continue
        use = usage.get(str(c.get("name")), {})
        rows.append(
            [
                cell(c.get("name")),
                status_text(c),
                uptime(c, now),
                cell(c.get("image")),
                cell(compose_project(c)),
                percent(use.get("cpu")) if running else "—",
                size(use.get("memory")) if running and use else "—",
            ]
        )
    running_count = sum(1 for c in containers if is_running(c))
    title = f"Containers ({running_count} of {len(containers)} running)"
    table = format_table(
        ["Name", "Status", "Up for", "Image", "Project", "CPU", "Memory"], rows, title=title
    )
    return table + notes_block(notes)


def _ports(details: dict[str, Any]) -> str:
    bindings = as_dict(as_dict(details.get("HostConfig")).get("PortBindings"))
    out = []
    for container_port, hosts in sorted(bindings.items()):
        for host in dicts(hosts):
            ip = host.get("HostIp") or "all addresses"
            out.append(f"{ip}:{host.get('HostPort')} → {container_port}")
    return ", ".join(out) or "none published"


def _mounts(details: dict[str, Any]) -> list[str]:
    return [
        f"{m.get('Source') or m.get('Name') or '?'} → {m.get('Destination')} "
        f"({'read-write' if m.get('RW') else 'read-only'})"
        for m in dicts(details.get("Mounts"))
    ]


def _networks(details: dict[str, Any]) -> str:
    networks = as_dict(as_dict(details.get("NetworkSettings")).get("Networks"))
    parts = [
        f"{name} ({net.get('IPAddress') or 'no address'})"
        for name, net in sorted(networks.items())
        if isinstance(net, dict)
    ]
    return ", ".join(parts) or cell(as_dict(details.get("HostConfig")).get("NetworkMode"))


def _env_names(details: dict[str, Any]) -> str:
    """Only the variables' names: their values often hold passwords and keys."""
    names = [
        str(item).split("=", 1)[0]
        for item in (as_dict(details.get("Config")).get("Env") or [])
        if isinstance(item, str)
    ]
    return ", ".join(names) or "none"


# An option or a variable whose name says its value is a credential (`--token x`,
# `--requirepass=x`, `DB_PASSWORD=x`). A space or a list's `', '` separates only an option from
# its value, and what follows a flag (`--no-auth --port`) is the next option.
_CREDENTIAL = r"[\w.-]{0,64}(?:pass|pwd|secret|token|key|credential|auth)[\w.-]{0,64}"
_COMMAND_SECRET = re.compile(
    rf"""(?ix)
    (?<![\w.-])
    ( {_CREDENTIAL}= | --?{_CREDENTIAL}(?:=|["']?,?\s+) )
    (?! --?[a-z] | ["']-)
    (?: "[^"]*"? | '[^']*'? | [^\s"',\]]+ )
    """
)


def _command(value: object) -> str:
    """A container's command with credentials masked by the names of their options. A short
    option's (`-p x`) isn't: nothing tells it from any other value."""
    return _COMMAND_SECRET.sub(r"\1***", cell(value))


async def get_container(client: DsmClient, name: str) -> str:
    operation = "Get container"
    listed = await resolve_container(client, operation, name)
    data = as_dict(
        await call(client, operation, CONTAINER_API, "get", {"name": dsm_str(listed["name"])})
    )
    details = as_dict(data.get("details")) or listed
    profile = as_dict(data.get("profile"))
    state = as_dict(details.get("State"))
    host = as_dict(details.get("HostConfig"))
    policy = as_dict(host.get("RestartPolicy"))
    now = time.time()
    merged = {**listed, **details}
    pairs = [
        ("Name", cell(listed.get("name"))),
        ("Status", status_text(merged)),
        ("Up for", uptime(merged, now)),
        ("Started", cell(state.get("StartedAt"))),
        (
            "Finished",
            cell(state.get("FinishedAt")) if state.get("FinishedAt") != _ZERO_TIME else "—",
        ),
        ("Restart count", cell(details.get("RestartCount"))),
        ("Image", cell(listed.get("image") or as_dict(details.get("Config")).get("Image"))),
        ("Image ID", cell(details.get("Image"))),
        ("Container ID", cell(details.get("Id") or listed.get("id"))),
        ("Project", cell(compose_project(merged))),
        ("Created", cell(details.get("Created"))),
        ("Command", _command(listed.get("cmd") or details.get("exe_cmd"))),
        (
            "Restart policy",
            cell(policy.get("Name"))
            + (
                f" (at most {policy['MaximumRetryCount']} tries)"
                if policy.get("MaximumRetryCount")
                else ""
            ),
        ),
        ("Ports", _ports(details)),
        ("Networks", _networks(details)),
        ("Memory limit", size(host.get("Memory")) if host.get("Memory") else "none"),
        ("Privileged", "yes" if host.get("Privileged") else "no"),
        ("Environment variables", _env_names(details)),
    ]
    if profile.get("enable_restart_policy") is not None:
        pairs.append(("Auto-restart (DSM)", "on" if profile["enable_restart_policy"] else "off"))
    if state.get("Error"):
        pairs.append(("Last error", str(state["Error"])))
    text = format_key_value(pairs, title=f"Container {listed.get('name')}")
    mounts = _mounts(details)
    if mounts:
        text += "\n\nMounts:\n" + "\n".join(f"  {m}" for m in mounts)
    return (
        text
        + "\n\nOnly the environment variables' names are shown: their values often hold passwords."
    )


async def get_container_logs(
    client: DsmClient,
    name: str,
    *,
    limit: int = 100,
    offset: int = 0,
    keyword: str | None = None,
) -> str:
    operation = "Get container logs"
    check_range(operation, "limit", limit, 1, 1000)
    check_range(operation, "offset", offset, 0, None)
    listed = await resolve_container(client, operation, name)
    data = as_dict(
        await call(
            client,
            operation,
            LOG_API,
            "get",
            {
                "name": dsm_str(listed["name"]),
                "from": dsm_str(""),
                "to": dsm_str(""),
                "level": dsm_str(""),
                "keyword": dsm_str(keyword or ""),
                "sort_dir": dsm_str("DESC"),
                "offset": offset,
                "limit": limit,
            },
        )
    )
    logs = dicts(data.get("logs"))
    total = data.get("total")
    title = f"Logs of {listed.get('name')}"
    if not logs:
        found = f" matching {keyword!r}" if keyword else ""
        return f"{title}\n\nNo log lines{found}."
    # Fetched newest first, shown oldest first, as a terminal shows them.
    lines = [
        f"{cell(entry.get('created'))} {cell(entry.get('stream'))}: {entry.get('text', '')}"
        for entry in reversed(logs)
    ]
    shown_to = offset + len(logs)
    footer = f"Lines {offset + 1}–{shown_to} counting back from the newest"
    if isinstance(total, int):
        footer += f", of {total}"
        if shown_to < total:
            footer += f"; pass offset={shown_to} for older lines"
    return f"{title} (oldest first)\n\n" + "\n".join(lines) + f"\n\n{footer}."


async def get_container_usage(client: DsmClient) -> str:
    operation = "Get container usage"
    data = as_dict(await call(client, operation, RESOURCE_API, "get"))
    rows = [
        [cell(r.get("name")), percent(r.get("cpu")), size(r.get("memory")),
         percent(r.get("memoryPercent"))]
        for r in sorted(dicts(data.get("resources")), key=lambda r: str(r.get("name")))
    ]  # fmt: skip
    return (
        format_table(
            ["Name", "CPU", "Memory", "Memory (% of NAS)"], rows, title="Container resource use"
        )
        + "\n\nStopped containers show 0."
    )


async def control_container(client: DsmClient, name: str, action: str) -> str:
    operation = f"{action.capitalize()} container"
    if action not in CONTAINER_ACTIONS:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            "Control container failed: action must be start, stop or restart.",
            retryable=False,
            suggestion="Call control_container again with action start, stop or restart.",
            param="action",
            value=action,
            valid=list(CONTAINER_ACTIONS),
        )
    containers = await list_all_containers(client, operation)
    listed = pick_container(operation, containers, name)
    container = str(listed["name"])
    if action == "start" and is_running(listed):
        return format_status(f"{container} is already running; nothing was changed.")
    if action == "stop" and not is_running(listed):
        return format_status(f"{container} is already stopped; nothing was changed.")
    if action != "start":
        await refuse_own_container(client, operation, listed, containers)
    # A container's start isn't a background task: DSM answers once Docker has done it.
    await call(client, operation, CONTAINER_API, action, {"name": dsm_str(container)})
    after = await read_back(resolve_container(client, operation, container))
    if after is None:
        return unconfirmed(f"the {action} of {container}", "list_containers")
    done = {"start": "Started", "stop": "Stopped", "restart": "Restarted"}[action]
    return format_status(f"{done} {container}. Status now: {status_text(after)}.")


async def _project_of(client: DsmClient, operation: str, listed: dict[str, Any]) -> str:
    """The project a container belongs to, or ''. Refuses when DSM shows no labels at all:
    whether `Container list` carries them isn't captured (spec, open item 9), and a missing
    one must not read as "no project" before a delete."""
    if project := compose_project(listed):
        return project
    name = str(listed["name"])
    details = await container_details(client, operation, name)
    if labels_of(details) is None:
        error_response(
            ErrorCode.DSM_ERROR,
            f"{operation} failed: DSM didn't say whether {name} belongs to a project.",
            retryable=False,
            suggestion="Check with list_projects and get_project; a container of no project can "
            "be deleted in Container Manager.",
        )
    return compose_project(details)


async def delete_container(
    client: DsmClient, name: str, *, force: bool = False, keep_settings: bool = False
) -> str:
    operation = "Delete container"
    containers = await list_all_containers(client, operation)
    listed = pick_container(operation, containers, name)
    container = str(listed["name"])
    await refuse_own_container(client, operation, listed, containers)
    if is_running(listed) and not force:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: {container} is running.",
            retryable=False,
            param="force",
            value=force,
            suggestion="Stop it first with control_container, or pass force=true to remove it "
            "while it runs.",
        )
    if project := await _project_of(client, operation, listed):
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: {container} belongs to the project {project!r}.",
            retryable=False,
            param="name",
            value=name,
            suggestion="A project's containers are removed with the project (delete_project), "
            "or recreated with control_project action=build.",
        )
    await call(
        client,
        operation,
        CONTAINER_API,
        "delete",
        {
            "name": dsm_str(container),
            "force": "true" if force else "false",
            "preserve_profile": "true" if keep_settings else "false",
        },
    )
    kept = (
        " Its settings were kept, so it can be created again from the same image."
        if (keep_settings)
        else ""
    )
    return format_status(f"Deleted the container {container}.{kept}")
