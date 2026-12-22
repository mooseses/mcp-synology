"""Finding the container this server runs in, from what Linux shows under /proc."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import respx

from mcp_synology.core import own_container
from mcp_synology.core.client import DsmClient
from mcp_synology.core.client.catalog import ApiCatalog
from mcp_synology.core.own_container import is_own, on_this_nas, own_container_ids
from tests.conftest import BASE_URL
from tests.modules.containermanager.dsm import FakeDsm, err, ok

if TYPE_CHECKING:
    from pathlib import Path

MINE, SIDECAR, OTHER = "a" * 64, "b" * 64, "c" * 64


def _proc(tmp_path: Path, cgroup: str = "0::/\n", mountinfo: str = "") -> Path:
    (tmp_path / "cgroup").write_text(cgroup)
    (tmp_path / "mountinfo").write_text(mountinfo)
    return tmp_path


def _mount(container: str, file: str, point: str) -> str:
    source = f"/@docker/containers/{container}/{file}"
    return f"900 800 9:1 {source} {point} rw,relatime - btrfs /dev/md2 rw"


def test_from_the_cgroup(tmp_path: Path) -> None:
    proc = _proc(tmp_path, f"4:memory:/docker/{MINE}\n2:cpu:/system.slice/docker-{MINE}.scope\n")
    assert own_container_ids(proc, "nas") == {MINE}


def test_from_the_files_docker_mounts(tmp_path: Path) -> None:
    """With `network_mode: service:tailscale` these are the sidecar's."""
    proc = _proc(tmp_path, mountinfo=_mount(SIDECAR, "resolv.conf", "/etc/resolv.conf"))
    assert own_container_ids(proc, "synology-mcp") == {SIDECAR}


def test_another_containers_mounts_on_the_host_are_not_ours(tmp_path: Path) -> None:
    mounts = _mount(OTHER, "mounts/shm", f"/var/lib/docker/containers/{OTHER}/mounts/shm")
    assert own_container_ids(_proc(tmp_path, mountinfo=mounts), "nas") == frozenset()


def test_dockers_default_hostname(tmp_path: Path) -> None:
    assert own_container_ids(_proc(tmp_path), "0123456789ab") == {"0123456789ab"}


def test_without_proc(tmp_path: Path) -> None:
    assert own_container_ids(tmp_path / "none", "nas") == frozenset()


def test_ids_match_by_prefix() -> None:
    assert is_own(MINE, {MINE[:12]}) and is_own(MINE[:12], {MINE})
    assert not is_own("", {MINE}) and not is_own("aaa", {MINE}) and not is_own(None, {MINE})


@pytest.mark.parametrize(
    ("ids", "reply", "expected"),
    [
        (frozenset(), None, False),
        ({MINE}, ok({"containers": [{"id": MINE}]}), True),
        ({MINE}, ok({"containers": [{"id": OTHER}]}), False),
        ({MINE}, err(105), None),
    ],
)
async def test_on_this_nas(
    monkeypatch: pytest.MonkeyPatch, ids: frozenset[str], reply: Any, expected: bool | None
) -> None:
    monkeypatch.setattr(own_container, "own_container_ids", lambda: ids)
    api = "SYNO.Docker.Container"
    dsm = FakeDsm([api], {(api, "list"): reply} if reply else {})
    with respx.mock:
        async with dsm.client() as client:
            assert await on_this_nas(client) is expected
    assert bool(dsm.seen) is bool(ids)


async def test_without_container_manager_it_cannot_be_on_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(own_container, "own_container_ids", lambda: {MINE})
    # No route: a request to DSM fails the test. (FakeDsm.client adds its route to the global
    # router, which outside its own context keeps it for every later test in the worker.)
    with respx.mock:
        client = DsmClient(base_url=BASE_URL)
        client.apis = ApiCatalog({})
        async with client:
            assert await on_this_nas(client) is False
