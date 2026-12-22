"""Images: list, pull, delete."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode, SynologyError
from mcp_synology.core.formatting import (
    error_response,
    format_status,
    format_table,
)
from mcp_synology.core.transport_errors import failure
from mcp_synology.modules.containermanager.helpers import (
    IMAGE_API,
    call,
    epoch,
    list_all_containers,
    refuse_non_admin,
    size,
)
from mcp_synology.modules.write_replies import read_back, unconfirmed

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# How long pull_image follows a pull before handing it off: under an MCP client's usual 60 s.
PULL_WAIT = 40.0
PULL_INTERVAL = 2.0
# One status read's own limit, and how many may fail in a row: the pull goes on without them.
STATUS_WAIT = 10.0
STATUS_FAILURES = 3


async def _all_images(client: DsmClient, operation: str) -> list[dict[str, Any]]:
    data = await call(
        client,
        operation,
        IMAGE_API,
        "list",
        {"limit": -1, "offset": 0, "show_dsm": "false"},
    )
    return dicts(as_dict(data).get("images"))


def _tags(image: dict[str, Any]) -> list[str]:
    tags = image.get("tags")
    return [str(t) for t in tags] if isinstance(tags, list) else []


async def list_images(client: DsmClient) -> str:
    operation = "List images"
    images = await _all_images(client, operation)
    used: set[str] = set()
    for container in await list_all_containers(client, operation):
        used.add(str(container.get("image") or ""))
    rows = []
    for image in sorted(images, key=lambda i: str(i.get("repository"))):
        repo = str(image.get("repository") or "")
        tags = _tags(image)
        in_use = any(f"{repo}:{t}" in used or (t == "latest" and repo in used) for t in tags)
        rows.append(
            [
                repo or "—",
                ", ".join(tags) or "—",
                size(image.get("size") or image.get("virtual_size")),
                epoch(image.get("created")),
                "yes" if image.get("upgradable") else "no",
                "yes" if in_use else "no",
            ]
        )
    return format_table(
        ["Repository", "Tags", "Size", "Created", "Update available", "In use"],
        rows,
        title=f"Images ({len(images)})",
    ) + ('\n\n"Update available" is DSM\'s own check against the registry.' if images else "")


def _check_image_name(operation: str, repository: str, tag: str) -> tuple[str, str]:
    repo, tag = repository.strip(), tag.strip()
    if not repo or any(ch.isspace() for ch in repo) or repo.startswith("-"):
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: give the image's repository, such as nginx or linuxserver/plex.",
            retryable=False,
            suggestion="Use a repository list_images shows, or the one the user named.",
            param="repository",
            value=repository,
        )
    if ":" in repo.rsplit("/", 1)[-1] and tag == "latest":
        repo, tag = repo.rsplit(":", 1)
    if not tag or any(ch.isspace() for ch in tag):
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: the tag can't be empty or hold spaces.",
            retryable=False,
            suggestion="Leave tag out for latest, or use a tag list_images shows.",
            param="tag",
            value=tag,
        )
    return repo, tag


# Docker Hub's names for one image: `nginx` is `docker.io/library/nginx`.
_HUB_PREFIXES = ("docker.io/", "index.docker.io/", "registry-1.docker.io/")


def _short(repository: str) -> str:
    for prefix in _HUB_PREFIXES:
        repository = repository.removeprefix(prefix)
    return repository.removeprefix("library/")


def _find(images: list[dict[str, Any]], repo: str, tag: str) -> dict[str, Any] | None:
    wanted = _short(repo)
    return next(
        (i for i in images if _short(str(i.get("repository") or "")) == wanted and tag in _tags(i)),
        None,
    )


@dataclass
class _Pull:
    """What following a pull saw: DSM's last status, and why its last read failed, if it did."""

    status: dict[str, Any] = field(default_factory=dict)
    unread: str = ""

    @property
    def finished(self) -> bool:
        return not self.unread and self.status.get("finished") is True


