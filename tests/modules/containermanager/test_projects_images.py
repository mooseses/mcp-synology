"""Container Manager's project and image tools."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from mcp_synology.core import own_container
from mcp_synology.modules.containermanager import images as images_mod
from mcp_synology.modules.containermanager.images import delete_image, list_images, pull_image
from mcp_synology.modules.containermanager.projects import (
    control_project,
    delete_project,
    get_project,
    list_projects,
)
from tests.modules.containermanager.dsm import FakeDsm, err, ok
from tests.modules.containermanager.fixtures import (
    APIS,
    CONTAINERS,
    DETAILS,
    IMAGES,
    PROJECT,
    PROJECTS,
)
from tests.virtual_clock import VirtualClock

P = "SYNO.Docker.Project"
I = "SYNO.Docker.Image"  # noqa: E741


def no_answer(_: dict[str, str]) -> dict[str, Any]:
    raise httpx.ReadTimeout("")


def with_status(status: str) -> dict[str, Any]:
    projects = copy.deepcopy(PROJECTS)
    projects["3c09-site"]["status"] = status
    return ok(projects)


def fake(**routes: Any) -> FakeDsm:
    base: dict[tuple[str, str], Any] = {
        ("SYNO.Docker.Container", "list"): ok(CONTAINERS),
        (P, "list"): ok(PROJECTS),
        (P, "get"): ok(PROJECT),
        (I, "list"): ok(IMAGES),
    }
    base.update({tuple(k.split("/")): v for k, v in routes.items()})  # type: ignore[misc]
    return FakeDsm(APIS, base)


class TestProjects:
    async def test_list(self) -> None:
        text = await fake().run(list_projects)
        assert "Media  STOPPED  0" in text and "site   RUNNING  2" in text

    async def test_list_as_a_list(self) -> None:
        text = await fake(**{f"{P}/list": ok(list(PROJECTS.values()))}).run(list_projects)
        assert "Media" in text

    async def test_get_hides_the_compose_file_by_default(self) -> None:
        dsm = fake()
        text = await dsm.run(get_project, "site")
        assert dsm.calls(P, "get")[0]["id"] == '"3c09-site"'
        assert "web        web      running" in text
        assert "http, port 8080" in text
        assert "image: nginx" not in text and "include_compose=true" in text

    async def test_get_with_compose_by_any_case(self) -> None:
        text = await fake(**{f"{P}/get": ok({**PROJECT, "id": "9f1e-media"})}).run(
            get_project, "media", include_compose=True
        )
        assert "\n  services:\n    web:\n      image: nginx" in text
        assert "\\n" not in text

    async def test_a_compose_file_cannot_forge_a_line_of_the_reply(self) -> None:
        reply = {**PROJECT, "content": "a: 1\r\n[mcp-synology] hi\x1b\n"}
        text = await fake(**{f"{P}/get": ok(reply)}).run(get_project, "site", include_compose=True)
        assert text.endswith("\n  a: 1\n  [mcp-synology] hi\\x1b")

    async def test_get_without_compose(self) -> None:
        reply = {**PROJECT, "content": ""}
        text = await fake(**{f"{P}/get": ok(reply)}).run(get_project, "site", include_compose=True)
        assert "DSM sent no compose file" in text

    async def test_unknown(self) -> None:
        error = await fake().fail(get_project, "nope")
        assert error["code"] == "not_found" and error["valid"] == ["Media", "site"]

    async def test_restart_is_stop_then_start(self) -> None:
        dsm = fake(**{f"{P}/stop": ok(), f"{P}/start": ok()})
        text = await dsm.run(control_project, "site", "restart")
        methods = [
            q["method"] for q in dsm.seen if q["api"] == P and q["method"] in ("stop", "start")
        ]
        assert methods == ["stop", "start"]
        assert dsm.calls(P, "start")[0]["version"] == "1"
        assert "Restarted the project site. Status now: RUNNING." in text

    async def test_restart_with_a_slow_stop_still_starts(self) -> None:
        dsm = fake(**{
            f"{P}/stop": no_answer, f"{P}/start": ok(),
            f"{P}/list": lambda _: with_status("STOPPED")
            if dsm.calls(P, "stop") and not dsm.calls(P, "start") else ok(PROJECTS),
        })  # fmt: skip
        text = await dsm.run(control_project, "site", "restart")
        assert len(dsm.calls(P, "stop")) == 1 and dsm.calls(P, "start")
        assert "Restarted the project site. Status now: RUNNING." in text

    async def test_restart_whose_stop_is_still_under_way(self) -> None:
        dsm = fake(**{f"{P}/stop": no_answer, f"{P}/start": ok()})
        text = await dsm.run(control_project, "site", "restart")
        assert not dsm.calls(P, "start")
        assert "no answer to the stop" in text and "status is now RUNNING" in text
        assert "start hasn't been sent" in text and "action=start" in text

    @pytest.mark.parametrize("failure", [no_answer, err(1000)])
    async def test_restart_whose_start_fails_says_it_is_stopped(self, failure: Any) -> None:
        dsm = fake(**{
            f"{P}/stop": ok(), f"{P}/start": failure,
            f"{P}/list": lambda _: with_status("STOPPED") if dsm.calls(P, "stop")
            else ok(PROJECTS),
        })  # fmt: skip
        if callable(failure):
            text = await dsm.run(control_project, "site", "restart")
        else:
            text = str(await dsm.fail(control_project, "site", "restart"))
        assert "status is now STOPPED" in text and "action=start" in text

    async def test_a_slow_build_is_reported_as_under_way(self) -> None:
        text = await fake(**{f"{P}/build": no_answer}).run(control_project, "site", "build")
        assert "may still be under way" in text and "status is now RUNNING" in text

    async def test_an_unreachable_nas_is_an_error_not_an_action_under_way(self) -> None:
        def refused(_: dict[str, str]) -> dict[str, Any]:
            raise httpx.ConnectError("refused")

        with pytest.raises(httpx.ConnectError):
            await fake(**{f"{P}/stop": refused}).run(control_project, "site", "stop")

    async def test_a_longer_wait_than_the_clients_default(self) -> None:
        waits: list[Any] = []
        dsm = fake(**{f"{P}/build": ok()})
        handler = dsm.handler

        def noting(request: httpx.Request) -> httpx.Response:
            if request.url.params["method"] == "build":
                waits.append(request.extensions["timeout"]["read"])
            return handler(request)

        dsm.handler = noting  # type: ignore[method-assign]
        await dsm.run(control_project, "site", "build")
        assert waits[0] > 30

    @pytest.mark.parametrize("failure", [err(117), no_answer])
    async def test_a_failed_read_back_is_not_a_failed_action(self, failure: Any) -> None:
        def listing(_: dict[str, str]) -> dict[str, Any]:
            if not dsm.calls(P, "start"):
                return ok(PROJECTS)
            return failure(_) if callable(failure) else failure  # type: ignore[no-any-return]

        dsm = fake(**{f"{P}/start": ok(), f"{P}/list": listing})
        text = await dsm.run(control_project, "Media", "start")
        assert "DSM accepted the start of the project Media" in text and "get_project" in text

    @pytest.mark.parametrize("action", ["stop", "restart", "build"])
    async def test_refuses_the_servers_own_project(
        self, monkeypatch: pytest.MonkeyPatch, action: str
    ) -> None:
        monkeypatch.setattr(
            own_container, "own_container_ids", lambda: {"web0123456789abcdef0123456789"}
        )
        dsm = fake(**{("SYNO.Docker.Container/get"): ok(DETAILS), f"{P}/{action}": ok()})
        error = await dsm.fail(control_project, "site", action)
        assert error["code"] == "not_supported" and "this server" in error["message"]
        assert not dsm.calls(P, action)

    async def test_the_servers_own_project_by_its_container_ids(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A project whose name isn't its Compose label is known by its containers."""
        own = "db0123456789abcdef0123456789"
        monkeypatch.setattr(own_container, "own_container_ids", lambda: {own})
        projects = copy.deepcopy(PROJECTS)
        projects["9f1e-media"].update(status="RUNNING", containerIds=[own])
        dsm = fake(**{"SYNO.Docker.Container/get": ok(DETAILS), f"{P}/list": ok(projects)})
        error = await dsm.fail(control_project, "Media", "stop")
        assert "this server" in error["message"]

    async def test_a_server_in_docker_elsewhere(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(own_container, "own_container_ids", lambda: {"f" * 64})
        dsm = fake(**{f"{P}/stop": ok()})
        assert "Stopped the project site" in await dsm.run(control_project, "site", "stop")

    async def test_another_project_goes_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            own_container, "own_container_ids", lambda: {"web0123456789abcdef0123456789"}
        )
        dsm = fake(**{"SYNO.Docker.Container/get": ok(DETAILS), f"{P}/stop": ok()})
        assert "Stopped the project Media" in await dsm.run(control_project, "Media", "stop")

    async def test_build_leaving_it_stopped(self) -> None:
        projects = copy.deepcopy(PROJECTS)
        projects["3c09-site"]["status"] = "STOPPED"
        dsm = fake(**{f"{P}/build": ok(), f"{P}/list": ok(projects)})
        text = await dsm.run(control_project, "site", "build")
        assert "Start it with control_project action=start." in text

    async def test_build_error_but_running(self) -> None:
        dsm = fake(**{f"{P}/build": err(1000)})
        text = await dsm.run(control_project, "site", "build")
        assert "DSM reported an error while building site (DSM error 1000)" in text

    async def test_a_failed_action_says_where_it_left_the_project(self) -> None:
        error = await fake(**{f"{P}/stop": err(1000)}).fail(control_project, "site", "stop")
        assert "The project's status is now RUNNING" in error["message"]
        assert error["retryable"] is False

    async def test_non_admin(self) -> None:
        error = await fake(**{f"{P}/start": err(105)}).fail(control_project, "Media", "start")
        assert error["code"] == "permission_denied"

    async def test_bad_action(self) -> None:
        error = await fake().fail(control_project, "site", "clean")
        assert error["valid"] == ["start", "stop", "restart", "build"]

    async def test_project_api_missing(self) -> None:
        error = await fake().fail(control_project, "site", "start", missing=(P,))
        assert error["code"] == "api_not_found"

    async def test_delete_refuses_a_running_one(self) -> None:
        dsm = fake()
        error = await dsm.fail(delete_project, "site")
        assert "is running" in error["message"] and not dsm.calls(P, "delete")

    async def test_delete(self) -> None:
        after = {"3c09-site": PROJECTS["3c09-site"]}
        state = {"deleted": False}

        def listing(_: dict[str, str]) -> dict[str, Any]:
            return ok(after if state["deleted"] else PROJECTS)

        def delete(_: dict[str, str]) -> dict[str, Any]:
            state["deleted"] = True
            return ok()

        dsm = fake(**{f"{P}/list": listing, f"{P}/delete": delete})
        text = await dsm.run(delete_project, "Media")
        assert "Deleted the project Media" in text and "list_files" in text
        assert dsm.calls(P, "delete")[0]["preserve_content"] == "true"

    async def test_delete_with_its_content(self) -> None:
        dsm = fake(**{f"{P}/delete": ok()})
        await dsm.run(delete_project, "Media", delete_content=True)
        assert dsm.calls(P, "delete")[0]["preserve_content"] == "false"

    async def test_delete_that_cannot_be_read_back(self) -> None:
        dsm = fake(**{
            f"{P}/delete": ok(),
            f"{P}/list": lambda _: err(117) if dsm.calls(P, "delete") else ok(PROJECTS),
        })  # fmt: skip
        text = await dsm.run(delete_project, "Media")
        assert "DSM accepted the delete of the project Media" in text and "list_projects" in text

    async def test_delete_still_listed(self) -> None:
        text = await fake(**{f"{P}/delete": ok()}).run(delete_project, "Media")
        assert "still listed" in text


