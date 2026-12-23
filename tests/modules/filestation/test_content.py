"""Tests for modules/filestation/content.py — read_file_content."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import tempfile
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent

from mcp_synology.modules.filestation import FileStationSettings, content
from mcp_synology.modules.filestation.content import (
    CONTENT_IS_DATA,
    media_type,
    read_file_content,
)
from mcp_synology.server.replies import REPLY_LABEL
from tests.conftest import BASE_URL
from tests.modules.filestation.test_registration_state import Nas, connect

if TYPE_CHECKING:
    from pathlib import Path

    from mcp_synology.core.client import DsmClient

OCTET = {"content-type": "application/octet-stream"}
# Every byte value, so nothing on the way may read it as text; then what a reply would mask.
BYTES = bytes(range(256)) + b"\r\npassword=hunter2 https://u:p@nas/?_sid=abc\n"
PATH = "/video/report.pdf"
LIMIT = 1000


@pytest.fixture(autouse=True)
def temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The temporary folder: each test ends with nothing left in it."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def found(size: int | None, **entry: Any) -> httpx.Response:
    additional = {} if size is None else {"size": size}
    file = {"path": PATH, "isdir": False, "additional": additional, **entry}
    return httpx.Response(200, json={"success": True, "data": {"files": [file]}})


def refused(code: int) -> httpx.Response:
    return httpx.Response(
        200, json={"success": True, "data": {"files": [{"path": PATH, "code": code}]}}
    )


def route(getinfo: httpx.Response, download: httpx.Response | Exception | None) -> list[str]:
    """Answer getinfo and the download; the methods called."""
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        method = request.url.params["method"]
        calls.append(method)
        if method == "getinfo":
            return getinfo
        assert request.url.params["path"].strip('"') == PATH
        if isinstance(download, Exception):
            raise download
        assert download is not None, "the download was sent"
        return download

    respx.get(f"{BASE_URL}/webapi/entry.cgi").mock(side_effect=answer)
    return calls


async def refusal(client: DsmClient, **kwargs: Any) -> dict[str, Any]:
    with pytest.raises(ToolError) as caught:
        await read_file_content(client, **{"path": PATH, "server_limit": LIMIT, **kwargs})
    error: dict[str, Any] = json.loads(str(caught.value))["error"]
    return error


class TestReadFileContent:
    @respx.mock
    async def test_the_exact_bytes_and_what_they_are(
        self, mock_client: DsmClient, temp_folder: Path
    ) -> None:
        route(found(len(BYTES)), httpx.Response(200, content=BYTES, headers=OCTET))
        text, part = await read_file_content(mock_client, path=PATH, server_limit=LIMIT)
        assert isinstance(part.resource, BlobResourceContents)
        assert base64.b64decode(part.resource.blob, validate=True) == BYTES
        assert part.resource.mime_type == "application/pdf"
        assert str(part.resource.uri) == "synology:///video/report.pdf"
        fields = dict(
            line.strip().split(":", 1) for line in text.splitlines() if line.startswith("  ")
        )
        assert {k: v.strip() for k, v in fields.items()} == {
            "filename": "report.pdf",
            "path": PATH,
            "media_type": "application/pdf",
            "size_bytes": str(len(BYTES)),
            "sha256": hashlib.sha256(BYTES).hexdigest(),
            "encoding": "base64",
        }
        assert text.endswith(CONTENT_IS_DATA)
        assert list(temp_folder.iterdir()) == []

    @respx.mock
    async def test_an_empty_file(self, mock_client: DsmClient) -> None:
        route(found(0), httpx.Response(200, content=b"", headers=OCTET))
        text, part = await read_file_content(mock_client, path=PATH, server_limit=LIMIT)
        assert isinstance(part.resource, BlobResourceContents)
        assert part.resource.blob == ""
        assert "size_bytes:  0" in text

    @respx.mock
    @pytest.mark.parametrize("max_bytes", [None, LIMIT, LIMIT * 9])
    async def test_a_file_of_exactly_the_limit(
        self, mock_client: DsmClient, max_bytes: int | None
    ) -> None:
        route(found(LIMIT), httpx.Response(200, content=b"x" * LIMIT, headers=OCTET))
        _, part = await read_file_content(
            mock_client, path=PATH, max_bytes=max_bytes, server_limit=LIMIT
        )
        assert isinstance(part.resource, BlobResourceContents)
        assert len(base64.b64decode(part.resource.blob)) == LIMIT

    # A max_bytes above the server's limit doesn't raise it.
    @respx.mock
    @pytest.mark.parametrize("max_bytes", [None, 10, LIMIT * 9])
    async def test_past_the_servers_limit_isnt_downloaded(
        self, mock_client: DsmClient, max_bytes: int | None
    ) -> None:
        calls = route(found(LIMIT + 1), None)
        error = await refusal(mock_client, max_bytes=max_bytes)
        assert calls == ["getinfo"]
        assert error["code"] == "invalid_parameter"
        assert error["param"] == "path"
        assert "1,001 bytes" in error["message"]
        assert "download_file" in error["suggestion"]
        assert "read_content_max_bytes" in error["suggestion"]

    @respx.mock
    async def test_past_max_bytes_says_to_raise_it(self, mock_client: DsmClient) -> None:
        calls = route(found(11), None)
        error = await refusal(mock_client, max_bytes=10)
        assert calls == ["getinfo"]
        assert (error["param"], error["value"]) == ("max_bytes", 10)
        assert "up to this server's limit of 1,000 bytes" in error["suggestion"]

    # A size DSM gave that's out of date, or none at all: the bytes themselves are counted.
    @respx.mock
    @pytest.mark.parametrize("size", [5, None])
    @pytest.mark.parametrize("announced", [True, False])
    async def test_a_file_that_grew_past_the_limit(
        self, mock_client: DsmClient, temp_folder: Path, size: int | None, announced: bool
    ) -> None:
        async def chunks() -> Any:
            for _ in range(LIMIT // 100 + 1):
                yield b"x" * 100

        big = b"x" * (LIMIT + 1)
        body = (
            httpx.Response(200, content=big, headers=OCTET)
            if announced
            else httpx.Response(200, content=chunks(), headers=OCTET)
        )
        route(found(size), body)
        error = await refusal(mock_client)
        assert error["param"] == "path"
        assert "grew, past this server's limit" in error["message"]
        assert list(temp_folder.iterdir()) == []

    @respx.mock
    async def test_a_folder(self, mock_client: DsmClient) -> None:
        calls = route(found(None, isdir=True), None)
        error = await refusal(mock_client)
        assert calls == ["getinfo"]
        assert error["message"] == "Read file content failed: /video/report.pdf is a folder."
        assert "list_files" in error["suggestion"]

    @respx.mock
    @pytest.mark.parametrize(
        ("code", "expected"),
        [(408, "not_found"), (407, "permission_denied"), (105, "permission_denied")],
    )
    async def test_a_path_that_cant_be_read(
        self, mock_client: DsmClient, code: int, expected: str
    ) -> None:
        calls = route(refused(code), None)
        error = await refusal(mock_client)
        assert calls == ["getinfo"]
        assert error["code"] == expected
        assert PATH in error["message"]

    @respx.mock
    async def test_no_entry_for_the_path(self, mock_client: DsmClient) -> None:
        route(httpx.Response(200, json={"success": True, "data": {"files": []}}), None)
        error = await refusal(mock_client)
        assert error["code"] == "filestation_error"

    @respx.mock
    async def test_getinfo_refused(self, mock_client: DsmClient) -> None:
        route(httpx.Response(200, json={"success": False, "error": {"code": 105}}), None)
        error = await refusal(mock_client)
        assert error["code"] == "permission_denied"
        assert error["message"].startswith("Read file content failed")

    @respx.mock
    async def test_a_server_error_for_a_file_thats_there(self, mock_client: DsmClient) -> None:
        route(found(5), httpx.Response(502, text="<html>Bad gateway</html>"))
        error = await refusal(mock_client)
        assert (error["code"], error["retryable"]) == ("unavailable", True)
        assert "answered HTTP 502" in error["message"]

    @respx.mock
    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(200, html="<html>Sign in</html>"),  # a proxy's page
            httpx.Response(200, content=b"abc", headers=OCTET),  # shorter than the file
        ],
        ids=["page", "short"],
    )
    async def test_an_answer_that_isnt_the_file(
        self, mock_client: DsmClient, temp_folder: Path, answer: httpx.Response
    ) -> None:
        route(found(5), answer)
        error = await refusal(mock_client)
        assert error["code"] == "unavailable"
        assert list(temp_folder.iterdir()) == []

    @respx.mock
    async def test_a_dropped_connection_leaves_nothing(
        self, mock_client: DsmClient, temp_folder: Path
    ) -> None:
        route(found(5), httpx.ReadTimeout(""))
        with pytest.raises(httpx.ReadTimeout):
            await read_file_content(mock_client, path=PATH, server_limit=LIMIT)
        assert list(temp_folder.iterdir()) == []

    @respx.mock
    async def test_no_room_in_the_temporary_folder(
        self, mock_client: DsmClient, monkeypatch: pytest.MonkeyPatch, temp_folder: Path
    ) -> None:
        async def full(*_args: object, **_kwargs: object) -> int:
            raise OSError(28, "No space left on device", str(temp_folder / "secret"))

        monkeypatch.setattr(content, "fetch_file", full)
        route(found(5), None)
        error = await refusal(mock_client)
        assert error["code"] == "filesystem_error"
        assert "No space left on device" in error["message"]
        assert str(temp_folder) not in error["message"]
        assert list(temp_folder.iterdir()) == []

    @pytest.mark.parametrize("max_bytes", [0, -1])
    async def test_max_bytes_below_one(self, mock_client: DsmClient, max_bytes: int) -> None:
        error = await refusal(mock_client, max_bytes=max_bytes)
        assert error["param"] == "max_bytes"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.pdf", "application/pdf"),
        ("a.PDF", "application/pdf"),
        ("CV.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("notes.md", "text/markdown"),
        ("a.txt", "text/plain"),
        ("photo.jpg", "image/jpeg"),
        ("a.tar.gz", "application/gzip"),
        ("noextension", "application/octet-stream"),
        (".bashrc", "application/octet-stream"),
        ("a.nosuchtype", "application/octet-stream"),
    ],
)
def test_media_type(name: str, expected: str) -> None:
    assert media_type(name) == expected


def test_the_default_limit_and_its_bounds() -> None:
    assert FileStationSettings().read_content_max_bytes == 10 * 1024 * 1024
    for bad in (0, 50 * 1024 * 1024 + 1):
        with pytest.raises(ValueError, match="read_content_max_bytes"):
            FileStationSettings(read_content_max_bytes=bad)


class SizedNas(Nas):
    """The scripted NAS with one file, whose download can be watched."""

    body = BYTES

    def _answer(self, request: httpx.Request) -> httpx.Response:
        method = request.url.params.get("method")
        if method == "getinfo" and request.url.params["path"].strip('"') == "/s/a.pdf":
            size = {"size": len(self.body)}
            return self._ok({"files": [{"path": "/s/a.pdf", "isdir": False, "additional": size}]})
        if method == "download":
            return httpx.Response(200, content=self.body, headers=OCTET)
        return super()._answer(request)


@pytest.fixture
def file_nas(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("SYNOLOGY_USERNAME", "admin")
    monkeypatch.setenv("SYNOLOGY_PASSWORD", "pw")
    with respx.mock(assert_all_called=False) as router:
        dsm = SizedNas()
        dsm.mount(router)
        yield dsm


class TestThroughTheServer:
    """What an MCP client gets: the server labels and masks a reply on its way out."""

    async def test_the_client_gets_the_file_unchanged(self, file_nas: SizedNas) -> None:
        async with connect() as client:
            result = await client.call_tool("read_file_content", {"path": "/s/a.pdf"})
        assert not result.is_error
        text, part = result.content
        assert isinstance(text, TextContent)
        assert text.text.startswith(REPLY_LABEL)
        assert hashlib.sha256(BYTES).hexdigest() in text.text
        assert isinstance(part, EmbeddedResource)
        assert isinstance(part.resource, BlobResourceContents)
        assert base64.b64decode(part.resource.blob) == BYTES
        assert result.structured_content is None  # the file isn't sent twice

    async def test_the_configured_limit(self, file_nas: SizedNas) -> None:
        async with connect(read_content_max_bytes=len(BYTES) - 1) as client:
            result = await client.call_tool("read_file_content", {"path": "/s/a.pdf"})
        assert result.is_error
        assert isinstance(result.content[0], TextContent)
        assert "past this server's limit" in result.content[0].text

    async def test_one_file_at_a_time(
        self, file_nas: SizedNas, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        running = most = 0
        fetch = content.fetch_file

        async def watched(*args: Any, **kwargs: Any) -> int:
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0)
            try:
                return await fetch(*args, **kwargs)
            finally:
                running -= 1

        monkeypatch.setattr(content, "fetch_file", watched)
        async with connect() as client:
            results = await asyncio.gather(
                *(client.call_tool("read_file_content", {"path": "/s/a.pdf"}) for _ in range(4))
            )
        assert not any(r.is_error for r in results)
        assert most == 1

    async def test_it_is_annotated_read_only(self, file_nas: SizedNas) -> None:
        async with connect() as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
        annotations = tools["read_file_content"].annotations
        assert annotations is not None
        assert annotations.read_only_hint is True
