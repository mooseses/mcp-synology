"""Installing and updating packages from Package Center's catalog.

DSM installs a catalog package in two steps (spec, "Installing and updating"): it downloads
the package (``Installation install`` with the catalog row's link and checksum, followed with
``Installation status``), then installs the downloaded file (``Installation.Download check``
names it, ``Installation install`` with its path). Some DSM versions install at the end of
the first step; the installed version is read again after it, and the second step is sent
only when it's still needed. A download that ended after a call handed it off is installed by
the next call.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from mcp_synology.core.dsm_values import as_dict, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import error_response, format_status
from mcp_synology.core.transport_errors import failure
from mcp_synology.modules.packagecenter.helpers import (
    DOWNLOAD_API,
    INSTALL_API,
    call,
    catalog,
    display_name,
    find_in_catalog,
    find_installed,
    installed_packages,
    linked_packages,
    newer,
    other_sources,
    own_offer,
    package_id,
    refuse_non_admin,
    source_of,
)
from mcp_synology.modules.write_replies import (
    ACCEPTED,
    NOT_SENT,
    no_answer_to,
    read_back,
    unconfirmed,
)

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# How long a call follows a download before handing it off: under an MCP client's usual 60 s.
DOWNLOAD_WAIT = 40.0
DOWNLOAD_INTERVAL = 2.0
# One status read's own limit, and how many may fail in a row: the download goes on without them.
STATUS_WAIT = 10.0
STATUS_FAILURES = 3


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


@dataclass
class _Download:
    """A download as its task's status last showed it; ``unread`` says why the last read
    failed, if it did."""

    task_id: str
    status: dict[str, Any] = field(default_factory=dict)
    unread: str = ""

    @property
    def finished(self) -> bool:
        return not self.unread and self.status.get("finished") is True

    @property
    def failed(self) -> bool:
        return self.finished and self.status.get("success") is False

    async def read(self, client: DsmClient, operation: str) -> None:
        params = {"task_id": dsm_str(self.task_id)}
        try:
            # The API written out: tests/modules/filestation/test_batch.py checks that no status
            # read outside File Station could be one of its tasks'.
            data = await client.request(
                "SYNO.Core.Package.Installation", "status", version=1, params=params,
                read_timeout=STATUS_WAIT,
            )  # fmt: skip
            self.status, self.unread = as_dict(data), ""
        except SynologyError as e:
            if e.code == 105:
                refuse_non_admin(operation)
            self.unread = failure(e)
        except httpx.TransportError as e:
            self.unread = type(e).__name__


async def _is_this_version(
    client: DsmClient, operation: str, download: _Download, row: dict[str, Any]
) -> bool:
    """Whether a download that ended before this call is of the catalog row's version: DSM keeps
    one task per package, so an earlier version's may still be there. Only a link or a version
    that differs says it isn't."""
    link = download.status.get("remote_link")
    if link and row.get("link") and link != row["link"]:
        return False
    params = {"taskid": dsm_str(download.task_id)}
    try:
        checked = as_dict(await call(client, operation, DOWNLOAD_API, "check", params))
    except (ToolError, httpx.TransportError):
        return False  # nothing to install from: it's downloaded again
    return bool(checked.get("filename")) and checked.get("version") in (None, row.get("version"))


async def _download(client: DsmClient, operation: str, row: dict[str, Any], kind: str) -> _Download:
    """Start the download, or pick up one already running or done, and follow it."""
    download = _Download(_task_id(package_id(row)))
    # DSM's code for "no such task" isn't captured (spec, open item 1): any error here starts
    # the download, and one after the start is never read as the download's end.
    await download.read(client, operation)
    if download.finished and (
        download.failed or not await _is_this_version(client, operation, download, row)
    ):
        download.status = {}
    if download.unread or not download.status:
        started = as_dict(
            await call(client, operation, INSTALL_API, "install", _download_params(row, kind))
        )
        task_id = str(started.get("taskid") or started.get("task_id") or download.task_id)
        download = _Download(task_id, started)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + DOWNLOAD_WAIT
    failures = 0
    while not download.finished and failures < STATUS_FAILURES and loop.time() < deadline:
        await asyncio.sleep(DOWNLOAD_INTERVAL)
        await download.read(client, operation)
        failures = failures + 1 if download.unread else 0
    return download


def _refuse_missing_dependencies(
    operation: str, name: str, row: dict[str, Any], installed: list[dict[str, Any]]
) -> None:
    """Refuse a package that needs others the NAS doesn't have: DSM installs only the one asked
    for, which then doesn't run."""
    missing = linked_packages(row, "deppkgs") - {package_id(p) for p in installed}
    if missing:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: {name} needs {', '.join(sorted(missing))}, not installed on "
            "this NAS.",
            retryable=False,
            param="package",
            suggestion="Install what it needs first (install_package, or Package Center on the "
            "NAS), if that's what the user wants.",
        )


