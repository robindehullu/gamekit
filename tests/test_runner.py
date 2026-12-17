"""`run` (gamekit/runner.py) and `recompute` against a fake desktop and a fake driver: no game, no GPU."""
import json

import pytest

from gamekit import cli, drivers, frames, gaming_hold, metrics, paths, recompute, runner, specs, steam, sync

from conftest import migrated

SUITE, STREAM = "stream-check", "no-stream"
CONFIGS = ["horizon-zero-dawn-dlaa-cap60", "cyberpunk-2077-rt-ultra-dlss-auto-cap60"]


class FakeSampler:
    def __init__(self, machine):
        self.machine, self.rows, self.started, self.stopped = machine, [], False, False

    def start(self):
        self.started = True
        self.rows = [{"t": t, "cpu_pct": 10.0} for t in range(1000, 1100)]

    def stop(self):
        self.stopped = True
        if self.machine.sampler_error:
            raise self.machine.sampler_error

    def summary(self, t0, t1):
        from hardware_readings.sampler import NoSamples
        r = [x for x in self.rows if t0 <= x["t"] <= t1]
        if not r:
            raise NoSamples("none")
        return {"samples": len(r), "gpu_util": 97.0}


class FakeMachine:
    def __init__(self, temps=(55.0,)):
        self.temps, self.slept, self.now = list(temps), 0.0, 0.0
        self.held, self.holds_checked = True, 0
        self.sampler_error = None
        self.samplers = []

    def require_hold(self):
        self.holds_checked += 1
        if not self.held:
            raise gaming_hold.GamingNotHeld("gaming mode is off")

    def environment(self, games):
        return {"games": sorted(games), "gpu": "fake"}

    def sampler(self):
        s = FakeSampler(self)
        self.samplers.append(s)
        return s

    def gpu_temp_c(self):
        return self.temps.pop(0) if len(self.temps) > 1 else self.temps[0]

    def gpu_processes(self):
        return {"vram_used_mib": 800, "processes": [{"pid": 1, "type": "G", "name": "Xorg", "mib": 300}]}

    def sleep(self, s):
        self.slept += s
        self.now += s

    def clock(self):
        return self.now


class FakeDriver:
    """Plays a pass by writing a proof file; `fail_at` makes the pass with that index fail."""

    def __init__(self, fail_at=None, frames_ms=None, notes=None, on_play=None):
        self.calls, self.fail_at, self.frames_ms, self.notes, self.on_play = [], fail_at, frames_ms, notes, on_play

    def __call__(self, scenario, game, config, run_dir, rep):
        self.calls.append((scenario["id"], rep, run_dir))
        if self.on_play:
            self.on_play(len(self.calls))
        if self.fail_at == len(self.calls):
            raise drivers.PassFailed("screen 'main' not seen within 900 s")
        proof = run_dir / f"proof-rep{rep}.png"
        proof.write_bytes(b"png")
        return drivers.Pass(frames_ms=self.frames_ms or [16.7] * 300, proof=proof, wall_start=1010.0,
                            wall_end=1015.0, notes=dict(self.notes or {"readout_unchecked": []}))


def plan(sp):
    return specs.plan(sp, SUITE, CONFIGS, STREAM)


def start(repo, **kw):
    con = migrated(paths.db_path())
    sp = specs.load(repo)
    machine = kw.pop("machine", None) or FakeMachine()
    driver = kw.pop("driver", None) or FakeDriver()
    return con, sp, machine, driver


