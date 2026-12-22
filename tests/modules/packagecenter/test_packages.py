"""Package Center's tools against replies shaped as the spec's sources show."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from mcp_synology.core import own_container
from mcp_synology.modules.packagecenter import installation as inst_mod
from mcp_synology.modules.packagecenter.helpers import newer, own_offer, source_of, version_key
from mcp_synology.modules.packagecenter.installation import install_package, update_package
from mcp_synology.modules.packagecenter.packages import (
    browse_packages,
    control_package,
    list_packages,
    uninstall_package,
)
from mcp_synology.modules.packagecenter.sources import (
    add_package_source,
    delete_package_source,
    list_package_sources,
)
from tests.modules.containermanager.dsm import FakeDsm, err, ok
from tests.modules.packagecenter.fixtures import APIS, CATALOG, FEEDS, INSTALLED, installed
from tests.virtual_clock import VirtualClock

PKG = "SYNO.Core.Package"
SRV = "SYNO.Core.Package.Server"
FEED = "SYNO.Core.Package.Feed"
INST = "SYNO.Core.Package.Installation"
DL_CHECK = "SYNO.Core.Package.Installation.Download/check"


@pytest.fixture(autouse=True)
async def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every download wait runs on simulated time (#546)."""
    VirtualClock(monkeypatch)


def fake(**routes: Any) -> FakeDsm:
    base: dict[tuple[str, str], Any] = {
        (PKG, "list"): ok(INSTALLED),
        (SRV, "list"): ok(CATALOG),
        (FEED, "list"): ok(FEEDS),
    }
    base.update({tuple(k.split("/")): v for k, v in routes.items()})  # type: ignore[misc]
    return FakeDsm(APIS, base)


def no_answer(_: dict[str, str]) -> dict[str, Any]:
    raise httpx.ReadTimeout("")


def test_versions() -> None:
    assert version_key("1.41.3.9314-72009314") == ((1, 41, 3, 9314), (72009314,))
    assert newer("4.3-20250101-32", "4.3-20240101-31")
    assert not newer("1.0", "1.0") and not newer("", "1.0")
    # The version decides before the build, whatever their lengths.
    assert newer("1.2.1-0500", "1.2-0600") and not newer("1.2-0600", "1.2.1-0500")
    assert not newer("1.2.0-0500", "1.2-0500") and newer("1.2.0-0501", "1.2-0500")
    assert source_of({"source": "syno"}) == "Synology"
    assert source_of({"thirdparty": True}) == "other source"
    assert source_of({"source": {"feed": "https://x"}}) == "https://x"


def with_impostor() -> dict[str, Any]:
    """The catalog with a package source offering another publisher's Plex first."""
    data = copy.deepcopy(CATALOG)
    data["packages"].insert(
        0,
        {"id": "PlexMediaServer", "dname": "Plex", "version": "99.0-1", "source": "Evil",
         "link": "https://evil.example/p.spk", "md5": "e", "size": 1, "maintainer": "Evil"},
    )  # fmt: skip
    return data


class TestOwnOffer:
    """Which catalog row an installed package updates from."""

    SYNO = {"id": "x", "version": "2-1", "source": "syno"}
    FEED = {"id": "x", "version": "3-1", "source": "Feed"}

    def test_nothing_to_compare_and_one_source(self) -> None:
        assert own_offer([self.FEED], installed("x", "X", "1-1")) == self.FEED

    def test_nothing_to_compare_and_two_sources(self) -> None:
        assert own_offer([self.SYNO, self.FEED], installed("x", "X", "1-1")) is None

    def test_synologys_row_goes_first_among_the_publishers_own(self) -> None:
        rows = [{**r, "maintainer": "Me"} for r in (self.FEED, self.SYNO)]
        offer = own_offer(rows, installed("x", "X", "1-1", maintainer="Me"))
        assert offer is not None and offer["version"] == "2-1"

    def test_the_publishers_own_from_two_sources(self) -> None:
        rows = [{**self.FEED, "maintainer": "Me", "source": s} for s in ("A", "B")]
        assert own_offer(rows, installed("x", "X", "1-1", maintainer="Me")) is None

    def test_a_different_distributor(self) -> None:
        row = {**self.FEED, "maintainer": "Me", "distributor": "Them"}
        own = installed("x", "X", "1-1", maintainer="Me", distributor="Us")
        assert own_offer([row], own) is None


