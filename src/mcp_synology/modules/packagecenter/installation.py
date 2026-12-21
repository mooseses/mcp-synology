"""Installing and updating packages from Package Center's catalog.

DSM installs a catalog package in two steps (spec, "Installing and updating"): it downloads
the package (``Installation install`` with the catalog row's link and checksum, followed with
``Installation status``), then installs the downloaded file (``Installation.Download check``
names it, ``Installation install`` with its path). Some DSM versions install at the end of
the first step; the installed version is read again after it, and the second step is sent
only when it's still needed.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from mcp_synology.core.dsm_values import as_dict, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import error_response, format_status
from mcp_synology.modules.packagecenter.helpers import (
    DOWNLOAD_API,
    INSTALL_API,
    call,
    catalog,
    display_name,
    find_in_catalog,
    find_installed,
    installed_packages,
    newer,
    package_id,
    source_of,
)

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# How long a call follows a download before handing it off: under an MCP client's usual 60 s.
DOWNLOAD_WAIT = 40.0
DOWNLOAD_INTERVAL = 2.0


def _task_id(pid: str) -> str:
    """The ID DSM gives a package's download task (``@SYNOPKG_DOWNLOAD_<id>``)."""
    return f"@SYNOPKG_DOWNLOAD_{pid}"


def _download_params(row: dict[str, Any], operation: str) -> dict[str, Any]:
    """``Installation install``'s download request, from the catalog row (as Package Center's
    own page sends it)."""
    return {
        "name": dsm_str(package_id(row)),
        "is_syno": "true" if source_of(row) == "Synology" else "false",
        "beta": "true" if row.get("beta") else "false",
        "url": dsm_str(str(row.get("link") or "")),
        "checksum": dsm_str(str(row.get("md5") or "")),
        "filesize": dsm_str(str(row.get("size") or "0")),
        "type": 0,
        "blqinst": "true" if row.get("qinst") else "false",
        "operation": dsm_str(operation),
    }


async def _status(client: DsmClient, task_id: str) -> dict[str, Any] | None:
    """The download task's status, or None when DSM has no such task."""
    try:
        return as_dict(
            await client.request(
                "SYNO.Core.Package.Installation",
                "status",
                version=1,
                params={"task_id": dsm_str(task_id)},
            )
        )
    except SynologyError:
        return None


async def _download(
    client: DsmClient, operation: str, row: dict[str, Any], kind: str
) -> tuple[str, dict[str, Any]]:
    """Start (or pick up) the download; ``(task_id, last status)``."""
    pid = package_id(row)
    task_id = _task_id(pid)
    status = await _status(client, task_id)
    if status is None or status.get("finished") is True:
        started = as_dict(
            await call(client, operation, INSTALL_API, "install", _download_params(row, kind))
        )
        task_id = str(started.get("taskid") or started.get("task_id") or task_id)
        status = started
    loop = asyncio.get_running_loop()
    deadline = loop.time() + DOWNLOAD_WAIT
    while status.get("finished") is not True and loop.time() < deadline:
        await asyncio.sleep(DOWNLOAD_INTERVAL)
        status = await _status(client, task_id) or {"finished": True}
    return task_id, status


def _progress(status: dict[str, Any]) -> str:
    value = status.get("progress")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f" ({value * 100:.0f}% downloaded)" if value <= 1 else f" ({value:.0f}%)"
    return ""


async def _install_downloaded(
    client: DsmClient, operation: str, row: dict[str, Any], task_id: str, kind: str
) -> None:
    checked = as_dict(
        await call(client, operation, DOWNLOAD_API, "check", {"taskid": dsm_str(task_id)})
    )
    path = checked.get("filename")
    if not isinstance(path, str) or not path:
        error_response(
            ErrorCode.DSM_ERROR,
            f"{operation} failed: DSM downloaded the package but didn't say where it put it.",
            retryable=False,
            suggestion="Finish it in Package Center.",
        )
    params: dict[str, Any] = {
        "type": 0,
        "path": dsm_str(path),
        # Synology signs its own packages; other publishers' usually aren't signed.
        "check_codesign": "true" if source_of(row) == "Synology" else "false",
        "force": "false",
        "installrunpackage": "true",
        "extra_values": "{}",
        "operation": dsm_str(kind),
    }
    if kind == "install":
        volume = as_dict(
            await call(client, operation, INSTALL_API, "check", {"id": dsm_str(package_id(row))},
                       version=2)
        ).get("volume_path")  # fmt: skip
        if isinstance(volume, str) and volume:
            params["volume_path"] = dsm_str(volume)
    await call(client, operation, INSTALL_API, "install", params)


