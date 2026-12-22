"""Package Center module: MODULE_INFO, register().

DSM's Package Center: installed packages and their updates, the catalog with added package
sources, starting and stopping, updating, installing and uninstalling
(docs/specs/packagecenter-module-spec.md). Every API is administrator-only.
"""

from typing import TYPE_CHECKING

from mcp.types import ToolAnnotations

from mcp_synology.modules import (
    ApiRequirement,
    ModuleInfo,
    PermissionTier,
    ToolInfo,
)
from mcp_synology.modules.packagecenter import instructions
from mcp_synology.modules.registrar import ToolRegistrar
from mcp_synology.modules.runtime import ModuleRuntime

if TYPE_CHECKING:
    from mcp_synology.modules import RegisterContext

_ANNO_CONTROL = ToolAnnotations(read_only_hint=False, destructive_hint=False)
# Updating and installing download from Synology or an added source on the internet.
_ANNO_DOWNLOAD = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
_ANNO_DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
# Adding a source lets packages from a new publisher be installed.
_ANNO_ADD_SOURCE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, open_world_hint=True
)

_ADMIN = " Needs a DSM administrator account."

MODULE_INFO = ModuleInfo(
    name="packagecenter",
    description="Package Center: installed packages, updates, the catalog and package sources",
    needs="a DSM administrator account",
    instructions=instructions.section,
    required_apis=[
        ApiRequirement(api_name="SYNO.Core.Package", min_version=2),
        ApiRequirement(api_name="SYNO.Core.Package.Server", min_version=2, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Feed", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Control", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Installation", min_version=2, optional=True),
        ApiRequirement(
            api_name="SYNO.Core.Package.Installation.Download", min_version=1, optional=True
        ),
        ApiRequirement(api_name="SYNO.Core.Package.Uninstallation", min_version=1, optional=True),
    ],
    tools=[
        ToolInfo(
            name="list_packages",
            description=(
                "List the packages installed on the NAS: name, ID, version, status (running or "
                "stopped) and, unless check_updates is false, the newer version Package Center's "
                "catalog offers, from Synology and from any added package source." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="List installed packages",
        ),
        ToolInfo(
            name="browse_packages",
            description=(
                "Browse Package Center's catalog: Synology's packages and those of the package "
                "sources added to Package Center (SynoCommunity, for example), with version, "
                "source and whether each is installed. Search by name, ID or description, or "
                "by source." + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="Browse the Package Center catalog",
        ),
        ToolInfo(
            name="list_package_sources",
            description=(
                "List the package sources added to Package Center (Settings > Package Sources): "
                "name and location. Synology's own source is always there and isn't listed."
                + _ADMIN
            ),
            permission_tier=PermissionTier.READ,
            title="List package sources",
        ),
        ToolInfo(
            name="control_package",
            description=(
                "Start or stop an installed package, and report its status afterwards. "
                "Stopping a package stops what it serves. Refuses to stop Container Manager "
                "when this server runs in it." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_CONTROL,
            title="Start or stop a package",
        ),
        ToolInfo(
            name="update_package",
            description=(
                "Update an installed package to the newest version in Package Center's catalog "
                "(Synology's or the package source it came from), never to another publisher's "
                "package of the same ID. Follows the download for up to 40 seconds; if it's "
                "still downloading, calling again later finishes it. The package restarts during "
                "the update." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DOWNLOAD,
            title="Update a package",
        ),
        ToolInfo(
            name="install_package",
            description=(
                "Install a package from Package Center's catalog (Synology's or an added package "
                "source), on the default volume. Follows the download for up to 40 seconds; if "
                "it's still downloading, calling again later finishes it. A package that needs a "
                "license or settings during installation must be installed in Package Center, and "
                "the packages it depends on must be installed first." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DOWNLOAD,
            title="Install a package",
        ),
        ToolInfo(
            name="uninstall_package",
            description=(
                "Uninstall a package. Refuses one DSM links with another installed package, "
                "since one may need the other, and Container Manager when this server runs in it. "
                "What the package stored in its own folders may be removed with it." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Uninstall a package",
        ),
        ToolInfo(
            name="add_package_source",
            description=(
                "Add a package source to Package Center (as Settings > Package Sources does), "
                "so its packages show in browse_packages and can be installed. Only add a source "
                "the user trusts." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_ADD_SOURCE,
            title="Add a package source",
        ),
        ToolInfo(
            name="delete_package_source",
            description=(
                "Delete a package source from Package Center. Packages installed from it stay "
                "installed but get no more updates from it." + _ADMIN
            ),
            permission_tier=PermissionTier.WRITE,
            annotations=_ANNO_DESTRUCTIVE,
            title="Delete a package source",
        ),
    ],
    discovery_tools=("list_packages",),
)


def register(ctx: "RegisterContext") -> None:
    """Register the Package Center tools allowed for this connection."""
    from mcp_synology.modules.packagecenter.tools import packages, sources

    rt = ModuleRuntime(ctx, None)
    registrar = ToolRegistrar(ctx, MODULE_INFO)
    packages.register(rt, registrar)
    sources.register(rt, registrar)
    registrar.serve()
