"""The compute notice on top of the dashboard (DESIGN.md, "Standalone from evalkit"): the gaming hold, when site.toml
names evalkit's queue, and the processes on the GPU, read through a fake: no test runs nvidia-smi."""
import json
import subprocess
import threading

import pytest

from gamekit import dashboard, paths, site_config, views

from test_dashboard import get
from test_gaming_hold import desk  # noqa: F401  (a fixture)

PROCS = (1234, [(10, "G", "Xorg", 300), (22, "C", "llama-server", 18000), (31, "C+G", "sunshine", 150)])


def drop_queue_from_site_toml(repo):
    site = repo / "site.toml"
    site.write_text("\n".join(x for x in site.read_text().splitlines() if not x.startswith("evalkit_run_queue =")))
    site_config._read.cache_clear()


def test_held_with_the_gpu_processes_largest_first(desk, repo):
    desk(True, True)
    notice = views.compute_notice(repo, lambda: PROCS)
    assert notice["hold"] == {"held": True, "why": None}
    assert notice["gpu"]["vram_used_mib"] == 1234
    assert [p["name"] for p in notice["gpu"]["processes"]] == ["llama-server", "Xorg", "sunshine"]
    assert notice["gpu"]["processes"][0] == {"pid": 22, "type": "C", "name": "llama-server", "mib": 18000}


def test_not_held_says_why(desk, repo):
    desk(True, True, [{"id": 7, "state": "running"}])
    hold = views.compute_notice(repo, lambda: (0, []))["hold"]
    assert hold["held"] is False and "7 are running" in hold["why"]


def test_without_evalkits_queue_in_site_toml_the_hold_is_left_out(desk, repo):
    drop_queue_from_site_toml(repo)
    notice = views.compute_notice(repo, lambda: (0, []))
    assert notice["hold"] is None and notice["gpu"] == {"vram_used_mib": 0, "processes": []}


@pytest.mark.parametrize("failure", [FileNotFoundError("nvidia-smi"), subprocess.TimeoutExpired("nvidia-smi", 5),
                                     ValueError("could not convert string to float: '[N/A]'")])
def test_a_gpu_that_cannot_be_read_is_said(desk, repo, failure):
    desk(True, True)
    def unreadable():
        raise failure
    notice = views.compute_notice(repo, unreadable)
    assert notice["hold"]["held"] and type(failure).__name__ in notice["gpu"]["error"]


def test_the_notice_only_reads(desk, repo):
    desk(True, True)
    before = {p: p.read_bytes() for p in (repo / "desk").rglob("*") if p.is_file()}
    views.compute_notice(repo, lambda: PROCS)
    assert {p: p.read_bytes() for p in (repo / "desk").rglob("*") if p.is_file()} == before


def test_tests_never_run_nvidia_smi():
    from conftest import RealDesktopInTest
    from hardware_readings import readings
    with pytest.raises(RealDesktopInTest):
        readings.gpu_processes()


@pytest.fixture
def server(repo, monkeypatch):
    """The dashboard with no database at all: the notice does not need one."""
    monkeypatch.setattr(dashboard, "read_gpu", lambda: PROCS)
    srv = dashboard.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_the_notice_is_served_without_a_database(server, desk, repo):
    desk(False, True)
    assert not paths.db_path().exists()
    status, headers, body = get(server, "/api/compute")
    assert status == 200 and headers["Content-Type"] == "application/json"
    notice = json.loads(body)
    assert notice["hold"]["held"] is False and "gaming mode is off" in notice["hold"]["why"]
    assert len(notice["gpu"]["processes"]) == 3
    assert get(server, "/api/compute", host="evil.example")[0] == 403
    assert not paths.db_path().exists()


def test_the_page_has_a_place_for_the_notice():
    assert 'id="compute"' in (dashboard.PAGE / "index.html").read_text()
    assert "loadCompute" in (dashboard.STATIC / "main.js").read_text()
