"""Container Manager module: MODULE_INFO, register().

DSM's Container Manager (the Docker package before DSM 7.2): containers, Compose projects,
images and logs (docs/specs/containermanager-module-spec.md). Every API is
administrator-only.
"""

from typing import TYPE_CHECKING

from mcp.types import ToolAnnotations

from mcp_synology.modules import (
    ApiRequirement,
    ModuleInfo,
    PermissionTier,
    ToolInfo,
)
from mcp_synology.modules.containermanager import instructions
from mcp_synology.modules.registrar import ToolRegistrar
from mcp_synology.modules.runtime import ModuleRuntime

if TYPE_CHECKING:
    from mcp_synology.modules import RegisterContext

# Starting, stopping or restarting interrupts what a container serves, but can be undone. A
# project's build can't: what its containers stored outside their mounts goes with them.
_ANNO_CONTROL = ToolAnnotations(read_only_hint=False, destructive_hint=False)
# A pull reaches out to a registry on the internet.
_ANNO_PULL = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
_ANNO_DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_ADMIN = " Needs a DSM administrator account."

MODULE_INFO = ModuleInfo(
    name="containermanager",
    description="Container Manager (Docker): containers, Compose projects, images and logs",
    package="Container Manager",
    needs="a DSM administrator account",
    instructions=instructions.section,
    required_apis=[
        ApiRequirement(api_name="SYNO.Docker.Container", min_version=1),
        ApiRequirement(api_name="SYNO.Docker.Container.Resource", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Container.Log", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Project", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Image", min_version=1, optional=True),
    ],
    tools=[
        ToolInfo(
            name="list_containers",
            description=(
                "List Container Manager's containers: name, status (with the exit code of one "
                "that stopped), how long each has been up, its image, the Compose project it "
                "belongs to, and live CPU and memory use. Filter by running or stopped."
                + _ADMIN
                + " For one container's ports, mounts, networks and restart policy, use "
                "get_container."
            ),
            permission_tier=PermissionTier.READ,
            title="List containers",
        ),
        ToolInfo(
            name="get_container",
            description=(
                "Get one container's details: status, start and finish times, restart count, "
                "image and image ID, project, command (with values of options named like "
                "credentials masked), restart policy, published ports, "
                "networks with addresses, mounts, memory limit, whether it's privileged, and "
                "the names (never the values) of its environment variables." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="Get container details",
        ),
        ToolInfo(
            name="get_container_logs",
            description=(
                "Get a container's recent log lines (stdout and stderr, with times), newest "
                "first from DSM and shown oldest first, optionally only lines holding a "
                "keyword. Page back with offset." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="Get container logs",
        ),
        ToolInfo(
            name="get_container_usage",
            description=(
                "Get every container's live CPU use, memory use and memory as a share of the "
                "NAS's memory, as Container Manager reports them." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="Get container resource use",
        ),
        ToolInfo(
            name="list_projects",
            description=(
                "List Container Manager's projects (Docker Compose): name, status (running, "
                "stopped, error), how many containers each has, its folder on the NAS and its "
                "ID." + _ADMIN + " For a project's containers and compose file, use get_project."
            ),
            permission_tier=PermissionTier.READ,
            title="List Container Manager projects",
        ),
        ToolInfo(
            name="get_project",
            description=(
                "Get one Container Manager project (Docker Compose): status, folder, created "
                "and updated times, web portal, each container with its service, status and "
                "image, and, on request, its compose file." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="Get Container Manager project",
        ),
        ToolInfo(
            name="list_images",
            description=(
                "List the container images on the NAS: repository, tags, size, when each was "
                "created, whether DSM sees an update for it in the registry, and whether a "
                "container uses it." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="List container images",
        ),
        ToolInfo(
            name="control_container",
            description=(
                "Start, stop or restart a container, and report its status afterwards. "
                "Stopping interrupts whatever the container serves. A container that belongs "
                "to a project is better started and stopped with control_project. Refuses to "
                "stop or restart the container this server itself runs in." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_CONTROL,
            title="Start, stop or restart a container",
        ),
        ToolInfo(
            name="control_project",
            description=(
                "Start, stop, restart or build a Container Manager project (Docker Compose), "
                "and report its status afterwards. Build creates the project's containers again "
                "from its compose file and the images on the NAS: use it after editing the "
                "compose file or pulling a newer image. What the containers stored outside "
                "their mounted folders and volumes is lost in a build, so confirm it with the "
                "user first. Stopping interrupts what the project serves. Refuses to stop, "
                "restart or build the project this server itself runs in." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Start, stop, restart or build a project",
        ),
        ToolInfo(
            name="pull_image",
            description=(
                "Pull a container image from the registry Container Manager uses (Docker Hub "
                "by default), for a new image or a newer version of one on the NAS. Follows the "
                "pull for up to 40 seconds, then leaves it running in Container Manager. A "
                "running container keeps its old image until it's recreated." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_PULL,
            title="Pull a container image",
        ),
        ToolInfo(
            name="delete_container",
            description=(
                "Delete a container that isn't part of a project. Refuses a running container "
                "unless force is true. What the container stored outside its mounted folders "
                "is lost." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Delete a container",
        ),
        ToolInfo(
            name="delete_project",
            description=(
                "Delete a stopped Container Manager project (Docker Compose) from Container "
                "Manager. Refuses a running project. The files in its folder are kept unless "
                "delete_content is true." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Delete a Container Manager project",
        ),
        ToolInfo(
            name="delete_image",
            description=(
                "Delete a container image from the NAS. Refuses an image a container uses; it "
                "can be pulled again later." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Delete a container image",
        ),
    ],
    discovery_tools=("list_containers",),
)


def register(ctx: "RegisterContext") -> None:
    """Register the Container Manager tools allowed for this connection."""
    from mcp_synology.modules.containermanager.tools import containers, images, projects

    rt = ModuleRuntime(ctx, None)
    registrar = ToolRegistrar(ctx, MODULE_INFO)
    containers.register(rt, registrar)
    projects.register(rt, registrar)
    images.register(rt, registrar)
    registrar.serve()
