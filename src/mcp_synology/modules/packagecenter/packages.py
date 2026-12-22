"""Installed packages and the catalog: list, browse, start/stop, uninstall."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp_synology.core import own_container
from mcp_synology.core.dsm_values import as_dict, dsm_str
from mcp_synology.core.errors import ErrorCode
from mcp_synology.core.formatting import (
    error_response,
    format_status,
    format_table,
    notes_block,
)
from mcp_synology.core.paging import check_range
from mcp_synology.modules.packagecenter.helpers import (
    CONTROL_API,
    PACKAGE_API,
    UNINSTALL_API,
    call,
    catalog,
    catalog_or_note,
    display_name,
    find_installed,
    installed_packages,
    linked_packages,
    newer,
    other_sources,
    own_offer,
    package_id,
    source_of,
    status_of,
)
from mcp_synology.modules.write_replies import read_back, unconfirmed

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

PACKAGE_ACTIONS = ("start", "stop")

# Container Manager's package, and its name before DSM 7.2.
_CONTAINER_PACKAGES = ("ContainerManager", "Docker")


def _updates(installed: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, str]:
    """Installed ID → the version `update_package` would update it to."""
    found: dict[str, str] = {}
    for package in installed:
        offer = own_offer(rows, package)
        if offer is not None and newer(offer.get("version"), package.get("version")):
            found[package_id(package)] = str(offer.get("version"))
    return found


def _unproven_updates(installed: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[str]:
    """A note for each package with a newer catalog version `own_offer` doesn't take."""
    return [
        f"an update of {display_name(p)}: {', '.join(sources)} offers a newer version, but "
        "nothing shows it's by the installed package's own publisher"
        for p in sorted(installed, key=lambda p: display_name(p).casefold())
        if own_offer(rows, p) is None and (sources := other_sources(rows, p, newer_only=True))
    ]


async def list_packages(client: DsmClient, *, check_updates: bool = True) -> str:
    operation = "List packages"
    installed = await installed_packages(client, operation)
    notes: list[str] = []
    updates: dict[str, str] = {}
    if check_updates and installed:
        offered = await catalog_or_note(client, notes)
        if offered is not None:
            updates = _updates(installed, offered)
            notes += _unproven_updates(installed, offered)
    rows = [
        [display_name(p), package_id(p), str(p.get("version") or "—"), status_of(p),
         updates.get(package_id(p), "—") if check_updates else "not checked"]
        for p in sorted(installed, key=lambda p: display_name(p).casefold())
    ]  # fmt: skip
    title = f"Installed packages ({len(installed)}"
    title += f", {len(updates)} with an update)" if check_updates else ")"
    return format_table(["Name", "ID", "Version", "Status", "Update to"], rows, title=title) + (
        notes_block(notes)
    )


async def browse_packages(
    client: DsmClient,
    *,
    query: str | None = None,
    source: str | None = None,
    include_beta: bool = False,
    offset: int = 0,
    limit: int = 50,
) -> str:
    operation = "Browse packages"
    check_range(operation, "limit", limit, 1, 200)
    check_range(operation, "offset", offset, 0, None)
    rows = await catalog(client, operation)
    installed = {package_id(p): str(p.get("version") or "") for p in
                 await installed_packages(client, operation)}  # fmt: skip
    if not include_beta:
        rows = [r for r in rows if not r.get("beta")]
    if source:
        rows = [r for r in rows if source.casefold() in source_of(r).casefold()]
    if query:
        q = query.casefold()
        rows = [
            r for r in rows
            if q in package_id(r).casefold() or q in display_name(r).casefold()
            or q in str(r.get("desc") or "").casefold()
        ]  # fmt: skip
    rows.sort(key=lambda r: display_name(r).casefold())
    page = rows[offset : offset + limit]
    table_rows = []
    for r in page:
        pid = package_id(r)
        state = f"installed ({installed[pid]})" if pid in installed else "—"
        table_rows.append(
            [display_name(r), pid, str(r.get("version") or "—") + (" (beta)" if r.get("beta")
             else ""), source_of(r), state]
        )  # fmt: skip
    title = f"Package Center catalog ({len(rows)} matching)"
    text = format_table(["Name", "ID", "Version", "Source", "On this NAS"], table_rows,
                        title=title)  # fmt: skip
    if offset + len(page) < len(rows):
        text += f"\n\nMore: pass offset={offset + len(page)}."
    return text


