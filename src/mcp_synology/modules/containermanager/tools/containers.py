"""Container Manager's container tools."""

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from mcp_synology.modules.containermanager.containers import (
    control_container,
    delete_container,
    get_container,
    get_container_logs,
    get_container_usage,
    list_containers,
)

if TYPE_CHECKING:
    from mcp_synology.modules.registrar import ToolRegistrar
    from mcp_synology.modules.runtime import ModuleRuntime

_NAME = Field(description="The container's name, as list_containers shows it.")


def register(rt: "ModuleRuntime[None]", registrar: "ToolRegistrar") -> None:
    @registrar.tool("list_containers")
    async def tool_list_containers(
        status: Annotated[
            Literal["all", "running", "stopped"],
            Field(description="`all` (default), `running`, or `stopped` (any not running)."),
        ] = "all",
    ) -> str:
        client = await rt.client()
        return await list_containers(client, status=status)

    @registrar.tool("get_container")
    async def tool_get_container(name: Annotated[str, _NAME]) -> str:
        client = await rt.client()
        return await get_container(client, name)

    @registrar.tool("get_container_logs")
    async def tool_get_container_logs(
        name: Annotated[str, _NAME],
        limit: Annotated[int, Field(description="How many log lines to show (1–1000).")] = 100,
        offset: Annotated[
            int, Field(description="Skip this many of the newest lines, to page back.")
        ] = 0,
        keyword: Annotated[
            str | None, Field(description="Show only lines holding this text.")
        ] = None,
    ) -> str:
        client = await rt.client()
        return await get_container_logs(client, name, limit=limit, offset=offset, keyword=keyword)

    @registrar.tool("get_container_usage")
    async def tool_get_container_usage() -> str:
        client = await rt.client()
        return await get_container_usage(client)

    @registrar.tool("control_container")
    async def tool_control_container(
        name: Annotated[str, _NAME],
        action: Annotated[
            Literal["start", "stop", "restart"], Field(description="`start`, `stop` or `restart`.")
        ],
    ) -> str:
        client = await rt.client()
        return await control_container(client, name, action)

    @registrar.tool("delete_container")
    async def tool_delete_container(
        name: Annotated[str, _NAME],
        force: Annotated[
            bool, Field(description="Delete it even while it runs (default false).")
        ] = False,
        keep_settings: Annotated[
            bool,
            Field(
                description=(
                    "Keep DSM's saved settings for it, so starting a container of that name "
                    "creates it again from its image (default false)."
                )
            ),
        ] = False,
    ) -> str:
        client = await rt.client()
        return await delete_container(client, name, force=force, keep_settings=keep_settings)
