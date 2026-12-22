"""What a tool says when the read after a write DSM accepted fails (Container Manager and
Package Center; Photos has its own `read_back`)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, TypeVar

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from mcp_synology.core.errors import SynologyError
from mcp_synology.core.formatting import format_status

if TYPE_CHECKING:
    from collections.abc import Awaitable

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# A write that failed with one of these never reached DSM.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
# How a reply starts that says what became of a write.
ACCEPTED = "DSM accepted"


async def read_back(read: Awaitable[_T]) -> _T | None:
    """``read``'s result, or None when it failed. The write is done by then, so an error here
    would read as the write failing, and a retry would send it again."""
    try:
        return await read
    except (ToolError, SynologyError, httpx.TransportError) as e:
        # A warning: the reply says it, but a log shows it with no tool call to read.
        logger.warning("Reading back after a write DSM accepted failed: %s", type(e).__name__)
        return None


def no_answer_to(error: httpx.TransportError) -> str:
    """In ACCEPTED's place for a write DSM may have carried out without answering."""
    return f"DSM gave no answer ({type(error).__name__}) to"


def unconfirmed(what: str, check: str, sent: str = ACCEPTED) -> str:
    """The reply for a write (``the restart of web``) whose result couldn't be read back."""
    return format_status(
        f"{sent} {what}, but the result couldn't be confirmed: reading it back failed. "
        f"Check with {check} before trying again.",
        success=False,
    )
