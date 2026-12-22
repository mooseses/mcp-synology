"""Package sources (Package Center > Settings > Package Sources): list, add, delete."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode
from mcp_synology.core.formatting import error_response, format_status, format_table
from mcp_synology.modules.packagecenter.helpers import FEED_API, call
from mcp_synology.modules.write_replies import read_back, unconfirmed

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient


async def _sources(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    data = await call(client, operation, FEED_API, "list")
    if isinstance(data, list):
        return dicts(data)
    data = as_dict(data)
    for key in ("items", "feeds", "list"):
        if isinstance(data.get(key), list):
            return dicts(data[key])
    return []


def _url(source: dict[str, Any]) -> str:
    return str(source.get("feed") or source.get("url") or "")


async def list_package_sources(client: DsmClient) -> str:
    sources = await _sources(client, "List package sources")
    rows = [[str(s.get("name") or "—"), _url(s) or "—"] for s in sources]
    return format_table(["Name", "Location"], rows, title=f"Package sources ({len(sources)})") + (
        "\n\nSynology's own source isn't listed: it's always there. browse_packages shows "
        "every source's packages."
    )


def _check_url(operation: str, url: str) -> str:
    text = url.strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.username:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: the location must be an http or https address with no user "
            "name in it, such as https://packages.synocommunity.com.",
            retryable=False,
            suggestion="Ask the user for the source's address as the source publishes it.",
            param="url",
            value=text,
        )
    return text


async def add_package_source(client: DsmClient, name: str, url: str) -> str:
    operation = "Add package source"
    location = _check_url(operation, url)
    label = name.strip()
    if not label:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: give the source a name.",
            retryable=False,
            suggestion="Use the name the source publishes, such as SynoCommunity.",
            param="name",
        )
    existing = await _sources(client, operation)
    if any(_url(s).rstrip("/") == location.rstrip("/") for s in existing):
        return format_status(f"{location} is already a package source; nothing was changed.")
    await call(
        client, operation, FEED_API, "add", {"name": dsm_str(label), "feed": dsm_str(location)}
    )
    after = await read_back(_sources(client, operation))
    if after is None:
        return unconfirmed(f"the new package source {location}", "list_package_sources")
    if not any(_url(s).rstrip("/") == location.rstrip("/") for s in after):
        return format_status(
            f"DSM accepted the new source, but {location} isn't listed.", success=False
        )
    insecure = (
        " It's plain http: its packages could be altered on the way."
        if (location.startswith("http:"))
        else ""
    )
    return format_status(
        f"Added the package source {label} ({location}). Its packages show in browse_packages; "
        f"DSM installs them only if Package Center's trust level allows other publishers.{insecure}"
    )


async def delete_package_source(client: DsmClient, source: str) -> str:
    operation = "Delete package source"
    wanted = source.strip()
    existing = await _sources(client, operation)
    match = [
        s for s in existing
        if _url(s).rstrip("/") == wanted.rstrip("/") or str(s.get("name")) == wanted
    ]  # fmt: skip
    if len(match) != 1:
        error_response(
            ErrorCode.NOT_FOUND,
            f"{operation} failed: no package source {source!r}"
            + (" (more than one matches)" if match else "")
            + ".",
            retryable=False,
            param="source",
            value=source,
            valid=sorted(_url(s) for s in existing),
            suggestion="Use a location list_package_sources shows.",
        )
    entry = match[0]
    await call(
        client, operation, FEED_API, "delete",
        {"list": json.dumps([{"name": entry.get("name"), "feed": _url(entry)}])},
    )  # fmt: skip
    after = await read_back(_sources(client, operation))
    if after is None:
        return unconfirmed(
            f"the delete of the package source {_url(entry)}", "list_package_sources"
        )
    if any(_url(s) == _url(entry) for s in after):
        return format_status(
            f"DSM accepted the delete, but {_url(entry)} is still listed.", success=False
        )
    return format_status(
        f"Deleted the package source {entry.get('name')} ({_url(entry)}). Packages already "
        "installed from it stay installed but get no updates from it."
    )
