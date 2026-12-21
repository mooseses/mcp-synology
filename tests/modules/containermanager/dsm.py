"""A fake DSM for module tests: replies chosen by ``api`` and ``method`` at the HTTP boundary.

A request no route answers gets DSM's 599 and is recorded in ``unmatched``, so a wrong API or
method fails the test instead of getting a canned body."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import httpx
import respx

from mcp_synology.core.client import DsmClient
from mcp_synology.core.client.catalog import ApiCatalog
from mcp_synology.core.state import ApiInfoEntry
from tests.conftest import BASE_URL

Reply = dict[str, Any] | Callable[[dict[str, str]], dict[str, Any]]


def ok(data: Any = None) -> dict[str, Any]:
    return {"success": True, "data": data if data is not None else {}}


def err(code: int) -> dict[str, Any]:
    return {"success": False, "error": {"code": code}}


class FakeDsm:
    def __init__(self, apis: list[str], routes: dict[tuple[str, str], Reply] | None = None) -> None:
        self.apis = apis
        self.routes: dict[tuple[str, str], Reply] = dict(routes or {})
        self.seen: list[dict[str, str]] = []
        self.unmatched: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        self.seen.append(query)
        route = self.routes.get((query.get("api", ""), query.get("method", "")))
        if route is None:
            self.unmatched.append(query)
            return httpx.Response(200, json=err(599))
        reply = route(query) if callable(route) else copy.deepcopy(route)
        return httpx.Response(200, json=reply)

    def calls(self, api: str, method: str) -> list[dict[str, str]]:
        return [q for q in self.seen if q.get("api") == api and q.get("method") == method]

    def client(self, *, missing: tuple[str, ...] = ()) -> DsmClient:
        client = DsmClient(base_url=BASE_URL)
        client.apis = ApiCatalog(
            {
                api: ApiInfoEntry(
                    path="entry.cgi", min_version=1, max_version=3, request_format="JSON"
                )
                for api in self.apis
                if api not in missing
            }
        )
        respx.get(f"{BASE_URL}/webapi/entry.cgi").mock(side_effect=self.handler)
        return client

    async def run(self, fn: Any, *args: Any, missing: tuple[str, ...] = (), **kwargs: Any) -> str:
        with respx.mock:
            client = self.client(missing=missing)
            async with client:
                text: str = await fn(client, *args, **kwargs)
        return text

    async def fail(self, fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Call a tool that must fail; its error envelope's ``error``."""
        from mcp.server.mcpserver.exceptions import ToolError

        try:
            await self.run(fn, *args, **kwargs)
        except ToolError as e:
            error: dict[str, Any] = json.loads(str(e))["error"]
            return error
        raise AssertionError("the tool didn't fail")


def flat(text: str) -> str:
    return " ".join(text.split())