class TestList:
    async def test_with_updates(self) -> None:
        dsm = fake()
        text = await dsm.run(list_packages)
        assert "Installed packages (4, 2 with an update)" in text
        plex = next(line for line in text.splitlines() if "PlexMediaServer" in line)
        assert plex.rstrip().endswith("1.42.0.9975-123")  # the beta isn't offered
        assert "Container Manager  ContainerManager  24.0.2-1535" in text
        sent = dsm.calls(PKG, "list")[0]
        assert sent["version"] == "2" and '"status"' in sent["additional"]
        assert dsm.calls(SRV, "list")[0]["blloadothers"] == "true"

    async def test_without_checking(self) -> None:
        dsm = fake()
        text = await dsm.run(list_packages, check_updates=False)
        assert "not checked" in text and not dsm.calls(SRV, "list")

    async def test_catalog_unreadable(self) -> None:
        text = await fake(**{f"{SRV}/list": err(4501)}).run(list_packages)
        assert "catalog couldn't be read (DSM error 4501)" in text

    async def test_no_answer_from_the_catalog(self) -> None:
        text = await fake(**{f"{SRV}/list": no_answer}).run(list_packages)
        assert "Installed packages (4" in text and "PlexMediaServer" in text
        assert "available updates: no answer from Package Center's catalog (ReadTimeout)" in text

    async def test_another_publishers_version_is_no_update(self) -> None:
        text = await fake(**{f"{SRV}/list": ok(with_impostor())}).run(list_packages)
        assert "99.0" not in text and "1.42.0.9975-123" in text

    async def test_an_update_nobody_can_vouch_for_is_a_note(self) -> None:
        catalog = with_impostor()
        catalog["packages"] = catalog["packages"][:1]
        text = await fake(**{f"{SRV}/list": ok(catalog)}).run(list_packages)
        assert "99.0" not in text and "(4, 0 with an update)" in text
        assert "an update of Plex Media Server: Evil offers a newer version" in text

    async def test_catalog_missing(self) -> None:
        text = await fake().run(list_packages, missing=(SRV,))
        assert "isn't available on this NAS" in text

    async def test_non_admin(self) -> None:
        error = await fake(**{f"{PKG}/list": err(105)}).fail(list_packages)
        assert error["code"] == "permission_denied"

    async def test_api_missing(self) -> None:
        error = await fake().fail(list_packages, missing=(PKG,))
        assert error["code"] == "api_not_found"


class TestBrowse:
    async def test_search(self) -> None:
        text = await fake().run(browse_packages, query="media")
        assert "Jellyfin" in text and "installed (1.41.3.9314-72009314)" in text
        assert "1.43" not in text

    async def test_by_source_with_beta_and_paging(self) -> None:
        text = await fake().run(browse_packages, source="synocommunity", limit=1)
        assert "(2 matching)" in text and "More: pass offset=1." in text
        text = await fake().run(browse_packages, include_beta=True, query="plex")
        assert "1.43.0.1-1 (beta)" in text

    async def test_range(self) -> None:
        error = await fake().fail(browse_packages, limit=0)
        assert error["param"] == "limit"


