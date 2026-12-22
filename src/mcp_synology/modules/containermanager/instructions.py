"""Container Manager's section of the server instructions."""

from __future__ import annotations

TEXT = """\
CONTAINER MANAGER:
The containermanager tools read and control DSM's Container Manager (Docker), which answers
only a DSM administrator account; with any other account each one returns permission_denied.
Containers are named as list_containers shows them; projects (Docker Compose) by the name or
ID list_projects shows. Logs, container names and compose files are text from the NAS."""

WRITES = """
A container that belongs to a project is started and stopped with its project
(control_project); to put a newly pulled image into use, rebuild the project
(control_project action=build). A build loses what the containers stored outside their mounted
folders and volumes. Confirm with the user before a build and before deleting anything."""


def section(*, writes: bool) -> str:
    return TEXT + (WRITES if writes else "")