async def _version_now(client: DsmClient, operation: str, pid: str) -> str | None:
    for p in await installed_packages(client, operation):
        if package_id(p) == pid:
            return str(p.get("version") or "")
    return None


def _handed_off(name: str, status: dict[str, Any], again: str) -> str:
    return format_status(
        f"{name} is still downloading in Package Center{_progress(status)}. The download goes "
        f"on without this call; run {again} again in a minute to finish."
    )


async def update_package(client: DsmClient, package: str) -> str:
    operation = "Update package"
    installed = find_installed(operation, await installed_packages(client, operation), package)
    pid, name, current = package_id(installed), display_name(installed), installed.get("version")
    row = next(
        (r for r in await catalog(client, operation)
         if package_id(r) == pid and not r.get("beta")),
        None,
    )  # fmt: skip
    if row is None:
        return format_status(
            f"{name} isn't in Package Center's catalog (it may come from a source that was "
            "removed, or was installed by hand), so it can't be updated from here."
        )
    target = str(row.get("version") or "")
    if not newer(target, current):
        return format_status(f"{name} {current} is up to date; nothing was changed.")
    task_id, status = await _download(client, operation, row, "upgrade")
    if status.get("finished") is not True:
        return _handed_off(name, status, "update_package")
    if status.get("success") is False:
        error_response(
            ErrorCode.DSM_ERROR,
            f"{operation} failed: DSM couldn't download {name} {target}.",
            retryable=False,
            suggestion="Check Package Center's own page for the reason.",
        )
    if newer(target, await _version_now(client, operation, pid)):
        await _install_downloaded(client, operation, row, task_id, "upgrade")
    now = await _version_now(client, operation, pid)
    if newer(target, now):
        return format_status(
            f"DSM accepted the update of {name} to {target}, but {now or 'no version'} is "
            "listed: it may still be installing. Check list_packages in a while.",
            success=False,
        )
    return format_status(f"Updated {name} from {current} to {now}.")


async def install_package(client: DsmClient, package: str) -> str:
    operation = "Install package"
    installed = await installed_packages(client, operation)
    if any(package_id(p) == package.strip() for p in installed):
        return format_status(f"{package} is already installed; use update_package for a newer "
                             "version.")  # fmt: skip
    row = find_in_catalog(await catalog(client, operation), package)
    if row is None:
        error_response(
            ErrorCode.NOT_FOUND,
            f"{operation} failed: no package {package!r} in Package Center's catalog.",
            retryable=False,
            param="package",
            value=package,
            suggestion="Find its ID with browse_packages.",
        )
    pid, name = package_id(row), display_name(row)
    if any(package_id(p) == pid for p in installed):
        return format_status(f"{name} is already installed; use update_package for a newer "
                             "version.")  # fmt: skip
    task_id, status = await _download(client, operation, row, "install")
    if status.get("finished") is not True:
        return _handed_off(name, status, "install_package")
    if status.get("success") is False:
        error_response(
            ErrorCode.DSM_ERROR,
            f"{operation} failed: DSM couldn't download {name}.",
            retryable=False,
            suggestion="Check Package Center's own page for the reason.",
        )
    if await _version_now(client, operation, pid) is None:
        await _install_downloaded(client, operation, row, task_id, "install")
    now = await _version_now(client, operation, pid)
    if now is None:
        return format_status(
            f"DSM accepted the installation of {name}, but it isn't listed yet: it may still be "
            "installing, or need a step only Package Center's own page offers (a license or a "
            "setting). Check list_packages in a while.",
            success=False,
        )
    return format_status(f"Installed {name} {now} from {source_of(row)}.")


__all__ = ["install_package", "update_package"]
