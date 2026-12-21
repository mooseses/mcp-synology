"""Installed packages and the catalog: list, browse, start/stop, uninstall."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
    newer,
    package_id,
    source_of,
    status_of,
)

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

PACKAGE_ACTIONS = ("start", "stop")


def _updates(installed: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, str]:
    """Installed ID → newest catalog version above it (stable releases only)."""
    found: dict[str, str] = {}
    versions = {package_id(p): str(p.get("version") or "") for p in installed}
    for row in rows:
        pid = package_id(row)
        if pid in versions and not row.get("beta") and newer(row.get("version"), versions[pid]):
            best = found.get(pid)
            if best is None or newer(row.get("version"), best):
                found[pid] = str(row.get("version"))
    return found


async def list_packages(client: DsmClient, *, check_updates: bool = True) -> str:
    operation = "List packages"
    installed = await installed_packages(client, operation)
    notes: list[str] = []
    updates: dict[str, str] = {}
    if check_updates and installed:
        offered = await catalog_or_note(client, notes)
        updates = _updates(installed, offered) if offered is not None else {}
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


async def control_package(client: DsmClient, package: str, action: str) -> str:
    if action not in PACKAGE_ACTIONS:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            "Control package failed: action must be start or stop.",
            retryable=False,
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
        )
    # A package's start isn't a background task: DSM answers once the package's own script
    # has run. The method is the action's name.
    await call(client, operation, CONTROL_API, action, {"id": dsm_str(pid)})
    after = as_dict(
        await call(
            client, operation, PACKAGE_API, "get",
            {"id": dsm_str(pid), "additional": '["status"]'},
        )
    )  # fmt: skip
    done = "Started" if action == "start" else "Stopped"
    return format_status(f"{done} {name}. Status now: {status_of(after)}.")


async def uninstall_package(client: DsmClient, package: str) -> str:
    operation = "Uninstall package"
    installed = await installed_packages(client, operation)
    target = find_installed(operation, installed, package)
    pid, name = package_id(target), display_name(target)
    needed_by = [display_name(p) for p in installed if pid in _dependencies(p)]
    if needed_by:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: {', '.join(sorted(needed_by))} depend on {name}.",
            retryable=False,
            param="package",
            value=package,
            suggestion="Uninstall those first, if that's what the user wants.",
        )
    await call(
        client, operation, UNINSTALL_API, "uninstall", {"id": dsm_str(pid), "dsm_apps": '""'}
    )
    left = {package_id(p) for p in await installed_packages(client, operation)}
    if pid in left:
        return format_status(
            f"DSM accepted the uninstall of {name}, but it's still listed: it may still be "
            "under way. Check list_packages in a while.",
            success=False,
        )
    return format_status(f"Uninstalled {name}.")


def _dependencies(package: dict[str, Any]) -> set[str]:
    deps = as_dict(package.get("additional")).get("dependent_packages")
    if isinstance(deps, dict):
        return {str(k) for k in deps}
    if isinstance(deps, list):
        return {str(d) for d in deps if isinstance(d, str)}
    return set()
