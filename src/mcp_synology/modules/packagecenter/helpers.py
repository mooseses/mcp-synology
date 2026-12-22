"""Package Center helpers: DSM calls, package lookup, versions.

Every ``SYNO.Core.Package*`` API is administrator-only and JSON-format: free text goes
through ``dsm_str()`` (docs/specs/packagecenter-module-spec.md). Calls are pinned to the
version DSM 7's own API definitions list for each method: v1, except ``Package list`` and
``Server list``, sent at v2.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import httpx

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import error_response, synology_error_response
from mcp_synology.core.transport_errors import failure

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

PACKAGE_API = "SYNO.Core.Package"
CONTROL_API = "SYNO.Core.Package.Control"
FEED_API = "SYNO.Core.Package.Feed"
SERVER_API = "SYNO.Core.Package.Server"
INSTALL_API = "SYNO.Core.Package.Installation"
DOWNLOAD_API = "SYNO.Core.Package.Installation.Download"
UNINSTALL_API = "SYNO.Core.Package.Uninstallation"

ADMIN_SUGGESTION = (
    "Package Center's APIs answer only DSM administrators. Configure this connection with an "
    "administrator account to use the packagecenter tools."
)

# What list_packages asks DSM to add to each package.
ADDITIONAL = ["status", "startable", "dependent_packages", "install_type", "maintainer",
              "distributor"]  # fmt: skip


def refuse_non_admin(operation: str) -> None:
    error_response(
        ErrorCode.PERMISSION_DENIED,
        f"{operation} failed: Package Center needs a DSM administrator account.",
        retryable=False,
        suggestion=ADMIN_SUGGESTION,
    )


async def call(
    client: DsmClient,
    operation: str,
    api: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    version: int = 1,
) -> Any:
    """A call the tool can't do without: any DSM error fails the tool."""
    if api not in client.apis:
        error_response(
            ErrorCode.API_NOT_FOUND,
            f"{operation} failed: {api} isn't available on this NAS.",
            retryable=False,
            suggestion="Check that Package Center is up to date in DSM, then try again.",
        )
    try:
        return await client.request(api, method, version=version, params=params)
    except SynologyError as e:
        if e.code == 105:
            refuse_non_admin(operation)
        synology_error_response(operation, e)