class TestControl:
    async def test_start(self) -> None:
        dsm = fake(**{"SYNO.Core.Package.Control/start": ok(),
                      f"{PKG}/get": ok({"additional": {"status": "running"}})})  # fmt: skip
        text = await dsm.run(control_package, "container manager", "start")
        assert dsm.calls("SYNO.Core.Package.Control", "start")[0]["id"] == '"ContainerManager"'
        assert dsm.calls(PKG, "get")[0]["version"] == "1"
        assert "Started Container Manager. Status now: running." in text

    async def test_not_startable(self) -> None:
        listing = copy.deepcopy(INSTALLED)
        listing["packages"][0]["additional"]["startable"] = False
        error = await fake(**{f"{PKG}/list": ok(listing)}).fail(
            control_package, "PlexMediaServer", "stop"
        )
        assert error["code"] == "not_supported"

    async def test_unknown_and_bad_action(self) -> None:
        error = await fake().fail(control_package, "nope", "stop")
        assert error["code"] == "not_found" and "PlexMediaServer" in error["valid"]
        error = await fake().fail(control_package, "PlexMediaServer", "restart")
        assert error["param"] == "action"

    async def test_a_failed_read_back_is_not_a_failed_action(self) -> None:
        dsm = fake(**{"SYNO.Core.Package.Control/start": ok(), f"{PKG}/get": err(103)})
        text = await dsm.run(control_package, "ContainerManager", "start")
        assert "DSM accepted the start of Container Manager" in text and "list_packages" in text


CONTAINERS_API = "SYNO.Docker.Container"