async def _refuse_own_host(client: DsmClient, operation: str, pid: str, name: str) -> None:
    """Refuse to stop or remove Container Manager when this server runs in it, or runs in Docker
    and the NAS doesn't say whether it's here."""
    if pid not in _CONTAINER_PACKAGES or await own_container.on_this_nas(client) is False:
        return
    error_response(
        ErrorCode.NOT_SUPPORTED,
        f"{operation} failed: {name} runs this server's container (or may: this server runs in "
        "Docker, and the NAS's containers couldn't be read). Stopping it would cut this "
        "connection, and nothing here could start it again.",
        retryable=False,
        suggestion="The user can do this in Package Center on the NAS itself.",
    )


async def control_package(client: DsmClient, package: str, action: str) -> str:
    if action not in PACKAGE_ACTIONS:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            "Control package failed: action must be start or stop.",
            retryable=False,
            suggestion="Call control_package again with action start or stop.",
            param="action",
            value=action,
            valid=list(PACKAGE_ACTIONS),
        )
    operation = f"{action.capitalize()} package"
    target = find_installed(operation, await installed_packages(client, operation), package)
    pid, name = package_id(target), display_name(target)
    additional = as_dict(target.get("additional"))
    if additional.get("startable") is False:
        error_response(
            ErrorCode.NOT_SUPPORTED,
            f"{operation} failed: {name} can't be started or stopped on its own.",
            retryable=False,
            suggestion="Tell the user; DSM runs this package itself.",
        )
    if action == "stop":
        await _refuse_own_host(client, operation, pid, name)
    # A package's start isn't a background task: DSM answers once the package's own script
    # has run. The method is the action's name.
    await call(client, operation, CONTROL_API, action, {"id": dsm_str(pid)})
    after = await read_back(
        call(
            client, operation, PACKAGE_API, "get",
            {"id": dsm_str(pid), "additional": '["status"]'},
        )
    )  # fmt: skip
    if after is None:
        return unconfirmed(f"the {action} of {name}", "list_packages")
    done = "Started" if action == "start" else "Stopped"
    return format_status(f"{done} {name}. Status now: {status_of(as_dict(after))}.")


async def uninstall_package(client: DsmClient, package: str) -> str:
    operation = "Uninstall package"
    installed = await installed_packages(client, operation)
    target = find_installed(operation, installed, package)
    pid, name = package_id(target), display_name(target)
    # Whether `dependent_packages` holds what a package needs or what needs it isn't captured
    # (spec, open item 5), so a link refuses whichever of the two names the other.
    names = linked_packages(target, "dependent_packages")
    linked = [
        display_name(p) for p in installed
        if package_id(p) != pid
        and (package_id(p) in names or pid in linked_packages(p, "dependent_packages"))
    ]  # fmt: skip
    if linked:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: DSM links {name} with {', '.join(sorted(linked))}, which may "
            "need it to run.",
            retryable=False,
            param="package",
            value=package,
            suggestion="DSM doesn't say which of them needs the other. The user can uninstall it "
            "in Package Center, which warns about packages that depend on it.",
        )
    await _refuse_own_host(client, operation, pid, name)
    await call(
        client, operation, UNINSTALL_API, "uninstall", {"id": dsm_str(pid), "dsm_apps": '""'}
    )
    after = await read_back(installed_packages(client, operation))
    if after is None:
        return unconfirmed(f"the uninstall of {name}", "list_packages")
    if pid in {package_id(p) for p in after}:
        return format_status(
            f"DSM accepted the uninstall of {name}, but it's still listed: it may still be "
            "under way. Check list_packages in a while.",
            success=False,
        )
    return format_status(f"Uninstalled {name}.")
