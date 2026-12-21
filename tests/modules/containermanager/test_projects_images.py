"""Container Manager's project and image tools."""

from __future__ import annotations

import copy
from typing import Any

import pytest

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
    IMAGES,
    PROJECT,
    PROJECTS,
)
from tests.virtual_clock import VirtualClock

P = "SYNO.Docker.Project"
I = "SYNO.Docker.Image"  # noqa: E741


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
        assert "image: nginx" in text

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

    async def test_delete_still_listed(self) -> None:
        text = await fake(**{f"{P}/delete": ok()}).run(delete_project, "Media")
        assert "still listed" in text


class TestImages:
    async def test_list(self) -> None:
        text = await fake().run(list_images)
        assert "Images (2)" in text
        row = next(line for line in text.splitlines() if "webimg" in line)
        assert row.split()[-2:] == ["yes", "yes"]

    async def test_pull_finishes(self) -> None:
        dsm = fake(**{f"{I}/pull_start": ok({"task_id": "T1"}),
                      f"{I}/pull_status": ok({"finished": True})})  # fmt: skip
        text = await dsm.run(pull_image, "linuxserver/plex:1.4")
        sent = dsm.calls(I, "pull_start")[0]
        assert sent["repository"] == '"linuxserver/plex"' and sent["tag"] == '"1.4"'
        assert dsm.calls(I, "pull_status")[0]["task_id"] == '"T1"'
        assert "Pulled linuxserver/plex:1.4." in text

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

    async def test_delete_in_use(self) -> None:
        error = await fake().fail(delete_image, "webimg")
        assert "used by web" in error["message"]

    async def test_delete_unknown(self) -> None:
        error = await fake().fail(delete_image, "nope")
        assert error["code"] == "not_found" and "caddy:alpine" in error["valid"]