def test_a_run_writes_its_run_passes_frames_and_metrics(repo):
    con, sp, machine, driver = start(repo)
    passes = plan(sp)
    run_id = runner.run(con, repo, sp, SUITE, STREAM, passes, machine=machine, play=driver, log=lambda *a: None)

    run = con.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    assert run["status"] == "done" and run["ended"] and run["error"] is None
    assert run["suite_version"] == sp["suite"][SUITE].version and run["stream_version"] == sp["stream"][STREAM].version
    env = json.loads(con.execute("SELECT snapshot_json FROM environment WHERE id = ?",
                                 (run["environment_id"],)).fetchone()[0])
    assert env["games"] == ["cyberpunk_2077", "horizon_zero_dawn"]
    assert run["git_commit"] is not None

    rows = con.execute("SELECT * FROM pass WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
    assert len(rows) == len(passes) == len(driver.calls) == 8
    assert machine.holds_checked == 8                         # the hold is checked before every pass
    assert [(r["scenario"], r["rep"], r["warmup"]) for r in rows] == \
           [(p["scenario"], p["rep"], int(p["warmup"])) for p in passes]
    for r in rows:
        assert r["status"] == "ok" and r["invalid_reason"] is None
        assert frames.read(repo, r["frames_path"], r["frames_sha256"]) == [16.7] * 300
        assert (repo / r["proof_path"]).read_bytes() == b"png"
        assert r["proof_path"].startswith(f"data/runs/{run_id}/{r['scenario']}/")
        assert json.loads(r["hw_json"])["summary"]["samples"] == 6     # samples at t = 1010..1015
        assert json.loads(r["other_load_json"])["gpu_before"]["processes"][0]["name"] == "Xorg"
        assert json.loads(r["notes_json"])["cooldown"] == {"waited_seconds": 0.0, "gpu_temp_c": 55.0, "cool": True}
        m = con.execute("SELECT * FROM metric WHERE pass_id = ?", (r["id"],)).fetchone()
        assert m["metrics_version"] == metrics.VERSION and json.loads(m["values_json"])["frames"] == 300
    assert all(s.started and s.stopped for s in machine.samplers)


def test_a_pass_waits_for_the_gpu_to_cool(repo):
    con, sp, _, driver = start(repo)
    machine = FakeMachine(temps=[70.0, 66.0, 59.0])
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=driver, log=lambda *a: None)
    notes = json.loads(con.execute("SELECT notes_json FROM pass").fetchone()[0])
    assert notes["cooldown"] == {"waited_seconds": 6.0, "gpu_temp_c": 59.0, "cool": True}

    machine = FakeMachine(temps=[75.0])                        # never cools: goes on after COOL_MAX_SECONDS
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=FakeDriver(), log=lambda *a: None)
    notes = json.loads(con.execute("SELECT notes_json FROM pass ORDER BY id DESC").fetchone()[0])
    assert notes["cooldown"]["cool"] is False and notes["cooldown"]["waited_seconds"] >= runner.COOL_MAX_SECONDS


def test_a_failed_pass_is_stored_and_ends_the_run(repo):
    con, sp, machine, _ = start(repo)
    driver = FakeDriver(fail_at=2)
    with pytest.raises(drivers.PassFailed):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp), machine=machine, play=driver, log=lambda *a: None)
    assert len(driver.calls) == 2                              # nothing played after the failure
    run = con.execute("SELECT status, error FROM run").fetchone()
    assert run["status"] == "error" and "screen 'main' not seen" in run["error"]
    rows = con.execute("SELECT status, error, frames_path FROM pass ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["ok", "error"]
    assert "PassFailed: screen 'main' not seen" in rows[1]["error"] and rows[1]["frames_path"] is None
    assert con.execute("SELECT count(*) FROM metric").fetchone()[0] == 1


def test_steam_refusing_to_start_is_a_failed_pass(repo):
    con, sp, machine, _ = start(repo)

    def refuses(*a):
        raise steam.GameAlreadyRunning("Steam says app 1091500 is running")
    with pytest.raises(steam.GameAlreadyRunning):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp), machine=machine, play=refuses, log=lambda *a: None)
    assert con.execute("SELECT status FROM pass").fetchone()[0] == "error"


def test_a_bug_in_a_driver_crashes_but_ends_the_run(repo):
    con, sp, machine, _ = start(repo)

    def buggy(*a):
        raise KeyError("oops")
    with pytest.raises(KeyError):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp), machine=machine, play=buggy, log=lambda *a: None)
    assert con.execute("SELECT status FROM run").fetchone()[0] == "error"
    assert con.execute("SELECT count(*) FROM pass").fetchone()[0] == 0     # a bug is not a pass result


def test_ctrl_c_stops_the_run(repo):
    con, sp, machine, _ = start(repo)

    def interrupted(n):
        if n == 3:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp), machine=machine, play=FakeDriver(on_play=interrupted),
                   log=lambda *a: None)
    run = con.execute("SELECT status, error FROM run").fetchone()
    assert run["status"] == "stopped" and "Ctrl-C" in run["error"]
    assert con.execute("SELECT count(*) FROM pass").fetchone()[0] == 2


def test_losing_the_gaming_hold_ends_the_run_before_the_next_pass(repo):
    con, sp, machine, _ = start(repo)

    def release(n):
        if n == 2:
            machine.held = False
    driver = FakeDriver(on_play=release)
    with pytest.raises(gaming_hold.GamingNotHeld):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp), machine=machine, play=driver, log=lambda *a: None)
    assert len(driver.calls) == 2
    assert con.execute("SELECT status, error FROM run").fetchone()["error"].startswith("GamingNotHeld")


def test_a_stream_run_is_refused_before_anything_is_written(repo):
    con, sp, machine, driver = start(repo)
    stream = "moonlight-5pro-1600p-35mbit"
    passes = specs.plan(sp, SUITE, CONFIGS, stream)
    with pytest.raises(runner.StreamNeedsClient, match="gamekit client run"):
        runner.run(con, repo, sp, SUITE, stream, passes, machine=machine, play=driver, log=lambda *a: None)
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 0 and not driver.calls