def _progress(status: dict[str, Any]) -> str:
    value = status.get("progress")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f" ({value * 100:.0f}% downloaded)" if value <= 1 else f" ({value:.0f}%)"
    return ""


async def _install_downloaded(
    client: DsmClient, operation: str, row: dict[str, Any], task_id: str, kind: str
) -> str:
    """Send the second step; how the reply starts if the package isn't there afterwards. An
    installation can outlast the read timeout, so no answer doesn't mean it failed."""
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
    try:
        await call(client, operation, INSTALL_API, "install", params)
    except NOT_SENT:
        raise
    except httpx.TransportError as e:
        return no_answer_to(e)
    return ACCEPTED


def _version_in(packages: list[dict[str, Any]], pid: str) -> str | None:
    return next((str(p.get("version") or "") for p in packages if package_id(p) == pid), None)


async def _version_now(client: DsmClient, operation: str, pid: str) -> str | None:
    return _version_in(await installed_packages(client, operation), pid)


def _handed_off(name: str, download: _Download, again: str) -> str:
    if download.unread:
        return format_status(
            f"The status of {name}'s download couldn't be read ({download.unread}), so it isn't "
            "known whether it ended, and nothing was installed by this call. Check list_packages "
            f"and Package Center's own page before running {again} again.",
            success=False,
        )
    return format_status(
        f"{name} is still downloading in Package Center{_progress(download.status)}. The "
        f"download goes on without this call; run {again} again in a minute to finish."
    )


def _refuse_failed_download(operation: str, what: str) -> NoReturn:
    error_response(
        ErrorCode.DSM_ERROR,
        f"{operation} failed: DSM couldn't download {what}.",
        retryable=False,
        suggestion="Check Package Center's own page for the reason.",
    )


def _no_offer(name: str, sources: list[str]) -> str:
    if not sources:
        return format_status(
            f"{name} isn't in Package Center's catalog (it may come from a source that was "
            "removed, or was installed by hand), so it can't be updated from here."
        )
    return format_status(
        f"Package Center's catalog offers {name} from {', '.join(sources)}, but not in a way "
        "that shows it's by the installed package's own publisher, so nothing was changed. The "
        "user can compare them in Package Center.",
        success=False,
    )


async def update_package(client: DsmClient, package: str) -> str:
    operation = "Update package"
    packages = await installed_packages(client, operation)
    installed = find_installed(operation, packages, package)
    pid, name, current = package_id(installed), display_name(installed), installed.get("version")
    rows = await catalog(client, operation)
    row = own_offer(rows, installed)
    if row is None:
        return _no_offer(name, other_sources(rows, installed))
    target = str(row.get("version") or "")
    if not newer(target, current):
        return format_status(f"{name} {current} is up to date; nothing was changed.")
    _refuse_missing_dependencies(operation, name, row, packages)
    download = await _download(client, operation, row, "upgrade")
    if download.failed:
        _refuse_failed_download(operation, f"{name} {target}")
    sent = ACCEPTED
    if newer(target, await _version_now(client, operation, pid)):
        if not download.finished:
            return _handed_off(name, download, "update_package")
        sent = await _install_downloaded(client, operation, row, download.task_id, "upgrade")
    after = await read_back(installed_packages(client, operation))
    if after is None:
        return unconfirmed(f"the update of {name} to {target}", "list_packages", sent)
    now = _version_in(after, pid)
    if newer(target, now) or now is None:
        return format_status(
            f"{sent} the update of {name} to {target}, but {now or 'no version'} is "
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
    _refuse_missing_dependencies(operation, name, row, installed)
    download = await _download(client, operation, row, "install")
    if download.failed:
        _refuse_failed_download(operation, name)
    sent = ACCEPTED
    if await _version_now(client, operation, pid) is None:
        if not download.finished:
            return _handed_off(name, download, "install_package")
        sent = await _install_downloaded(client, operation, row, download.task_id, "install")
    after = await read_back(installed_packages(client, operation))
    if after is None:
        return unconfirmed(f"the installation of {name}", "list_packages", sent)
    now = _version_in(after, pid)
    if now is None:
        return format_status(
            f"{sent} the installation of {name}, but it isn't listed yet: it may still be "
            "installing, or need a step only Package Center's own page offers (a license or a "
            "setting). Check list_packages in a while.",
            success=False,
        )
    return format_status(f"Installed {name} {now} from {source_of(row)}.")


__all__ = ["install_package", "update_package"]
