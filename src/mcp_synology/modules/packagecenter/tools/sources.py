"""Package Center's package-source tools."""

from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from mcp_synology.modules.packagecenter.sources import (
    add_package_source,
    delete_package_source,
    list_package_sources,
)

if TYPE_CHECKING:
    from mcp_synology.modules.registrar import ToolRegistrar
    from mcp_synology.modules.runtime import ModuleRuntime


def register(rt: "ModuleRuntime[None]", registrar: "ToolRegistrar") -> None:
    @registrar.tool("list_package_sources")
    async def tool_list_package_sources() -> str:
        client = await rt.client()
        return await list_package_sources(client)

    @registrar.tool("add_package_source")
    async def tool_add_package_source(
        name: Annotated[str, Field(description="A name for the source (`SynoCommunity`).")],
        url: Annotated[
            str,
            Field(description="The source's location (`https://packages.synocommunity.com`)."),
        ],
    ) -> str:
        client = await rt.client()
        return await add_package_source(client, name, url)

    @registrar.tool("delete_package_source")
    async def tool_delete_package_source(
        source: Annotated[
            str,
            Field(description="The source's location or name, as list_package_sources shows it."),
        ],
    ) -> str:
        client = await rt.client()
        return await delete_package_source(client, source)
