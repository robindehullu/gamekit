import json

import pytest

from gamekit import cli, gaming_hold, paths, runner, site_config, sync

from conftest import migrated, write_site
from test_sync import RUN


# A fake `evalkit` ([gaming_hold] evalkit): `queue list --json` prints queue.json beside it, the way evalkit's prints
# its database's queue; without queue.json it refuses as evalkit does on a database that is behind.
FAKE_EVALKIT = """#!/bin/sh
[ "$*" = "queue list --json" ] || { echo "fake evalkit: unexpected arguments: $*" >&2; exit 2; }
here=$(dirname "$0")
[ -f "$here/queue.json" ] || { echo "evalkit queue: the database is at schema 8; this code needs 9" >&2; exit 1; }
cat "$here/queue.json"
"""


@pytest.fixture
def desk(repo):
    """The temporary repo's desk state folder and a fake evalkit command showing its queue (see conftest: never this
    machine's)."""
    site_config._read.cache_clear()
    state = repo / "desk" / "desk_state_dir"
    state.mkdir(parents=True)
    evalkit = repo / "desk" / "evalkit"
    evalkit.write_text(FAKE_EVALKIT)
    evalkit.chmod(0o755)

    def set_state(on: bool, paused, items=(), gpu=None):
        (state / gaming_hold.ON).unlink(missing_ok=True)
        if on:
            (state / gaming_hold.ON).touch()
        (repo / "desk" / "queue.json").write_text(json.dumps(
            {"items": list(items), "next_id": 9, "paused": paused, "worker": {}, "gpu": gpu}))
    yield set_state
    site_config._read.cache_clear()


GPU_LEASE = {"resource": "gpu", "holder_pid": 4242, "purpose": "run", "queue_item_id": None, "run_id": 12,
             "explore_run_id": None, "acquired_at": 1.0, "renewed_at": 2.0, "expires_at": 62.0}


def test_held(desk):
    desk(True, True, [{"id": 1, "state": "done"}, {"id": 2, "state": "paused"}])
    gaming_hold.require()


@pytest.mark.parametrize("on, paused, items, says", [
    (False, True, [], "gaming mode is off"),
    (True, False, [], "evalkit's queue is not held"),
    (True, True, [{"id": 7, "state": "running"}], r"queue item\(s\) 7 are running"),
])
def test_refused(desk, on, paused, items, says):
    desk(on, paused, items)
    with pytest.raises(gaming_hold.GamingNotHeld, match=says):
        gaming_hold.require()


def test_an_evalkit_run_holding_the_gpu_outside_the_queue_is_refused(desk):
    desk(True, True, gpu=GPU_LEASE)
    with pytest.raises(gaming_hold.GamingNotHeld, match=r"an evalkit process holds the GPU \(run, pid 4242\)"):
        gaming_hold.require()


def test_the_queue_is_asked_with_evalkits_read_only_list_command(desk, repo):
    desk(True, True)
    assert gaming_hold.evalkit_queue()["paused"] is True       # the fake refuses any other arguments
    assert gaming_hold.EVALKIT_ARGS == ("queue", "list", "--json")


def test_evalkit_refusing_to_show_its_queue_is_refused_with_its_reason(desk, repo):
    desk(True, True)
    (repo / "desk" / "queue.json").unlink()
    with pytest.raises(gaming_hold.GamingNotHeld, match="can't read evalkit's queue.*failed \\(exit 1\\): evalkit "
                       "queue: the database is at schema 8"):
        gaming_hold.require()


def test_no_evalkit_where_site_toml_says_is_refused(desk, repo):
    desk(True, True)
    (repo / "desk" / "evalkit").unlink()
    with pytest.raises(gaming_hold.GamingNotHeld, match=r"no evalkit at .*check \[gaming_hold\] evalkit"):
        gaming_hold.require()


def test_evalkit_that_hangs_is_refused_after_the_timeout(desk, repo, monkeypatch):
    desk(True, True)
    (repo / "desk" / "evalkit").write_text("#!/bin/sh\nexec sleep 5\n")
    monkeypatch.setattr(gaming_hold, "EVALKIT_TIMEOUT_S", 0.2)
    with pytest.raises(gaming_hold.GamingNotHeld, match="gave no answer in 0.2 s"):
        gaming_hold.require()


def test_gaming_mode_off_does_not_ask_evalkit(desk, repo):
    desk(False, True)
    (repo / "desk" / "evalkit").unlink()
    with pytest.raises(gaming_hold.GamingNotHeld, match="gaming mode is off"):
        gaming_hold.require()


def test_require_only_reads(desk, repo):
    desk(True, True)
    before = {p: p.read_bytes() for p in (repo / "desk").rglob("*") if p.is_file()}
    gaming_hold.require()
    assert {p: p.read_bytes() for p in (repo / "desk").rglob("*") if p.is_file()} == before


def test_run_refuses_without_the_hold_and_goes_on_with_it(desk, repo, capsys, monkeypatch):
    played = []
    monkeypatch.setattr(runner, "run", lambda con, root, sp, suite, stream, passes, **kw: played.append(passes) or 7)
    con = migrated(paths.db_path())
    sync.run(con, repo, log=lambda *a: None)
    desk(False, False)
    assert cli.main(RUN) == 1
    assert "gaming mode is off" in capsys.readouterr().err
    assert cli.main(RUN + ["--dry-run"]) == 0
    assert "gaming hold: refuses: gaming mode is off" in capsys.readouterr().out
    desk(True, True)
    assert not played
    assert cli.main(RUN) == 0                                    # held: past the checks, to the runner
    assert len(played) == 1 and "run 7: done" in capsys.readouterr().out


def test_why_not_held_is_the_reason_require_gives(desk):
    desk(True, True)
    assert gaming_hold.why_not_held() is None
    desk(True, True, [{"id": 7, "state": "running"}])
    with pytest.raises(gaming_hold.GamingNotHeld) as refused:
        gaming_hold.require()
    assert gaming_hold.why_not_held() == str(refused.value)


def test_the_hold_is_configured_by_machine_hold_in_site_toml(desk, repo):
    assert gaming_hold.configured()
    desk(False, False)                                           # gaming mode off: a desktop refuses
    assert gaming_hold.why_not_held() is not None
    write_site(repo, "laptop")                                   # hold = "none": nothing shares the GPU
    assert not gaming_hold.configured()
    assert gaming_hold.why_not_held() is None
    gaming_hold.require()


def test_a_desktop_whose_gaming_hold_section_goes_missing_is_an_error_not_a_laptop(repo):
    site = repo / "site.toml"
    text = site.read_text()
    site.write_text(text[:text.index("[gaming_hold]")] + text[text.index("[stream_host]"):])
    site_config._read.cache_clear()
    with pytest.raises(site_config.SiteConfigError, match='hold = "desk" needs a \\[gaming_hold\\] section'):
        gaming_hold.require()