async def _follow(client: DsmClient, operation: str, task_id: str) -> _Pull:
    """Follow a pull until it ends, PULL_WAIT is over, or its status can't be read: a failed
    read says nothing about the pull, which goes on in Container Manager."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + PULL_WAIT
    pull = _Pull()
    failures = 0
    while True:
        try:
            pull.status = as_dict(
                await client.request(
                    IMAGE_API, "pull_status", version=1, params={"task_id": dsm_str(task_id)},
                    read_timeout=STATUS_WAIT,
                )
            )  # fmt: skip
            pull.unread, failures = "", 0
        except SynologyError as e:
            if e.code == 105:
                refuse_non_admin(operation)
            pull.unread, failures = failure(e), failures + 1
        except httpx.TransportError as e:
            pull.unread, failures = type(e).__name__, failures + 1
        if pull.finished or failures >= STATUS_FAILURES or loop.time() >= deadline:
            return pull
        await asyncio.sleep(PULL_INTERVAL)


def _finished_pull(name: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> str:
    """The reply for a pull DSM calls finished, which it may say of a failed one too (spec,
    open item 4): the image list decides."""
    if after is None:
        return format_status(
            f"DSM ended the pull of {name}, but the image isn't on the NAS: the pull probably "
            "failed (a wrong name or tag, or a registry that needs a login). Container "
            "Manager's log on the NAS has the reason.",
            success=False,
        )
    if before is not None and after.get("id") and after["id"] == before.get("id"):
        return format_status(
            f"DSM ended the pull of {name}, and the image on the NAS is the same as before: it "
            "was up to date already, or the pull failed. Nothing needs recreating."
        )
    return format_status(
        f"Pulled {name}. A container already running the old image keeps it until "
        "it's recreated (control_project action=build for a project)."
    )


async def pull_image(client: DsmClient, repository: str, tag: str = "latest") -> str:
    operation = "Pull image"
    repo, tag = _check_image_name(operation, repository, tag)
    name = f"{repo}:{tag}"
    before = _find(await _all_images(client, operation), repo, tag)
    started = as_dict(
        await call(
            client,
            operation,
            IMAGE_API,
            "pull_start",
            {"repository": dsm_str(repo), "tag": dsm_str(tag)},
        )
    )
    task_id = started.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        return format_status(
            f"DSM accepted the pull of {name} but gave no task to follow. Check "
            "list_images in a while."
        )
    pull = await _follow(client, operation, task_id)
    if pull.finished:
        images = await read_back(_all_images(client, operation))
        if images is None:
            return unconfirmed(f"the pull of {name}", "list_images")
        return _finished_pull(name, before, _find(images, repo, tag))
    if pull.unread:
        return format_status(
            f"The status of the pull of {name} couldn't be read ({pull.unread}); it may still be "
            "under way in Container Manager. Check list_images in a while before pulling it again.",
            success=False,
        )
    got = pull.status.get("downloaded")
    progress = f" ({size(got)} downloaded so far)" if isinstance(got, int) and got > 0 else ""
    return format_status(
        f"Pulling {name} is still under way in Container Manager{progress}. It goes on "
        "without this call: check list_images in a while. Don't start the same pull again."
    )


async def delete_image(client: DsmClient, repository: str, tag: str = "latest") -> str:
    operation = "Delete image"
    repo, tag = _check_image_name(operation, repository, tag)
    images = await _all_images(client, operation)
    match = next((i for i in images if i.get("repository") == repo and tag in _tags(i)), None)
    if match is None:
        valid = sorted(f"{i.get('repository')}:{t}" for i in images for t in _tags(i))
        error_response(
            ErrorCode.NOT_FOUND,
            f"{operation} failed: no image {repo}:{tag} on the NAS.",
            retryable=False,
            param="repository",
            value=f"{repo}:{tag}",
            valid=valid,
            suggestion="Use a repository and tag list_images shows.",
        )
    users = [
        str(c.get("name"))
        for c in await list_all_containers(client, operation)
        if c.get("image") in (f"{repo}:{tag}", repo if tag == "latest" else None)
    ]
    if users:
        error_response(
            ErrorCode.INVALID_PARAMETER,
            f"{operation} failed: {repo}:{tag} is used by {', '.join(sorted(users))}.",
            retryable=False,
            param="repository",
            value=f"{repo}:{tag}",
            suggestion="Delete or recreate those containers on another image first.",
        )
    await call(client, operation, IMAGE_API, "delete", {"name": dsm_str(repo), "tag": dsm_str(tag)})
    images_after = await read_back(_all_images(client, operation))
    if images_after is None:
        return unconfirmed(f"the delete of the image {repo}:{tag}", "list_images")
    if any(i.get("repository") == repo and tag in _tags(i) for i in images_after):
        return format_status(
            f"DSM accepted the delete, but {repo}:{tag} is still listed.", success=False
        )
    return format_status(f"Deleted the image {repo}:{tag}.")


__all__ = ["delete_image", "list_images", "pull_image"]
