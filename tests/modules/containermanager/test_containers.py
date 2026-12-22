"""Container Manager's container tools against replies shaped as the spec's sources show."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from mcp_synology.core import own_container
from mcp_synology.modules.containermanager import containers as mod
from mcp_synology.modules.containermanager.containers import (
    control_container,
    delete_container,
    get_container,
    get_container_logs,
    get_container_usage,
    list_containers,
    status_text,
    uptime,
)
from tests.modules.containermanager.dsm import FakeDsm, err, flat, ok
from tests.modules.containermanager.fixtures import (
    APIS,
    CONTAINERS,
    DETAILS,
    LOGS,
    NOW,
    RESOURCES,
    container,
    container_details,
    details_of,
)

C = "SYNO.Docker.Container"


def fake(**routes: Any) -> FakeDsm:
    base = {
        (C, "list"): ok(CONTAINERS),
        (C, "get"): container_details,
        ("SYNO.Docker.Container.Resource", "get"): ok(RESOURCES),
        ("SYNO.Docker.Container.Log", "get"): ok(LOGS),
    }
    base.update({tuple(k.split("/")): v for k, v in routes.items()})  # type: ignore[misc]
    return FakeDsm(APIS, base)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod.time, "time", lambda: NOW)


class TestListContainers:
    async def test_every_container_with_its_use(self) -> None:
        dsm = fake()
        text = await dsm.run(list_containers)
        assert dsm.unmatched == []
        assert "Containers (2 of 3 running)" in text
        assert flat("web running") in flat(text)
        assert "plex  exited (exit code 137)" in text
        assert "1.2%" in text and "20.1 MiB" in text
        assert "site" in text
        # Pinned to v1, every value JSON-encoded.
        sent = dsm.calls(C, "list")[0]
        assert sent["version"] == "1" and sent["type"] == '"all"' and sent["limit"] == "-1"

    @pytest.mark.parametrize(
        ("status", "shown", "hidden"), [("running", "web", "plex"), ("stopped", "plex", "web")]
    )
    async def test_filter(self, status: str, shown: str, hidden: str) -> None:
        text = await fake().run(list_containers, status=status)
        assert f"\n  {shown} " in text and f"\n  {hidden} " not in text

    async def test_a_bad_filter_is_refused(self) -> None:
        error = await fake().fail(list_containers, status="paused")
        assert error["code"] == "invalid_parameter"

    async def test_no_answer_about_resource_use_is_a_note_too(self) -> None:
        dsm = fake(**{"SYNO.Docker.Container.Resource/get": no_answer})
        text = await dsm.run(list_containers)
        assert "Containers (2 of 3 running)" in text
        assert "CPU and memory: no answer (ReadTimeout)" in text

    async def test_without_resource_use_a_note(self) -> None:
        dsm = fake(**{"SYNO.Docker.Container.Resource/get": err(117)})
        text = await dsm.run(list_containers)
        assert "CPU and memory: couldn't be read (DSM error 117)" in text

    async def test_resource_api_missing(self) -> None:
        text = await fake().run(list_containers, missing=("SYNO.Docker.Container.Resource",))
        assert "CPU and memory: not available on this NAS" in text

    async def test_non_admin(self) -> None:
        error = await fake(**{f"{C}/list": err(105)}).fail(list_containers)
        assert error["code"] == "permission_denied"
        assert "administrator" in error["suggestion"]

    async def test_container_manager_missing(self) -> None:
        error = await fake().fail(list_containers, missing=(C,))
        assert error["code"] == "api_not_found"
        assert "Package Center" in error["suggestion"]

    async def test_other_dsm_error(self) -> None:
        error = await fake(**{f"{C}/list": err(117)}).fail(list_containers)
        assert "DSM error 117" in error["message"]


class TestUptime:
    def test_from_started_at(self) -> None:
        assert uptime(container("a"), NOW) == "16d 9h"

    def test_from_up_time_epoch(self) -> None:
        c = container("a")
        c["State"].pop("StartedAt")
        assert uptime(c, NOW) == "16d 9h"

    def test_from_up_time_seconds(self) -> None:
        c = container("a", up_time=3725)
        c["State"]["StartedAt"] = "garbage"
        assert uptime(c, NOW) == "1h 2m"

    @pytest.mark.parametrize(("seconds", "shown"), [(125, "2m"), (7, "7s")])
    def test_short(self, seconds: int, shown: str) -> None:
        c = container("a", up_time=seconds)
        c.pop("State")
        assert uptime(c, NOW) == shown

    def test_none(self) -> None:
        c = container("a", up_time=None)
        c.pop("State")
        assert uptime(c, NOW) == "—"
        assert uptime(container("b", running=False), NOW) == "—"

    def test_status_flags(self) -> None:
        c = container("a", running=False)
        c["State"].update(Restarting=True, OOMKilled=True)
        assert status_text(c) == "exited (exit code 137), restarting, killed for lack of memory"


class TestGetContainer:
    async def test_details_without_secret_values(self) -> None:
        dsm = fake()
        text = await dsm.run(get_container, "/web")
        assert dsm.calls(C, "get")[0]["name"] == '"web"'
        for part in (
            "Container web", "Restart count:", "on-failure (at most 5 tries)",
            "all addresses:8080 → 80/tcp",
            "site_default (172.18.0.2)", "512 MiB", "DB_PASSWORD, TZ", "Auto-restart (DSM):",
            "/volume1/docker/site/html → /usr/share/nginx/html (read-only)", "Project:",
        ):  # fmt: skip
            assert part in text, part
        assert "hunter2" not in text

    async def test_by_id_prefix(self) -> None:
        text = await fake().run(get_container, "plex0123456789")
        assert "Container plex" in text

    async def test_unknown_name(self) -> None:
        error = await fake().fail(get_container, "nope")
        assert error["code"] == "not_found"
        assert error["valid"] == ["db", "plex", "web"]

    async def test_last_error_and_finish(self) -> None:
        details = copy.deepcopy(DETAILS)
        details["details"]["State"].update(Error="boom", FinishedAt="2025-12-02T00:00:00Z")
        details["details"]["HostConfig"] = {}
        details["details"]["NetworkSettings"] = {}
        text = await fake(**{f"{C}/get": ok(details)}).run(get_container, "web")
        assert "Last error:" in text and "boom" in text
        assert "2025-12-02T00:00:00Z" in text
        assert "none published" in text


class TestCommand:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("cloudflared tunnel run --token eyJhIjoi", "cloudflared tunnel run --token ***"),
            (
                "redis-server --requirepass=hunter2 --port 1",
                "redis-server --requirepass=*** --port 1",
            ),
            ("sh -c 'app --api-key \"hunter2 x\" -v'", "sh -c 'app --api-key *** -v'"),
            ("app DB_PASSWORD=hunter2 go", "app DB_PASSWORD=*** go"),
            (
                "['redis-server', '--requirepass', 'hunter2']",
                "['redis-server', '--requirepass', ***]",
            ),
            ("app --no-auth --port 80", "app --no-auth --port 80"),
            ("nginx -g daemon off;", "nginx -g daemon off;"),
        ],
    )
    async def test_credentials_are_masked(self, command: str, expected: str) -> None:
        listing = copy.deepcopy(CONTAINERS)
        listing["containers"][0]["cmd"] = command
        text = await fake(**{f"{C}/list": ok(listing)}).run(get_container, "web")
        line = next(row for row in text.splitlines() if row.strip().startswith("Command:"))
        assert line.split(":", 1)[1].strip() == expected
        assert "hunter2" not in text and "eyJ" not in text


def no_answer(_: dict[str, str]) -> dict[str, Any]:
    raise httpx.ReadTimeout("")


class TestLogs:
    async def test_oldest_first_and_paging(self) -> None:
        dsm = fake()
        text = await dsm.run(get_container_logs, "web", limit=2, keyword="sec")
        sent = dsm.calls("SYNO.Docker.Container.Log", "get")[0]
        assert sent["sort_dir"] == '"DESC"' and sent["keyword"] == '"sec"' and sent["from"] == '""'
        assert text.index("first") < text.index("second")
        assert "pass offset=2 for older lines" in text

    async def test_none(self) -> None:
        text = await fake(**{"SYNO.Docker.Container.Log/get": ok({"logs": []})}).run(
            get_container_logs, "web", keyword="x"
        )
        assert "No log lines matching 'x'." in text

    @pytest.mark.parametrize(
        ("kwargs", "param"), [({"limit": 0}, "limit"), ({"offset": -1}, "offset")]
    )
    async def test_range(self, kwargs: dict[str, int], param: str) -> None:
        dsm = fake()
        error = await dsm.fail(get_container_logs, "web", **kwargs)
        assert error["param"] == param and dsm.seen == []


async def test_usage() -> None:
    text = await fake().run(get_container_usage)
    assert (
        "Container resource use" in text and "0.5%" in text and "Stopped containers show 0." in text
    )


class TestControl:
    async def test_restart(self) -> None:
        dsm = fake(**{f"{C}/restart": ok()})
        text = await dsm.run(control_container, "web", "restart")
        assert dsm.calls(C, "restart")[0]["name"] == '"web"'
        assert "Restarted web. Status now: running." in text

    async def test_start_a_stopped_one(self) -> None:
        dsm = fake(**{f"{C}/start": ok()})
        text = await dsm.run(control_container, "plex", "start")
        assert dsm.calls(C, "start") and "Started plex" in text

    @pytest.mark.parametrize(("name", "action"), [("web", "start"), ("plex", "stop")])
    async def test_nothing_to_do(self, name: str, action: str) -> None:
        dsm = fake()
        text = await dsm.run(control_container, name, action)
        assert "nothing was changed" in text and not dsm.calls(C, action)

    async def test_bad_action(self) -> None:
        error = await fake().fail(control_container, "web", "pause")
        assert error["param"] == "action"

    @pytest.mark.parametrize("failure", [ok({}), err(117), no_answer])
    async def test_a_failed_read_back_is_not_a_failed_action(self, failure: Any) -> None:
        def listing(_: dict[str, str]) -> dict[str, Any]:
            if not dsm.calls(C, "restart"):
                return ok(CONTAINERS)
            return failure(_) if callable(failure) else failure  # type: ignore[no-any-return]

        dsm = fake(**{f"{C}/restart": ok(), f"{C}/list": listing})
        text = await dsm.run(control_container, "web", "restart")
        assert "DSM accepted the restart of web" in text and "list_containers" in text


ME = "server0123456789abcdef0123456789"


def _own(monkeypatch: pytest.MonkeyPatch, own_id: str = ME, **routes: Any) -> FakeDsm:
    """The NAS that runs this server, its Tailscale sidecar and another container."""
    monkeypatch.setattr(own_container, "own_container_ids", lambda: frozenset({own_id}))
    sidecar = "sidecar0123456789abcdef0123456789"
    listing = {
        "containers": [
            container("server", project="mcp"),
            container("sidecar", project="mcp"),
            container("plex"),
        ]
    }

    def details(q: dict[str, str]) -> dict[str, Any]:
        name = q["name"].strip('"')
        if name == "plex":
            return ok(details_of(name))
        network = f"container:{sidecar}" if name == "server" else "bridge"
        return ok(details_of(name, project="mcp", network=network))

    base = {f"{C}/list": ok(listing), f"{C}/get": details}
    for action in ("start", "stop", "restart", "delete"):
        base[f"{C}/{action}"] = ok()
    return fake(**{**base, **routes})


class TestOwnServer:
    """A remote client can't stop the server it talks through: nothing could start it again."""

    @pytest.mark.parametrize("name", ["server", "sidecar"])
    @pytest.mark.parametrize("action", ["stop", "restart"])
    async def test_control_refuses(
        self, monkeypatch: pytest.MonkeyPatch, name: str, action: str
    ) -> None:
        dsm = _own(monkeypatch)
        error = await dsm.fail(control_container, name, action)
        assert error["code"] == "not_supported" and "this server" in error["message"]
        assert not dsm.calls(C, action)

    async def test_the_sidecar_without_a_project(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without labels, the server's own network mode names the sidecar."""
        listing = {"containers": [container("server"), container("sidecar"), container("plex")]}
        network = "container:sidecar0123456789abcdef0123456789"
        dsm = _own(
            monkeypatch,
            **{
                f"{C}/list": ok(listing),
                f"{C}/get": lambda q: ok(details_of(q["name"].strip('"'), network=network)),
            },
        )
        error = await dsm.fail(control_container, "sidecar", "stop")
        assert "this server" in error["message"]

    @pytest.mark.parametrize("labels", [None, {}])
    async def test_labels_only_in_the_details(
        self, monkeypatch: pytest.MonkeyPatch, labels: dict[str, str] | None
    ) -> None:
        """`Container list` may carry no labels (spec, open item 9). Only the sidecar's ID is
        known here, as on a NAS with cgroup v2."""
        bare = [container(n) for n in ("server", "sidecar", "plex")]
        for c in bare:
            c["Labels"] = labels
        dsm = _own(
            monkeypatch,
            "sidecar0123456789abcdef0123456789",
            **{f"{C}/list": ok({"containers": bare})},
        )
        error = await dsm.fail(control_container, "server", "stop")
        assert "this server" in error["message"]
        assert "Stopped plex" in await dsm.run(control_container, "plex", "stop")

    async def test_delete_refuses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dsm = _own(monkeypatch)
        error = await dsm.fail(delete_container, "server", force=True)
        assert "this server" in error["message"] and not dsm.calls(C, "delete")

    async def test_others_and_start_go_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dsm = _own(monkeypatch)
        assert "Restarted plex" in await dsm.run(control_container, "plex", "restart")
        assert "already running" in await dsm.run(control_container, "sidecar", "start")


class TestDelete:
    async def test_delete_keeping_settings(self) -> None:
        dsm = fake(**{f"{C}/delete": ok()})
        text = await dsm.run(delete_container, "plex", keep_settings=True)
        sent = dsm.calls(C, "delete")[0]
        assert sent["preserve_profile"] == "true" and sent["force"] == "false"
        assert "settings were kept" in text

    async def test_running_needs_force(self) -> None:
        listing = copy.deepcopy(CONTAINERS)
        listing["containers"].append(container("solo"))
        dsm = fake(**{f"{C}/list": ok(listing), f"{C}/get": ok(details_of("solo")),
                      f"{C}/delete": ok()})  # fmt: skip
        error = await dsm.fail(delete_container, "solo")
        assert error["param"] == "force"
        text = await dsm.run(delete_container, "solo", force=True)
        assert "Deleted the container solo." in text

    async def test_project_container_refused(self) -> None:
        dsm = fake()
        error = await dsm.fail(delete_container, "web", force=True)
        assert "belongs to the project 'site'" in error["message"]
        assert not dsm.calls(C, "delete")

    async def test_the_project_is_read_from_the_details(self) -> None:
        """A list without labels must not read as "no project" (spec, open item 9)."""
        listing = copy.deepcopy(CONTAINERS)
        for c in listing["containers"]:
            c.pop("Labels")
        dsm = fake(**{f"{C}/list": ok(listing), f"{C}/delete": ok()})
        error = await dsm.fail(delete_container, "web", force=True)
        assert "belongs to the project 'site'" in error["message"]
        assert not dsm.calls(C, "delete")

    @pytest.mark.parametrize("reply", [ok({}), ok({"details": {"Config": {"Env": []}}})])
    async def test_refuses_when_the_project_cannot_be_read(self, reply: Any) -> None:
        dsm = fake(**{f"{C}/get": reply, f"{C}/delete": ok()})
        error = await dsm.fail(delete_container, "plex")
        assert "whether plex belongs to a project" in error["message"]
        assert not dsm.calls(C, "delete")
