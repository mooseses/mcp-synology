"""Container Manager's image tools."""

from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from mcp_synology.modules.containermanager.images import delete_image, list_images, pull_image

if TYPE_CHECKING:
    from mcp_synology.modules.registrar import ToolRegistrar
    from mcp_synology.modules.runtime import ModuleRuntime

_REPOSITORY = Field(
    description="The image's repository (`nginx`, `linuxserver/plex`); `name:tag` is taken too."
)
_TAG = Field(description="The image's tag (default `latest`).")


def register(rt: "ModuleRuntime[None]", registrar: "ToolRegistrar") -> None:
    @registrar.tool("list_images")
    async def tool_list_images() -> str:
        client = await rt.client()
        return await list_images(client)

    @registrar.tool("pull_image")
    async def tool_pull_image(
        repository: Annotated[str, _REPOSITORY], tag: Annotated[str, _TAG] = "latest"
    ) -> str:
        client = await rt.client()
        return await pull_image(client, repository, tag)

    @registrar.tool("delete_image")
    async def tool_delete_image(
        repository: Annotated[str, _REPOSITORY], tag: Annotated[str, _TAG] = "latest"
    ) -> str:
        client = await rt.client()
        return await delete_image(client, repository, tag)
