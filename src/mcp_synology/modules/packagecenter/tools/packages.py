"""Package Center's package tools."""

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from mcp_synology.modules.packagecenter.installation import install_package, update_package
from mcp_synology.modules.packagecenter.packages import (
    browse_packages,
    control_package,
    list_packages,
    uninstall_package,
)

if TYPE_CHECKING:
    from mcp_synology.modules.registrar import ToolRegistrar
    from mcp_synology.modules.runtime import ModuleRuntime

_INSTALLED = Field(description="The installed package's ID (or name), as list_packages shows it.")


def register(rt: "ModuleRuntime[None]", registrar: "ToolRegistrar") -> None:
    @registrar.tool("list_packages")
    async def tool_list_packages(
        check_updates: Annotated[
            bool,
            Field(description="Look up newer versions in the catalog (default true; slower)."),
        ] = True,
    ) -> str:
        client = await rt.client()
        return await list_packages(client, check_updates=check_updates)

    @registrar.tool("browse_packages")
    async def tool_browse_packages(
        query: Annotated[
            str | None,
            Field(description="Show only packages whose name, ID or description holds this."),
        ] = None,
        source: Annotated[
            str | None,
            Field(
                description="Show only packages from a source whose name holds this (`Synology`)."
            ),
        ] = None,
        include_beta: Annotated[
            bool, Field(description="Include beta releases (default false).")
        ] = False,
        offset: Annotated[int, Field(description="Skip this many packages.")] = 0,
        limit: Annotated[int, Field(description="Show at most this many (1–200).")] = 50,
    ) -> str:
        client = await rt.client()
        return await browse_packages(
            client, query=query, source=source, include_beta=include_beta, offset=offset,
            limit=limit,
        )  # fmt: skip

    @registrar.tool("control_package")
    async def tool_control_package(
        package: Annotated[str, _INSTALLED],
        action: Annotated[Literal["start", "stop"], Field(description="`start` or `stop`.")],
    ) -> str:
        client = await rt.client()
        return await control_package(client, package, action)

    @registrar.tool("update_package")
    async def tool_update_package(package: Annotated[str, _INSTALLED]) -> str:
        client = await rt.client()
        return await update_package(client, package)

    @registrar.tool("install_package")
    async def tool_install_package(
        package: Annotated[
            str, Field(description="The package's ID (or name), as browse_packages shows it.")
        ],
    ) -> str:
        client = await rt.client()
        return await install_package(client, package)

    @registrar.tool("uninstall_package")
    async def tool_uninstall_package(package: Annotated[str, _INSTALLED]) -> str:
        client = await rt.client()
        return await uninstall_package(client, package)
