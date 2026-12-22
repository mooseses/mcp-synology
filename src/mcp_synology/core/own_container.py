"""The Docker container this server runs in, if it runs in one (`deploy/http`).

A remote client that stops it, the sidecar it's reached through, or Container Manager itself
cuts its own connection, and nothing it can still reach would start them again. Container
Manager's and Package Center's tools ask here before a stop. It's in core because both do, and
modules never import each other.
"""

from __future__ import annotations

import logging
import re
import socket
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import SynologyError

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from mcp_synology.core.client import DsmClient

logger = logging.getLogger(__name__)

CONTAINER_API = "SYNO.Docker.Container"

# A cgroup v1 path ends in the container's ID: `/docker/<id>`, or systemd's `docker-<id>.scope`.
_CGROUP_ID = re.compile(r"[/:-]([0-9a-f]{64})(?:\.scope)?(?=/|$)", re.MULTILINE)
# Docker mounts these files of a container from its own folder on the host. A container that
# shares another's network (`network_mode: service:tailscale`) gets that one's. Any other mount
# from such a folder isn't proof: the host itself has every container's `mounts/shm`.
_MOUNTED_ID = re.compile(r"/containers/([0-9a-f]{64})/\S+ /etc/(?:hostname|hosts|resolv\.conf) ")
# Docker's default hostname: the ID's first 12 characters.
_SHORT_ID = re.compile(r"[0-9a-f]{12}")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:  # not Linux, or no such file
        return ""


def own_container_ids(
    proc: Path = Path("/proc/self"), hostname: str | None = None
) -> frozenset[str]:
    """The Docker IDs this process runs under: its container's, the one's whose network it
    shares, or both; which it finds depends on the host's cgroup version. Empty outside Docker."""
    ids = set(_CGROUP_ID.findall(_read(proc / "cgroup")))
    ids.update(_MOUNTED_ID.findall(_read(proc / "mountinfo")))
    name = socket.gethostname() if hostname is None else hostname
    if _SHORT_ID.fullmatch(name):
        ids.add(name)
    return frozenset(ids)


def is_own(container_id: object, ids: AbstractSet[str]) -> bool:
    """Whether a container's ID, whole or its first 12 characters or more, is one of ``ids``."""
    text = str(container_id or "")
    return len(text) >= 12 and any(text.startswith(i) or i.startswith(text) for i in ids)


async def on_this_nas(client: DsmClient) -> bool | None:
    """Whether this server runs in this NAS's Container Manager; None when it runs in Docker
    but the NAS's containers can't be read, so it can't be told."""
    ids = own_container_ids()
    if not ids or CONTAINER_API not in client.apis:
        return False
    params = {"limit": -1, "offset": 0, "type": dsm_str("all")}
    try:
        data = await client.request(CONTAINER_API, "list", version=1, params=params)
    except (SynologyError, httpx.TransportError) as e:
        logger.debug("Couldn't tell whether this server runs on this NAS: %r", e)
        return None
    return any(is_own(c.get("id"), ids) for c in dicts(as_dict(data).get("containers")))