@pytest.mark.parametrize("driver_kw, sampler_error, says, has_metric", [
    (dict(notes={"readout_unchecked": ["DLSS indicator shows 310"]}), None,
     "readout checks not run: DLSS indicator shows 310", True),
    (dict(frames_ms=[16.7] * 50), None, "too few frames: 50 frames", False),
    ({}, OSError("nvidia-smi: not found"), "the hardware sampler stopped: OSError", True),
])
def test_a_pass_that_played_but_proves_too_little_is_stored_invalid(repo, driver_kw, sampler_error, says,
                                                                     has_metric):
    con, sp, machine, _ = start(repo)
    machine.sampler_error = sampler_error
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=FakeDriver(**driver_kw),
               log=lambda *a: None)
    p = con.execute("SELECT * FROM pass").fetchone()
    assert p["status"] == "ok" and says in p["invalid_reason"] and p["frames_path"]
    assert bool(con.execute("SELECT count(*) FROM metric").fetchone()[0]) == has_metric


def test_no_hardware_sample_in_the_window_makes_the_pass_invalid(repo):
    con, sp, machine, _ = start(repo)

    class Late(FakeDriver):
        def __call__(self, *a):
            p = super().__call__(*a)
            p.wall_start, p.wall_end = 5000.0, 5005.0
            return p
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=Late(), log=lambda *a: None)
    p = con.execute("SELECT invalid_reason, hw_json FROM pass").fetchone()
    assert p["invalid_reason"] == "no hardware sample in the measured seconds" and p["hw_json"] is None


def test_recompute_adds_rows_for_a_new_metrics_version_only(repo, monkeypatch):
    con, sp, machine, driver = start(repo)
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:2], machine=machine, play=driver, log=lambda *a: None)
    assert recompute.run(con, repo) == {"added": 0, "too_few_frames": []}
    old = metrics.VERSION
    monkeypatch.setattr(metrics, "VERSION", "metrics@newer")
    assert len(recompute.missing(con)) == 2
    assert recompute.run(con, repo) == {"added": 2, "too_few_frames": []}
    assert recompute.run(con, repo)["added"] == 0
    versions = con.execute("SELECT metrics_version, count(*) FROM metric GROUP BY 1").fetchall()
    assert {tuple(v) for v in versions} == {("metrics@newer", 2), (old, 2)}     # the old rows stay as they were


def test_recompute_refuses_a_changed_frames_file(repo, monkeypatch):
    con, sp, machine, driver = start(repo)
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=driver, log=lambda *a: None)
    path = repo / con.execute("SELECT frames_path FROM pass").fetchone()[0]
    path.write_text(json.dumps([10.0] * 300))
    monkeypatch.setattr(metrics, "VERSION", "metrics@newer")
    with pytest.raises(frames.FramesChanged):
        recompute.run(con, repo)
    assert con.execute("SELECT count(*) FROM metric WHERE metrics_version = 'metrics@newer'").fetchone()[0] == 0


def test_frames_files_are_written_once(repo):
    frames.write(repo, 1, "g.r", 0, [1.0])
    with pytest.raises(FileExistsError):
        frames.write(repo, 1, "g.r", 0, [2.0])


def test_cli_recompute_dry_run_changes_nothing(repo, capsys, monkeypatch):
    con, sp, machine, driver = start(repo)
    runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, play=driver, log=lambda *a: None)
    monkeypatch.setattr(metrics, "VERSION", "metrics@newer")
    assert cli.main(["recompute", "--dry-run"]) == 0
    assert "1 pass(es) have no metrics at metrics@newer" in capsys.readouterr().out
    assert len(recompute.missing(con)) == 1
    assert cli.main(["recompute"]) == 0
    assert "1 metric row(s) added" in capsys.readouterr().out


def test_cli_run_dry_run_reports_a_stream_run_it_would_refuse(repo, capsys):
    migrated(paths.db_path())
    sync.run(migrated(paths.db_path()), repo, log=lambda *a: None)
    args = ["run", "-s", SUITE, *sum((["-c", c] for c in CONFIGS), []), "-t", "moonlight-5pro-1600p-35mbit"]
    assert cli.main(args + ["--dry-run"]) == 0
    assert "stream: refuses: stream profile moonlight-5pro-1600p-35mbit opens a stream" in capsys.readouterr().out
    assert cli.main(args) == 1
    assert "gamekit client run" in capsys.readouterr().err


def test_the_tests_cannot_play_a_real_pass(repo):
    """The guard in conftest: a run that reaches the real drivers fails before any game is touched."""
    from conftest import RealDesktopInTest
    con, sp, machine, _ = start(repo)
    with pytest.raises(RealDesktopInTest):
        runner.run(con, repo, sp, SUITE, STREAM, plan(sp)[:1], machine=machine, log=lambda *a: None)