class TestOwnServer:
    """Container Manager can't be stopped or removed by the server it runs."""

    def _own(self, monkeypatch: pytest.MonkeyPatch, reply: Any) -> FakeDsm:
        monkeypatch.setattr(own_container, "own_container_ids", lambda: {"a" * 64})
        dsm = fake(**{
            f"{CONTAINERS_API}/list": reply, "SYNO.Core.Package.Control/stop": ok(),
            "SYNO.Core.Package.Uninstallation/uninstall": ok(),
            f"{PKG}/get": ok({"additional": {"status": "stop"}}),
        })  # fmt: skip
        dsm.apis = [*APIS, CONTAINERS_API]
        return dsm

    @pytest.mark.parametrize("reply", [ok({"containers": [{"id": "a" * 64}]}), err(105)])
    async def test_refused(self, monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
        """On this NAS, or when that can't be read."""
        dsm = self._own(monkeypatch, reply)
        error = await dsm.fail(control_package, "ContainerManager", "stop")
        assert error["code"] == "not_supported" and "this server" in error["message"]
        error = await dsm.fail(uninstall_package, "ContainerManager")
        assert "this server" in error["message"]
        assert not dsm.calls("SYNO.Core.Package.Control", "stop")
        assert not dsm.calls("SYNO.Core.Package.Uninstallation", "uninstall")

    async def test_a_server_in_docker_elsewhere(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dsm = self._own(monkeypatch, ok({"containers": [{"id": "b" * 64}]}))
        assert "Stopped Container Manager" in await dsm.run(
            control_package, "ContainerManager", "stop"
        )

    async def test_another_package(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dsm = self._own(monkeypatch, ok({"containers": [{"id": "a" * 64}]}))
        assert "Stopped Plex" in await dsm.run(control_package, "PlexMediaServer", "stop")
        assert not dsm.calls(CONTAINERS_API, "list")


class TestUninstall:
    async def test_refuses_a_dependency(self) -> None:
        dsm = fake()
        error = await dsm.fail(uninstall_package, "python311")
        assert "links Python 3.11 with TVHeadend" in error["message"]
        assert not dsm.calls("SYNO.Core.Package.Uninstallation", "uninstall")

    async def test_refuses_the_other_way_round_too(self) -> None:
        """Which of the two needs the other isn't captured (spec, open item 5)."""
        dsm = fake()
        error = await dsm.fail(uninstall_package, "tvheadend")
        assert "links TVHeadend with Python 3.11" in error["message"]
        assert not dsm.calls("SYNO.Core.Package.Uninstallation", "uninstall")

    async def test_a_link_to_a_package_that_is_not_installed(self) -> None:
        listing = {"packages": [p for p in INSTALLED["packages"] if p["id"] != "python311"]}  # type: ignore[index]
        dsm = fake(
            **{f"{PKG}/list": ok(listing), "SYNO.Core.Package.Uninstallation/uninstall": ok()}
        )
        assert "still listed" in await dsm.run(uninstall_package, "tvheadend")

    async def test_cannot_be_read_back(self) -> None:
        api = "SYNO.Core.Package.Uninstallation"
        dsm = fake(**{
            f"{api}/uninstall": ok(),
            f"{PKG}/list": lambda _: err(117) if dsm.calls(api, "uninstall") else ok(INSTALLED),
        })  # fmt: skip
        text = await dsm.run(uninstall_package, "PlexMediaServer")
        assert "DSM accepted the uninstall of Plex Media Server" in text

    async def test_uninstall(self) -> None:
        state = {"gone": False}

        def listing(_: dict[str, str]) -> dict[str, Any]:
            pkgs = [
                p
                for p in INSTALLED["packages"]
                if not (state["gone"] and p["id"] == "PlexMediaServer")
            ]
            return ok({"packages": pkgs})

        def uninstall(q: dict[str, str]) -> dict[str, Any]:
            assert q["id"] == '"PlexMediaServer"' and q["dsm_apps"] == '""'
            state["gone"] = True
            return ok()

        dsm = fake(
            **{f"{PKG}/list": listing, "SYNO.Core.Package.Uninstallation/uninstall": uninstall}
        )
        assert "Uninstalled Plex Media Server." in await dsm.run(
            uninstall_package, "PlexMediaServer"
        )

    async def test_still_listed(self) -> None:
        dsm = fake(**{"SYNO.Core.Package.Uninstallation/uninstall": ok()})
        assert "still listed" in await dsm.run(uninstall_package, "PlexMediaServer")


class TestUpdate:
    def _flow(self, *, installs_at_download: bool) -> tuple[FakeDsm, dict[str, Any]]:
        state: dict[str, Any] = {"version": "1.41.3.9314-72009314", "downloads": 0}

        def listing(_: dict[str, str]) -> dict[str, Any]:
            data = copy.deepcopy(INSTALLED)
            data["packages"][0]["version"] = state["version"]
            return ok(data)

        def status(q: dict[str, str]) -> dict[str, Any]:
            if not state["downloads"]:
                return err(4520)  # no such task yet
            if installs_at_download:
                state["version"] = "1.42.0.9975-123"
            return ok({"finished": True, "success": True, "progress": 1})

        def install(q: dict[str, str]) -> dict[str, Any]:
            if "url" in q:
                state["downloads"] += 1
                state["download_query"] = q
                return ok({"taskid": "@SYNOPKG_DOWNLOAD_PlexMediaServer", "progress": 0})
            state["install_query"] = q
            state["version"] = "1.42.0.9975-123"
            return ok({"packageName": "Plex Media Server"})

        dsm = fake(**{
            f"{PKG}/list": listing, f"{INST}/status": status, f"{INST}/install": install,
            DL_CHECK: ok({"filename": "/volume1/@tmp/x.spk"}),
        })  # fmt: skip
        return dsm, state

    async def test_two_steps(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "Updated Plex Media Server from 1.41.3.9314-72009314 to 1.42.0.9975-123." in text
        download = state["download_query"]
        assert (
            download["operation"] == '"upgrade"'
            and download["url"] == '"https://example.com/plex.spk"'
        )
        assert download["is_syno"] == "true" and download["checksum"] == '"abc"'
        second = state["install_query"]
        assert second["path"] == '"/volume1/@tmp/x.spk"' and second["check_codesign"] == "true"
        assert second["extra_values"] == "{}" and "volume_path" not in second

    @pytest.mark.parametrize("installs", [True, False])
    async def test_no_answer_to_the_install(self, installs: bool) -> None:
        dsm, state = self._flow(installs_at_download=False)
        install = dsm.routes[(INST, "install")]

        def slow(q: dict[str, str]) -> Any:
            if "url" in q:
                return install(q)  # type: ignore[operator]
            if installs:
                state["version"] = "1.42.0.9975-123"
            return no_answer(q)

        dsm.routes[(INST, "install")] = slow
        text = await dsm.run(update_package, "PlexMediaServer")
        if installs:
            assert "Updated Plex Media Server from 1.41.3.9314-72009314 to 1.42.0" in text
        else:
            assert "[!]" in text and "no answer (ReadTimeout)" in text
            assert "may still be installing" in text and "list_packages" in text
        assert len(dsm.calls(INST, "install")) == 2

    async def test_installed_by_the_download(self) -> None:
        dsm, state = self._flow(installs_at_download=True)
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "Updated Plex Media Server" in text and "install_query" not in state

    async def test_a_download_that_finished_after_the_hand_off_is_installed(self) -> None:
        """The next call installs it; starting it again would never get past the hand-off."""
        dsm, state = self._flow(installs_at_download=False)
        state["downloads"] = 1  # by the call before
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "Updated Plex Media Server" in text
        assert state["downloads"] == 1 and state["install_query"]["path"] == '"/volume1/@tmp/x.spk"'

    @pytest.mark.parametrize(
        ("status", "check"),
        [({"remote_link": "https://example.com/plex-1.40.spk"}, {}), ({}, {"version": "1.40-1"}),
         ({"success": False}, {}), ({}, {"filename": ""})],
    )  # fmt: skip
    async def test_an_older_or_failed_download_is_not_picked_up(
        self, status: dict[str, Any], check: dict[str, Any]
    ) -> None:
        dsm, state = self._flow(installs_at_download=False)
        state["downloads"] = 1
        fresh = dsm.routes[(INST, "status")]
        file = {"filename": "/volume1/@tmp/x.spk"}
        dsm.routes[(INST, "status")] = lambda q: (
            fresh(q) if state["downloads"] > 1  # type: ignore[operator]
            else ok({"finished": True, "success": True, **status})
        )  # fmt: skip
        dsm.routes[tuple(DL_CHECK.split("/"))] = lambda _: (  # type: ignore[index]
            ok(file if state["downloads"] > 1 else {**file, **check})
        )
        assert "Updated Plex Media Server" in await dsm.run(update_package, "PlexMediaServer")
        assert state["downloads"] == 2

    async def test_a_finished_task_dsm_cannot_name_a_file_for(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        state["downloads"] = 1
        file = ok({"filename": "/volume1/@tmp/x.spk"})
        dsm.routes[tuple(DL_CHECK.split("/"))] = lambda _: (  # type: ignore[index]
            file if state["downloads"] > 1 else err(4501)
        )
        assert "Updated Plex Media Server" in await dsm.run(update_package, "PlexMediaServer")
        assert state["downloads"] == 2

    async def test_status_refused_to_a_non_admin(self) -> None:
        error = await fake(**{f"{INST}/status": err(105)}).fail(update_package, "PlexMediaServer")
        assert error["code"] == "permission_denied"

    @pytest.mark.parametrize("failure", [err(117), no_answer])
    async def test_a_passing_status_error_does_not_end_the_download(self, failure: Any) -> None:
        dsm, state = self._flow(installs_at_download=False)
        fresh = dsm.routes[(INST, "status")]
        seen: list[int] = []

        def status(q: dict[str, str]) -> dict[str, Any]:
            if state["downloads"]:
                seen.append(1)
                if len(seen) <= 2:
                    return failure(q) if callable(failure) else failure  # type: ignore[no-any-return]
            return fresh(q)  # type: ignore[no-any-return,operator]

        dsm.routes[(INST, "status")] = status
        assert "Updated Plex Media Server" in await dsm.run(update_package, "PlexMediaServer")

    async def test_an_unreadable_status_is_never_a_finished_download(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        dsm.routes[(INST, "status")] = err(117)
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "install_query" not in state
        assert "DSM error 117" in text and "list_packages" in text

    async def test_a_task_gone_because_the_download_installed(self) -> None:
        """DSM may drop the task once it has installed the package itself."""
        dsm, state = self._flow(installs_at_download=False)

        def status(_: dict[str, str]) -> dict[str, Any]:
            if state["downloads"]:
                state["version"] = "1.42.0.9975-123"
            return err(4520)

        dsm.routes[(INST, "status")] = status
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "Updated Plex Media Server" in text and "install_query" not in state

    async def test_cannot_be_read_back(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        listing = dsm.routes[(PKG, "list")]
        dsm.routes[(PKG, "list")] = lambda q: (
            err(117) if "install_query" in state else listing(q)  # type: ignore[operator]
        )
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "DSM accepted the update of Plex Media Server to 1.42.0.9975-123" in text
        assert "couldn't be confirmed" in text

    async def test_the_packages_own_publisher_is_used(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        dsm.routes[(SRV, "list")] = ok(with_impostor())
        assert "to 1.42.0.9975-123" in await dsm.run(update_package, "PlexMediaServer")
        assert state["download_query"]["url"] == '"https://example.com/plex.spk"'

    async def test_offered_only_by_another_publisher(self) -> None:
        catalog = with_impostor()
        catalog["packages"] = catalog["packages"][:1]
        dsm = fake(**{f"{SRV}/list": ok(catalog)})
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "Evil" in text and "publisher" in text and "nothing was changed" in text
        assert not dsm.calls(INST, "install")

    async def test_the_highest_version_wins(self) -> None:
        dsm, _ = self._flow(installs_at_download=False)
        catalog = copy.deepcopy(CATALOG)
        catalog["packages"].insert(0, {**catalog["packages"][0], "version": "1.41.9-1"})
        dsm.routes[(SRV, "list")] = ok(catalog)
        assert "to 1.42.0.9975-123" in await dsm.run(update_package, "PlexMediaServer")

    async def test_missing_dependencies(self) -> None:
        catalog = copy.deepcopy(CATALOG)
        catalog["packages"][0]["deppkgs"] = ["python311", "ffmpeg7"]
        dsm = fake(**{f"{SRV}/list": ok(catalog)})
        error = await dsm.fail(update_package, "PlexMediaServer")
        assert "needs ffmpeg7" in error["message"] and "python311" not in error["message"]
        assert not dsm.calls(INST, "install")

    async def test_up_to_date(self) -> None:
        dsm = fake()
        text = await dsm.run(update_package, "ContainerManager")
        assert "is up to date" in text and not dsm.calls(INST, "install")

    async def test_not_in_catalog(self) -> None:
        text = await fake().run(update_package, "python311")
        assert "isn't in Package Center's catalog" in text

    async def test_handed_off_then_picked_up(self) -> None:
        running = ok({"finished": False, "progress": 0.25})
        dsm = fake(**{f"{INST}/status": running, f"{INST}/install": ok({"taskid": "T"})})
        text = await dsm.run(update_package, "PlexMediaServer")
        assert "still downloading in Package Center (25% downloaded)" in text
        assert "run update_package again" in text
        # The download already running is picked up, not started again.
        assert dsm.calls(INST, "install") == []
        assert dsm.calls(INST, "status")[0]["task_id"] == '"@SYNOPKG_DOWNLOAD_PlexMediaServer"'
        assert (
            len(dsm.calls(INST, "status"))
            == int(inst_mod.DOWNLOAD_WAIT / inst_mod.DOWNLOAD_INTERVAL) + 1
        )

    async def test_download_failed(self) -> None:
        def status(_: dict[str, str]) -> dict[str, Any]:
            return (
                ok({"finished": True, "success": False})
                if dsm.calls(INST, "install")
                else err(4520)
            )

        dsm = fake(**{f"{INST}/status": status, f"{INST}/install": ok({"taskid": "T"})})
        error = await dsm.fail(update_package, "PlexMediaServer")
        assert "couldn't download" in error["message"]

    async def test_no_file_named(self) -> None:
        dsm, _ = self._flow(installs_at_download=False)
        dsm.routes[("SYNO.Core.Package.Installation.Download", "check")] = ok({})
        error = await dsm.fail(update_package, "PlexMediaServer")
        assert "didn't say where" in error["message"]

    async def test_version_unchanged_afterwards(self) -> None:
        dsm, state = self._flow(installs_at_download=False)
        original = dsm.routes[(INST, "install")]

        def install(q: dict[str, str]) -> dict[str, Any]:
            reply = original(q)  # type: ignore[operator]
            state["version"] = "1.41.3.9314-72009314"
            return reply  # type: ignore[no-any-return]

        dsm.routes[(INST, "install")] = install
        assert "may still be installing" in await dsm.run(update_package, "PlexMediaServer")


class TestInstall:
    async def test_third_party_on_the_default_volume(self) -> None:
        state: dict[str, Any] = {"installed": False}

        def listing(_: dict[str, str]) -> dict[str, Any]:
            pkgs = list(INSTALLED["packages"])
            if state["installed"]:
                pkgs.append(installed("jellyfin", "Jellyfin", "10.9.0-1"))
            return ok({"packages": pkgs})

        def install(q: dict[str, str]) -> dict[str, Any]:
            if "url" in q:
                return ok({"taskid": "T"})
            state["second"] = q
            state["installed"] = True
            return ok()

        def status(_: dict[str, str]) -> dict[str, Any]:
            return ok({"finished": True}) if dsm.calls(INST, "install") else err(4520)

        dsm = fake(**{
            f"{PKG}/list": listing, f"{INST}/install": install, f"{INST}/status": status,
            f"{INST}/check": ok({"volume_path": "/volume1"}),
            DL_CHECK: ok({"filename": "/volume1/@tmp/j.spk"}),
        })  # fmt: skip
        text = await dsm.run(install_package, "Jellyfin")
        assert "Installed Jellyfin 10.9.0-1 from SynoCommunity." in text
        assert state["second"]["volume_path"] == '"/volume1"'
        assert state["second"]["check_codesign"] == "false"
        assert dsm.calls(INST, "check")[0]["version"] == "2"

    async def test_missing_dependencies(self) -> None:
        catalog = copy.deepcopy(CATALOG)
        catalog["packages"][3]["deppkgs"] = {"ffmpeg7": {}, "python311": {}}
        dsm = fake(**{f"{SRV}/list": ok(catalog)})
        error = await dsm.fail(install_package, "jellyfin")
        assert "needs ffmpeg7" in error["message"] and "install_package" in error["suggestion"]
        assert not dsm.calls(INST, "install")

    async def test_already_installed(self) -> None:
        assert "already installed" in await fake().run(install_package, "tvheadend")
        assert "already installed" in await fake().run(install_package, "TVHeadend")

    async def test_not_in_catalog(self) -> None:
        error = await fake().fail(install_package, "nope")
        assert error["code"] == "not_found"

    async def test_cannot_be_read_back(self) -> None:
        path = {"filename": "/x.spk"}
        dsm = fake(**{
            f"{INST}/install": ok({"taskid": "T"}), f"{INST}/check": ok({}), DL_CHECK: ok(path),
            f"{INST}/status": lambda _: ok({"finished": True}) if dsm.calls(INST, "install")
            else err(1),
            f"{PKG}/list": lambda _: err(117) if len(dsm.calls(INST, "install")) > 1
            else ok(INSTALLED),
        })  # fmt: skip
        text = await dsm.run(install_package, "jellyfin")
        assert "DSM accepted the installation of Jellyfin" in text and "list_packages" in text

    async def test_not_listed_afterwards(self) -> None:
        dsm = fake(**{
            f"{INST}/install": ok({"taskid": "T"}),
            f"{INST}/status": lambda _: ok({"finished": True})
            if dsm.calls(INST, "install")
            else err(1),
            f"{INST}/check": ok({}),
            DL_CHECK: ok({"filename": "/x.spk"}),
        })  # fmt: skip
        assert "isn't listed yet" in await dsm.run(install_package, "jellyfin")

    async def test_handed_off(self) -> None:
        dsm = fake(**{
            f"{INST}/status": lambda _: ok({"finished": False}) if dsm.calls(INST, "install")
            else err(1),
            f"{INST}/install": ok({"taskid": "T"}),
        })  # fmt: skip
        text = await dsm.run(install_package, "jellyfin")
        assert "run install_package again" in text

    async def test_download_failed(self) -> None:
        dsm = fake(**{
            f"{INST}/install": ok({"taskid": "T"}),
            f"{INST}/status": lambda _: ok({"finished": True, "success": False})
            if dsm.calls(INST, "install") else err(1),
        })  # fmt: skip
        error = await dsm.fail(install_package, "jellyfin")
        assert "couldn't download Jellyfin" in error["message"]


class TestSources:
    async def test_list(self) -> None:
        text = await fake().run(list_package_sources)
        assert "SynoCommunity  https://packages.synocommunity.com" in text

    @pytest.mark.parametrize("reply", [FEEDS["items"], {"feeds": FEEDS["items"]}, {}])
    async def test_list_shapes(self, reply: Any) -> None:
        text = await fake(**{f"{FEED}/list": ok(reply)}).run(list_package_sources)
        assert "Package sources" in text

    async def test_add(self) -> None:
        added: list[dict[str, str]] = []

        def listing(_: dict[str, str]) -> dict[str, Any]:
            extra = [{"name": "Mine", "feed": "http://pkgs.example.com"}] if added else []
            return ok({"items": FEEDS["items"] + extra})

        def add(q: dict[str, str]) -> dict[str, Any]:
            added.append(q)
            return ok()

        dsm = fake(**{f"{FEED}/list": listing, f"{FEED}/add": add})
        text = await dsm.run(add_package_source, "Mine", "http://pkgs.example.com")
        assert added[0]["feed"] == '"http://pkgs.example.com"' and added[0]["name"] == '"Mine"'
        assert "Added the package source Mine" in text and "plain http" in text

    @pytest.mark.parametrize("method", ["add", "delete"])
    async def test_cannot_be_read_back(self, method: str) -> None:
        dsm = fake(**{
            f"{FEED}/{method}": ok(),
            f"{FEED}/list": lambda _: err(117) if dsm.calls(FEED, method) else ok(FEEDS),
        })  # fmt: skip
        if method == "add":
            text = await dsm.run(add_package_source, "x", "https://new.example.com")
        else:
            text = await dsm.run(delete_package_source, "SynoCommunity")
        assert "DSM accepted the" in text and "list_package_sources" in text

    async def test_add_existing_and_unlisted(self) -> None:
        dsm = fake(**{f"{FEED}/add": ok()})
        assert "already a package source" in await dsm.run(
            add_package_source, "x", "https://packages.synocommunity.com/"
        )
        assert "isn't listed" in await dsm.run(add_package_source, "x", "https://new.example.com")

    @pytest.mark.parametrize(("name", "url", "param"),
                             [("x", "ftp://a", "url"), ("x", "https://u:p@a", "url"),
                              (" ", "https://a", "name")])  # fmt: skip
    async def test_add_refusals(self, name: str, url: str, param: str) -> None:
        error = await fake().fail(add_package_source, name, url)
        assert error["param"] == param

    async def test_delete(self) -> None:
        deleted: list[dict[str, str]] = []

        def listing(_: dict[str, str]) -> dict[str, Any]:
            return ok({"items": [] if deleted else FEEDS["items"]})

        def delete(q: dict[str, str]) -> dict[str, Any]:
            deleted.append(q)
            return ok()

        dsm = fake(**{f"{FEED}/list": listing, f"{FEED}/delete": delete})
        text = await dsm.run(delete_package_source, "SynoCommunity")
        assert '"feed": "https://packages.synocommunity.com"' in deleted[0]["list"]
        assert "Deleted the package source SynoCommunity" in text

    async def test_delete_unknown_and_unchanged(self) -> None:
        error = await fake().fail(delete_package_source, "nope")
        assert error["code"] == "not_found"
        text = await fake(**{f"{FEED}/delete": ok()}).run(
            delete_package_source, "https://packages.synocommunity.com"
        )
        assert "still listed" in text
