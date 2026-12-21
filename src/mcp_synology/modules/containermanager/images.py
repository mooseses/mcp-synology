"""Images: list, pull, delete."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from mcp_synology.core.dsm_values import as_dict, dicts, dsm_str
from mcp_synology.core.errors import ErrorCode
from mcp_synology.core.formatting import (
    error_response,
    format_status,
    format_table,
)
from mcp_synology.modules.containermanager.helpers import (
    IMAGE_API,
    call,
    epoch,
    list_all_containers,
    size,
)

if TYPE_CHECKING:
    from mcp_synology.core.client import DsmClient

# How long pull_image follows a pull before handing it off: under an MCP client's usual 60 s.
PULL_WAIT = 40.0
PULL_INTERVAL = 2.0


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
            param="tag",
            value=tag,
        )
    return repo, tag


async def pull_image(client: DsmClient, repository: str, tag: str = "latest") -> str:
    operation = "Pull image"
    repo, tag = _check_image_name(operation, repository, tag)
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
            f"DSM accepted the pull of {repo}:{tag} but gave no task to follow. Check "
            "list_images in a while."
        )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + PULL_WAIT
    status: dict[str, Any] = {}
    while True:
        status = as_dict(
            await call(client, operation, IMAGE_API, "pull_status", {"task_id": dsm_str(task_id)})
        )
        if status.get("finished") is True or loop.time() >= deadline:
            break
        await asyncio.sleep(PULL_INTERVAL)
    got = status.get("downloaded")
    progress = f" ({size(got)} downloaded so far)" if isinstance(got, int) and got > 0 else ""
    if status.get("finished") is True:
        return format_status(
            f"Pulled {repo}:{tag}. A container already running the old image keeps it until "
            "it's recreated (control_project action=build for a project)."
        )
    return format_status(
        f"Pulling {repo}:{tag} is still under way in Container Manager{progress}. It goes on "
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
    left = [i for i in await _all_images(client, operation)
            if i.get("repository") == repo and tag in _tags(i)]  # fmt: skip
    if left:
        return format_status(
            f"DSM accepted the delete, but {repo}:{tag} is still listed.", success=False
        )
    return format_status(f"Deleted the image {repo}:{tag}.")


__all__ = ["delete_image", "list_images", "pull_image"]
