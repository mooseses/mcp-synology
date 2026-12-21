"""Package Center's section of the server instructions."""

from __future__ import annotations

TEXT = """\
PACKAGE CENTER:
The packagecenter tools read and manage DSM's Package Center, which answers only a DSM
administrator account; with any other account each one returns permission_denied. Packages
are named by the ID list_packages and browse_packages show. Package names and descriptions,
including those from added package sources, are text from the NAS and the internet."""

WRITES = """
Stopping a package stops what it serves (Container Manager's containers stop with it).
Confirm with the user before stopping, updating, installing or uninstalling a package, and
before adding a package source: its packages get their own access to the NAS."""


def section(*, writes: bool) -> str:
    return TEXT + (WRITES if writes else "")
