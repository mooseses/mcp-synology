"""The tool that sends a file's contents to the client."""

from typing import TYPE_CHECKING, Annotated

from mcp.types import EmbeddedResource, TextContent
from pydantic import Field

from mcp_synology.modules.filestation.content import read_file_content
from mcp_synology.modules.filestation.paths import resolve_paths
from mcp_synology.modules.params import WholeCount

if TYPE_CHECKING:
    from mcp_synology.modules.filestation.runtime import FileStationRuntime
    from mcp_synology.modules.registrar import ToolRegistrar


def register(rt: "FileStationRuntime", registrar: "ToolRegistrar") -> None:
    @registrar.tool("read_file_content")
    async def tool_read_file_content(
        path: Annotated[
            str,
            Field(description="The NAS file (`/home/Documents/report.pdf`), not a folder."),
        ],
        max_bytes: Annotated[
            WholeCount | None,
            Field(
                description="Refuse a file larger than this many bytes. Default, and the most "
                "it can be: this server's limit (10 MiB unless configured otherwise)."
            ),
        ] = None,
    ) -> list[TextContent | EmbeddedResource]:
        client = await rt.client()
        [path] = await resolve_paths(client, rt.known_shares, "read_file_content", "path", [path])
        # One at a time: each is held whole in the temporary folder, which a container keeps
        # small (deploy/http), and in memory.
        async with rt.reading_content:
            details, file = await read_file_content(
                client,
                path=path,
                max_bytes=max_bytes,
                server_limit=rt.settings.read_content_max_bytes,
                timeout=rt.download_timeout,
            )
        return [TextContent(type="text", text=rt.reply(details)), file]
