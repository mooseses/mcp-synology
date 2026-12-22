"""Replies shaped as the spec's sources show them (no live capture yet: spec, open items)."""

from __future__ import annotations

from typing import Any

APIS = [
    "SYNO.Core.Package",
    "SYNO.Core.Package.Server",
    "SYNO.Core.Package.Feed",
    "SYNO.Core.Package.Control",
    "SYNO.Core.Package.Installation",
    "SYNO.Core.Package.Installation.Download",
    "SYNO.Core.Package.Uninstallation",
]


def installed(
    pid: str, name: str, version: str, status: str = "running", **more: Any
) -> dict[str, Any]:
    return {"id": pid, "name": name, "version": version, "timestamp": 1,
            "additional": {"status": status, "startable": True, **more}}  # fmt: skip


INSTALLED = {
    "packages": [
        installed("PlexMediaServer", "Plex Media Server", "1.41.3.9314-72009314",
                  maintainer="Plex Inc", distributor=""),
        installed("ContainerManager", "Container Manager", "24.0.2-1535", status="stop"),
        installed("python311", "Python 3.11", "3.11.9-0010",
                  dependent_packages={}),
        installed("tvheadend", "TVHeadend", "4.3-20240101-31",
                  dependent_packages={"python311": ">=3.11"},
                  maintainer="SynoCommunity", distributor="SynoCommunity"),
    ],
    "total": 4,
}  # fmt: skip

CATALOG = {
    "packages": [
        {"id": "PlexMediaServer", "dname": "Plex Media Server", "version": "1.42.0.9975-123",
         "desc": "Stream your media", "link": "https://example.com/plex.spk", "md5": "abc",
         "size": 123456, "type": 0, "source": "syno", "maintainer": "Plex Inc",
         "distributor": ""},
        {"id": "ContainerManager", "dname": "Container Manager", "version": "24.0.2-1535",
         "desc": "Docker", "source": "syno"},
        {"id": "tvheadend", "dname": "TVHeadend", "version": "4.3-20250101-32",
         "desc": "TV streaming", "link": "https://packages.synocommunity.com/tvh.spk",
         "md5": "def", "size": 999, "maintainer": "SynoCommunity", "deppkgs": {"python311": {}},
         "source": {"name": "SynoCommunity", "feed": "https://packages.synocommunity.com"}},
        {"id": "jellyfin", "dname": "Jellyfin", "version": "10.9.0-1", "desc": "Media server",
         "link": "https://packages.synocommunity.com/jf.spk", "md5": "123", "size": 10,
         "source": "SynoCommunity"},
    ],
    "beta_packages": [
        {"id": "PlexMediaServer", "dname": "Plex Media Server", "version": "1.43.0.1-1",
         "source": "syno"},
    ],
}  # fmt: skip

FEEDS = {"items": [{"name": "SynoCommunity", "feed": "https://packages.synocommunity.com"}]}