async def installed_packages(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    data = await call(
        client,
        operation,
        PACKAGE_API,
        "list",
        {"additional": dsm_str_list(ADDITIONAL), "ignore_hidden": "false"},
        version=2,
    )
    return dicts(as_dict(data).get("packages"))


async def catalog(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    """Package Center's catalog: Synology's packages and, with ``blloadothers``, those of the
    package sources added to Package Center. Beta packages are marked ``beta``."""
    data = as_dict(
        await call(
            client,
            operation,
            SERVER_API,
            "list",
            {"blforcereload": "false", "blloadothers": "true"},
            version=2,
        )
    )
    rows = dicts(data.get("packages"))
    rows += [{**r, "beta": True} for r in dicts(data.get("beta_packages"))]
    return rows


async def catalog_or_note(client: DsmClient, notes: list[str]) -> list[dict[str, Any]] | None:
    """The catalog, or None with a note: a list of installed packages stands without it."""
    if SERVER_API not in client.apis:
        notes.append("available updates: Package Center's catalog isn't available on this NAS")
        return None
    try:
        data = as_dict(
            await client.request(
                SERVER_API, "list", version=2,
                params={"blforcereload": "false", "blloadothers": "true"},
            )
        )  # fmt: skip
    except SynologyError as e:
        notes.append(f"available updates: Package Center's catalog couldn't be read ({failure(e)})")
        return None
    except httpx.TransportError as e:
        # DSM asks every package source for the catalog, so one slow source holds it up.
        notes.append(
            f"available updates: no answer from Package Center's catalog ({type(e).__name__})"
        )
        return None
    return dicts(data.get("packages")) + [
        {**r, "beta": True} for r in dicts(data.get("beta_packages"))
    ]


def dsm_str_list(values: list[str]) -> str:
    """A list as a JSON-format API takes it: one JSON array."""
    return "[" + ",".join(dsm_str(v) for v in values) + "]"


def package_id(row: dict[str, Any]) -> str:
    return str(row.get("id") or row.get("package") or "")


def display_name(row: dict[str, Any]) -> str:
    return str(row.get("name") or row.get("dname") or package_id(row))


def find_installed(operation: str, packages: list[dict[str, Any]], wanted: str) -> dict[str, Any]:
    """The installed package ``wanted`` names: its ID, or its name (case ignored)."""
    text = wanted.strip()
    for p in packages:
        if package_id(p) == text:
            return p
    named = [p for p in packages if display_name(p).casefold() == text.casefold()]
    if len(named) == 1:
        return named[0]
    error_response(
        ErrorCode.NOT_FOUND,
        f"{operation} failed: no installed package {wanted!r}.",
        retryable=False,
        param="package",
        value=wanted,
        valid=sorted(package_id(p) for p in packages),
        suggestion="Use an ID list_packages shows.",
    )


def find_in_catalog(rows: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    text = wanted.strip()
    stable = [r for r in rows if not r.get("beta")]
    for pool in (stable, rows):
        for r in pool:
            if package_id(r) == text:
                return r
        named = [r for r in pool if display_name(r).casefold() == text.casefold()]
        if len(named) == 1:
            return named[0]
    return None


def status_of(package: dict[str, Any]) -> str:
    additional = as_dict(package.get("additional"))
    return str(additional.get("status") or package.get("status") or "unknown")


_PARTS = re.compile(r"\d+")


def _numbers(text: str) -> tuple[int, ...]:
    """The numbers of a version, without the zeros at its end, so 1.2 and 1.2.0 are equal."""
    numbers = [int(p) for p in _PARTS.findall(text)]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def version_key(version: object) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """'1.41.3.9314-72009314' → ((1, 41, 3, 9314), (72009314,)): the version, then the build
    after the first hyphen. Kept apart: in one row of numbers, 1.2-0600's build would be
    compared with 1.2.1-0500's third number."""
    number, _, build = str(version or "").partition("-")
    return _numbers(number), _numbers(build)


def newer(candidate: object, installed: object) -> bool:
    if not _PARTS.search(str(candidate or "")) or not _PARTS.search(str(installed or "")):
        return False
    return version_key(candidate) > version_key(installed)


def source_of(row: dict[str, Any]) -> str:
    """'Synology', or the package source a third-party package comes from."""
    source = row.get("source")
    if isinstance(source, dict):
        return str(source.get("name") or source.get("feed") or "other source")
    if isinstance(source, str) and source and source.lower() not in ("syno", "synology"):
        return source
    if row.get("thirdparty") or row.get("is_thirdparty"):
        return "other source"
    return "Synology"


def _publisher_fields(row: dict[str, Any]) -> dict[str, str]:
    """The maintainer and distributor a package names, from a catalog row or an installed one."""
    additional = as_dict(row.get("additional"))
    found = {k: str(additional.get(k) or row.get(k) or "").strip().casefold()
             for k in ("maintainer", "distributor")}  # fmt: skip
    return {k: v for k, v in found.items() if v}


def _same_publisher(row: dict[str, Any], installed: dict[str, Any]) -> bool | None:
    """Whether a catalog row is by the installed package's publisher; None when the two name
    nothing that can be compared."""
    theirs, ours = _publisher_fields(row), _publisher_fields(installed)
    shared = theirs.keys() & ours.keys()
    return all(theirs[k] == ours[k] for k in shared) if shared else None


def own_offer(rows: list[dict[str, Any]], installed: dict[str, Any]) -> dict[str, Any] | None:
    """The catalog row an installed package updates from: the highest stable version its own
    publisher offers, or None. DSM doesn't say which source a package came from, and any added
    source can offer a package under any ID, so a row by another publisher never counts, and
    neither do rows from several sources when nothing tells which is the package's own.
    Of several rows by the publisher, Synology's goes first: DSM checks its signature."""
    pid = package_id(installed)
    offers = [r for r in rows if package_id(r) == pid and not r.get("beta")]
    own = [r for r in offers if _same_publisher(r, installed) is True]
    own = [r for r in own if source_of(r) == "Synology"] or own
    if not own:
        own = [r for r in offers if _same_publisher(r, installed) is None]
    if len({source_of(r) for r in own}) != 1:
        return None
    return max(own, key=lambda r: version_key(r.get("version")))


def other_sources(
    rows: list[dict[str, Any]], installed: dict[str, Any], *, newer_only: bool = False
) -> list[str]:
    """The sources whose stable catalog rows share an installed package's ID, or only those
    with a newer version than the installed one."""
    pid, current = package_id(installed), installed.get("version")
    return sorted(
        {
            source_of(r)
            for r in rows
            if package_id(r) == pid
            and not r.get("beta")
            and (not newer_only or newer(r.get("version"), current))
        }
    )


def linked_packages(row: dict[str, Any], key: str) -> set[str]:
    """The package IDs under ``key``: a dict keyed by ID, or a list of IDs."""
    value = as_dict(row.get("additional")).get(key) or row.get(key)
    if isinstance(value, dict):
        return {str(k) for k in value}
    if isinstance(value, list):
        return {str(v) for v in value if isinstance(v, str)}
    return set()
