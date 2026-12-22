"""Replies shaped as the spec's sources show them (no live capture yet: spec, open items)."""

from __future__ import annotations

from typing import Any

APIS = [
    "SYNO.Docker.Container",
    "SYNO.Docker.Container.Resource",
    "SYNO.Docker.Container.Log",
    "SYNO.Docker.Project",
    "SYNO.Docker.Image",
]

NOW = 1_766_000_000.0


def container(
    name: str, *, running: bool = True, project: str = "", **extra: Any
) -> dict[str, Any]:
    labels = {"com.docker.compose.project": project} if project else {}
    return {
        "name": name,
        "id": f"{name}0123456789abcdef0123456789",
        "image": f"{name}img:latest",
        "status": "running" if running else "exited",
        "Labels": labels,
        "State": {
            "Running": running,
            "ExitCode": 0 if running else 137,
            "StartedAt": "2025-12-01T10:00:00.123456789Z",
            "FinishedAt": "0001-01-01T00:00:00Z",
            "Restarting": False,
            "OOMKilled": False,
        },
        "up_time": 1_764_583_200,
        **extra,
    }


CONTAINERS = {
    "containers": [
        container("web", project="site"),
        container("db", project="site"),
        container("plex", running=False),
    ],
    "limit": -1,
    "offset": 0,
    "total": 3,
}

RESOURCES = {
    "resources": [
        {"cpu": 1.25, "memory": 21106688, "memoryPercent": 0.52, "name": "web"},
        {"cpu": 0, "memory": 0, "memoryPercent": 0, "name": "plex"},
    ]
}

DETAILS = {
    "details": {
        "Id": "web0123456789abcdef0123456789",
        "Image": "sha256:abc",
        "Created": "2025-11-30T09:00:00Z",
        "RestartCount": 2,
        "Config": {
            "Env": ["DB_PASSWORD=hunter2", "TZ=America/Toronto"],
            "Image": "webimg:latest",
            "Labels": {"com.docker.compose.project": "site"},
        },
        "HostConfig": {
            "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]},
            "RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 5},
            "Memory": 536870912,
            "Privileged": False,
            "NetworkMode": "site_default",
        },
        "Mounts": [
            {"Source": "/volume1/docker/site/html", "Destination": "/usr/share/nginx/html",
             "RW": False},
        ],
        "NetworkSettings": {"Networks": {"site_default": {"IPAddress": "172.18.0.2"}}},
        "State": {
            "Running": True,
            "StartedAt": "2025-12-01T10:00:00Z",
            "FinishedAt": "0001-01-01T00:00:00Z",
            "Error": "",
        },
    },
    "profile": {"enable_restart_policy": True},
}  # fmt: skip

LOGS = {
    "logs": [
        {"created": "2025-12-01T10:00:02Z", "docid": "2", "stream": "stderr", "text": "second"},
        {"created": "2025-12-01T10:00:01Z", "docid": "1", "stream": "stdout", "text": "first"},
    ],
    "offset": 0,
    "limit": 2,
    "total": 5,
}

PROJECTS = {
    "3c09-site": {
        "id": "3c09-site",
        "name": "site",
        "status": "RUNNING",
        "path": "/volume1/docker/site",
        "share_path": "/docker/site",
        "containerIds": ["a", "b"],
        "enable_service_portal": True,
        "service_portal_port": 8080,
        "service_portal_protocol": "http",
        "is_package": False,
        "created_at": "2025-05-27T08:33:03Z",
        "updated_at": "2025-06-15T10:38:52Z",
    },
    "9f1e-media": {
        "id": "9f1e-media",
        "name": "Media",
        "status": "STOPPED",
        "path": "/volume1/docker/media",
        "share_path": "/docker/media",
        "containerIds": [],
    },
}

PROJECT = {
    **PROJECTS["3c09-site"],
    "content": "services:\n  web:\n    image: nginx\n",
    "containers": [
        {
            "Name": "/web",
            "Config": {"Image": "nginx:latest", "Labels": {"com.docker.compose.service": "web"}},
            "State": {"Running": True, "Status": "running"},
        }
    ],
}

IMAGES = {
    "images": [
        {"id": "sha256:aa", "repository": "webimg", "tags": ["latest"], "size": 50509416,
         "created": 1745034718, "upgradable": True},
        {"id": "sha256:bb", "repository": "caddy", "tags": ["alpine"], "size": 1024,
         "created": 1745034718, "upgradable": False},
    ],
    "total": 2,
}  # fmt: skip


def details_of(name: str, *, project: str = "", network: str = "bridge") -> dict[str, Any]:
    """`Container get`'s reply for a container with only what the guards read."""
    labels = {"com.docker.compose.project": project} if project else {}
    return {
        "details": {
            "Id": f"{name}0123456789abcdef0123456789",
            "Config": {"Labels": labels},
            "HostConfig": {"NetworkMode": network},
        }
    }


def container_details(query: dict[str, str]) -> dict[str, Any]:
    """`Container get` by name: web in full, any other listed container as `details_of`."""
    name = query["name"].strip('"')
    if name == "web":
        return {"success": True, "data": DETAILS}
    listed = next(c for c in CONTAINERS["containers"] if c["name"] == name)  # type: ignore[attr-defined]
    project = listed["Labels"].get("com.docker.compose.project", "")
    return {"success": True, "data": details_of(name, project=project)}
