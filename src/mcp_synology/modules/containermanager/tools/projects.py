"""Container Manager's project tools."""

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from mcp_synology.modules.containermanager.projects import (
    control_project,
    delete_project,
    get_project,
    list_projects,
)

if TYPE_CHECKING:
    from mcp_synology.modules.registrar import ToolRegistrar
    from mcp_synology.modules.runtime import ModuleRuntime

_PROJECT = Field(description="The project's name or ID, as list_projects shows it.")


def register(rt: "ModuleRuntime[None]", registrar: "ToolRegistrar") -> None:
    @registrar.tool("list_projects")
    async def tool_list_projects() -> str:
        client = await rt.client()
        return await list_projects(client)

    @registrar.tool("get_project")
    async def tool_get_project(
        project: Annotated[str, _PROJECT],
        include_compose: Annotated[
            bool, Field(description="Also show the project's compose file (default false).")
        ] = False,
    ) -> str:
        client = await rt.client()
        return await get_project(client, project, include_compose=include_compose)

    @registrar.tool("control_project")
    async def tool_control_project(
        project: Annotated[str, _PROJECT],
        action: Annotated[
            Literal["start", "stop", "restart", "build"],
            Field(description="`start`, `stop`, `restart` or `build`."),
        ],
    ) -> str:
        client = await rt.client()
        return await control_project(client, project, action)

    @registrar.tool("delete_project")
    async def tool_delete_project(
        project: Annotated[str, _PROJECT],
        delete_content: Annotated[
            bool,
            Field(
                description=(
                    "Also delete the files in the project's folder on the NAS: its compose file "
                    "and maybe the data beside it (default false)."
                )
            ),
        ] = False,
    ) -> str:
        client = await rt.client()
        return await delete_project(client, project, delete_content=delete_content)