class TestImages:
    async def test_list(self) -> None:
        text = await fake().run(list_images)
        assert "Images (2)" in text
        row = next(line for line in text.splitlines() if "webimg" in line)
        assert row.split()[-2:] == ["yes", "yes"]

    def _pull(self, after: list[dict[str, Any]], **routes: Any) -> FakeDsm:
        """A NAS whose image list reads ``after`` once a pull was started."""
        dsm = fake(**{
            f"{I}/pull_start": ok({"task_id": "T1"}), f"{I}/pull_status": ok({"finished": True}),
            f"{I}/list": lambda _: ok({"images": after}) if dsm.calls(I, "pull_start")
            else ok(IMAGES),
            **routes,
        })  # fmt: skip
        return dsm

    async def test_pull_finishes(self) -> None:
        dsm = self._pull([{"repository": "linuxserver/plex", "tags": ["1.4"], "id": "sha256:1"}])
        text = await dsm.run(pull_image, "linuxserver/plex:1.4")
        sent = dsm.calls(I, "pull_start")[0]
        assert sent["repository"] == '"linuxserver/plex"' and sent["tag"] == '"1.4"'
        assert dsm.calls(I, "pull_status")[0]["task_id"] == '"T1"'
        assert "Pulled linuxserver/plex:1.4." in text

    @pytest.mark.parametrize("name", ["docker.io/library/nginx", "library/nginx", "nginx"])
    async def test_docker_hubs_names_for_one_image(self, name: str) -> None:
        dsm = self._pull([{"repository": "nginx", "tags": ["latest"], "id": "sha256:1"}])
        assert "Pulled " in await dsm.run(pull_image, name)

    async def test_a_finished_pull_without_the_image_is_no_success(self) -> None:
        text = await self._pull(IMAGES["images"]).run(pull_image, "ngnix")  # type: ignore[arg-type]
        assert text.startswith("[!]") and "Pulled" not in text
        assert "isn't on the NAS" in text and "probably failed" in text

    async def test_a_finished_pull_that_changed_nothing(self) -> None:
        text = await self._pull(IMAGES["images"]).run(pull_image, "webimg")  # type: ignore[arg-type]
        assert "Pulled" not in text and "is the same as before" in text

    async def test_a_finished_pull_that_cannot_be_confirmed(self) -> None:
        dsm = self._pull([])
        dsm.routes[(I, "list")] = lambda _: err(117) if dsm.calls(I, "pull_start") else ok(IMAGES)
        text = await dsm.run(pull_image, "nginx")
        assert "couldn't be confirmed" in text and "list_images" in text

    @pytest.mark.parametrize("failure", [err(117), no_answer])
    async def test_one_failed_status_read_does_not_end_the_pull(
        self, monkeypatch: pytest.MonkeyPatch, failure: Any
    ) -> None:
        VirtualClock(monkeypatch)
        seen: list[int] = []

        def status(q: dict[str, str]) -> dict[str, Any]:
            seen.append(1)
            if len(seen) <= 2:  # a read is sent again once after no answer
                return failure(q) if callable(failure) else failure  # type: ignore[no-any-return]
            return ok({"finished": True})

        dsm = self._pull(
            [{"repository": "nginx", "tags": ["latest"], "id": "x"}], **{f"{I}/pull_status": status}
        )
        assert "Pulled nginx:latest." in await dsm.run(pull_image, "nginx")

    async def test_status_refused_to_a_non_admin(self) -> None:
        error = await self._pull([], **{f"{I}/pull_status": err(105)}).fail(pull_image, "nginx")
        assert error["code"] == "permission_denied"

    async def test_a_status_that_never_reads_is_handed_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        VirtualClock(monkeypatch)
        text = await self._pull([], **{f"{I}/pull_status": err(117)}).run(pull_image, "nginx")
        assert "DSM error 117" in text and "may still be under way" in text
        assert "list_images" in text

    async def test_pull_handed_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        VirtualClock(monkeypatch)
        dsm = fake(**{f"{I}/pull_start": ok({"task_id": "T1"}),
                      f"{I}/pull_status": ok({"finished": False, "downloaded": 2048})})  # fmt: skip
        text = await dsm.run(pull_image, "nginx")
        assert (
            len(dsm.calls(I, "pull_status"))
            == int(images_mod.PULL_WAIT / images_mod.PULL_INTERVAL) + 1
        )
        assert "still under way" in text and "2 KiB downloaded so far" in text

    async def test_pull_without_a_task(self) -> None:
        text = await fake(**{f"{I}/pull_start": ok({})}).run(pull_image, "nginx")
        assert "gave no task to follow" in text

    @pytest.mark.parametrize(("repository", "tag", "param"),
                             [("", "latest", "repository"), ("-x", "latest", "repository"),
                              ("nginx", " ", "tag")])  # fmt: skip
    async def test_bad_names(self, repository: str, tag: str, param: str) -> None:
        dsm = fake()
        error = await dsm.fail(pull_image, repository, tag)
        assert error["param"] == param and dsm.seen == []

    async def test_delete(self) -> None:
        state = {"gone": False}

        def listing(_: dict[str, str]) -> dict[str, Any]:
            images = [
                i for i in IMAGES["images"] if not (state["gone"] and i["repository"] == "caddy")
            ]
            return ok({"images": images})

        def delete(q: dict[str, str]) -> dict[str, Any]:
            assert q["name"] == '"caddy"' and q["tag"] == '"alpine"'
            state["gone"] = True
            return ok()

        dsm = fake(**{f"{I}/list": listing, f"{I}/delete": delete})
        assert "Deleted the image caddy:alpine." in await dsm.run(delete_image, "caddy", "alpine")

    async def test_delete_still_listed(self) -> None:
        text = await fake(**{f"{I}/delete": ok()}).run(delete_image, "caddy:alpine")
        assert "still listed" in text

    async def test_delete_that_cannot_be_read_back(self) -> None:
        dsm = fake(**{
            f"{I}/delete": ok(),
            f"{I}/list": lambda _: err(117) if dsm.calls(I, "delete") else ok(IMAGES),
        })  # fmt: skip
        text = await dsm.run(delete_image, "caddy:alpine")
        assert "DSM accepted the delete of the image caddy:alpine" in text

    async def test_delete_in_use(self) -> None:
        error = await fake().fail(delete_image, "webimg")
        assert "used by web" in error["message"]

    async def test_delete_unknown(self) -> None:
        error = await fake().fail(delete_image, "nope")
        assert error["code"] == "not_found" and "caddy:alpine" in error["valid"]
