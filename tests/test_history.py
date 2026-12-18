"""`gamekit import-history` (gamekit/history.py) against fake old results: never ~/bench, Steam or Sunshine's real log."""
import json
import os
import shutil
from datetime import datetime

import pytest

from gamekit import cli, db, frames, history, metrics, migrations, paths, site_config

from conftest import migrated

DAY = "2026-12-16"
OLD = {k: 0 for k in history.OLD_METRICS}
HW = {"gpu_util": 80.0, "encoder": 0.0}


def ts(hms: str) -> float:
    return datetime.strptime(f"{DAY} {hms}", "%Y-%m-%d %H:%M:%S").timestamp()


def series(n: int, base: float) -> list[float]:
    """n distinct-looking frame times, so a list is found at one place in a log only."""
    return [round(base + (i % 7) * 0.111 + (i % 3) * 0.013, 3) for i in range(n)]


def yaml_text(d: dict) -> str:
    return json.dumps(d, indent=1)          # json is yaml


@pytest.fixture
def old(repo):
    """The fake machine: [history] bench, Steam's library and Sunshine's log as site.toml names them in a test."""
    shutil.rmtree(repo / "imports", ignore_errors=True)
    (repo / "imports").mkdir()
    (repo / "imports" / "desktop.yaml").write_text(yaml_text({
        "description": "test desktop", "gpu_driver": "620.73.04", "proton": "Proton Experimental 11.0-20261209"}))
    # the access points are site.toml's [history] access_points (tests/fixtures/site-desktop.toml)
    bench = site_config.path("history", "bench", repo)
    bench.mkdir(parents=True)
    return repo


def sunshine_log(repo, sessions: list[tuple[str, str | None]], first="15:00:00", last="23:00:00"):
    lines = [f"[{DAY} {first}.000]: Info: Sunshine version: test"]
    for start, end in sessions:
        lines += [f"[{DAY} {start}.000]: Info: New streaming session started [active sessions: 1]",
                  f"[{DAY} {start}.100]: Info: Creating encoder [hevc_nvenc]",
                  f"[{DAY} {start}.200]: Info: Streaming bitrate is 26988000"]
        if end:
            lines.append(f"[{DAY} {end}.000]: Info: CLIENT DISCONNECTED")
    lines.append(f"[{DAY} {last}.000]: Info: still here")
    p = site_config.path("stream_host", "sunshine_log", repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")


# ---------- Horizon: hzd-bench.py ----------

def hzd_source(repo, label="x", log_start="16:00:00"):
    """A launch with a warm-up and one pass, its MangoHud log, its screenshots and a table filing it as no-stream."""
    folder = site_config.path("history", "bench", repo) / "hzd"
    (folder / "runs").mkdir(parents=True)
    (folder / "shots").mkdir()
    (folder / "logs").mkdir()
    warm, rep1 = series(200, 10.0), series(150, 8.0)
    rows, t = [], 0.0
    for ft in [16.0] * 50 + warm + [16.0] * 30 + rep1 + [16.0] * 20:
        t += ft / 1000
        rows.append(f"60,{ft},{int(t * 1e9)}")
    stamp = f"{DAY}_{log_start.replace(':', '-')}"
    (folder / "logs" / f"HorizonZeroDawn_{stamp}.csv").write_text(
        "os,cpu\nUbuntu,i5\nfps,frametime,elapsed\n" + "\n".join(rows) + "\n")
    (folder / "logs" / f"HorizonZeroDawn_{stamp}_summary.csv").write_text("summary\n")
    for i, fr in enumerate((warm, rep1)):
        (folder / "runs" / f"{label}-{i}.frames.json").write_text(json.dumps(fr))
        (folder / "shots" / f"{label}-{i}.png").write_bytes(b"png")
    (folder / "runs" / f"{label}.json").write_text(json.dumps({
        "label": label, "changes": {"Vsync": "False"}, "env": ["A=1"], "wrap": "", "error": None,
        "when": f"{DAY} 16:10:00",
        "runs": [dict(OLD, run=i, warmup=i == 0, end_marker_ms=150, load_s=12.0, hw=HW) for i in (0, 1)]}))
    (repo / "imports" / "hzd-test.yaml").write_text(yaml_text({
        "description": "test Horizon runs", "reader": "hzd_bench", "folder": "hzd",
        "scenario": "horizon_zero_dawn.builtin_benchmark", "measured": "the 175 s before the end marker",
        "preset_file": "presets/horizon_zero_dawn/ultra-dlss-balanced.ini",
        "configs": {"horizon-zero-dawn-imported-test": "a test setup"},
        "streams": {"no-stream": {"description": "no stream", "client": None}},
        "runs": {label: {"config": "horizon-zero-dawn-imported-test", "stream": "no-stream", "dlss": "2.3.5",
                         "notes": "from the README"}}}))
    return folder, warm, rep1


def test_mirage_runs_are_imported_also_from_the_folder_of_disturbed_ones(old):
    folder = site_config.path("history", "bench", old) / "acmirage"
    for d in ("runs", "disturbed", "shots", "logs"):
        (folder / d).mkdir(parents=True)
    good, bad = series(200, 10.0), series(150, 40.0)
    rows, t = [], 0.0
    for ft in [16.0] * 50 + good + [16.0] * 30 + bad + [16.0] * 20:
        t += ft / 1000
        rows.append(f"60,{ft},{int(t * 1e9)}")
    (folder / "logs" / f"ACMirage_{DAY}_16-00-00.csv").write_text(
        "os,cpu\nUbuntu,i5\nfps,frametime,elapsed\n" + "\n".join(rows) + "\n")
    for label, fr, error in (("runs/a", good, None), ("disturbed/b", bad, "RuntimeError('game died')")):
        (folder / f"{label}-0.frames.json").write_text(json.dumps(fr))
        (folder / "shots" / f"{label.split('/')[1]}-0.png").write_bytes(b"png")
        (folder / f"{label}.json").write_text(json.dumps({
            "label": label, "changes": {}, "env": [], "error": error, "when": f"{DAY} 16:10:00",
            "runs": [dict(OLD, run=0, warmup=False, load_s=9.0, results_s=95.5, hw=HW)]}))
    (folder / "disturbed" / "b.busy").write_text("16:00:08\n")
    run = {"config": "assassins-creed-mirage-high-uncapped", "stream": "no-stream"}
    (old / "imports" / "mirage-test.yaml").write_text(yaml_text({
        "description": "test Mirage runs", "reader": "acm_bench", "folder": "acmirage",
        "scenario": "assassins_creed_mirage.builtin_benchmark", "measured": "85 s from the loading",
        "preset_file": "presets/assassins_creed_mirage/high.ini",
        "configs": {"assassins-creed-mirage-high-uncapped": "a test setup"},
        "streams": {"no-stream": {"description": "no stream", "client": None}},
        "runs": {"a": run, "disturbed/b": dict(run, other_load="disturbed/b.busy",
                                               invalid=[{"rep": 0, "reason": "other work"}])}}))
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "mirage-test"]) == 0
    a, b = con.execute("SELECT r.imported_from, r.status, p.* FROM run r JOIN pass p ON p.run_id = r.id"
                       " ORDER BY r.imported_from").fetchall()
    assert (a["imported_from"], b["imported_from"]) == ("mirage-test/a", "mirage-test/disturbed/b")
    assert a["invalid_reason"] is None and frames.read(old, a["frames_path"], a["frames_sha256"]) == good
    assert b["invalid_reason"] == "other work" and frames.read(old, b["frames_path"], b["frames_sha256"]) == bad
    assert json.loads(a["notes_json"])["results_s"] == 95.5
    assert json.loads(b["other_load_json"])["seen_every_5s"] == ["16:00:08"]
    assert (old / "data/runs" / str(b["run_id"]) / "imported/acmirage/disturbed/b-0.frames.json").is_file()


def test_a_horizon_run_is_imported_once_with_its_frames_proof_metrics_and_sources(old):
    folder, warm, rep1 = hzd_source(old)
    sunshine_log(old, [("15:59:00", "16:00:02")])       # open over the warm-up only
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "hzd-test"]) == 0

    run = con.execute("SELECT * FROM run").fetchone()
    assert run["provenance"] == "imported:hzd-test" and run["imported_from"] == "hzd-test/x"
    assert run["machine"] == "desktop"                    # the machine whose database it is (site.toml)
    assert run["suite"] == "hzd-test" and run["suite_version"].startswith("imported-")
    assert run["stream"] == "no-stream" and run["status"] == "done" and run["ended"] == f"{DAY} 16:10:00"
    env = json.loads(con.execute("SELECT snapshot_json FROM environment WHERE id = ?",
                                 (run["environment_id"],)).fetchone()[0])
    assert env["wifi_bssid"] == "02:00:00:00:00:01"
    assert env["games"]["horizon_zero_dawn"]["dlss"] == {"nvngx_dlss.dll": "2.3.5"}

    passes = con.execute("SELECT * FROM pass ORDER BY rep").fetchall()
    assert [(p["rep"], p["warmup"]) for p in passes] == [(0, 1), (1, 0)]
    assert "a stream was open during the measured seconds" in passes[0]["invalid_reason"]
    assert passes[1]["invalid_reason"] is None
    assert frames.read(old, passes[1]["frames_path"], passes[1]["frames_sha256"]) == rep1
    assert passes[1]["wall_start"] == pytest.approx(ts("16:00:00") + (50 * 16 + sum(warm) + 30 * 16) / 1000, abs=0.01)
    assert passes[1]["wall_end"] - passes[1]["wall_start"] == pytest.approx(sum(rep1) / 1000, abs=0.01)
    assert (old / passes[1]["proof_path"]).read_bytes() == b"png"
    notes = json.loads(passes[1]["notes_json"])
    assert notes["imported"]["label"] == "x" and notes["table_notes"] == "from the README"
    assert notes["mangohud_log"].startswith("HorizonZeroDawn_")
    run_dir = old / "data" / "runs" / str(run["id"]) / "imported" / "hzd" / "runs"
    assert (run_dir / "x.json").is_file() and (run_dir / "x-1.frames.json").is_file()

    m = con.execute("SELECT pass_id, metrics_version, values_json FROM metric ORDER BY pass_id").fetchall()
    assert [r["metrics_version"] for r in m] == [metrics.VERSION] * 2
    assert json.loads(m[1]["values_json"]) == json.loads(json.dumps(metrics.compute(rep1)))

    cfg = con.execute("SELECT name, version, spec_json FROM spec_version WHERE kind = 'config'").fetchone()
    spec = json.loads(cfg["spec_json"])
    assert cfg["name"] == "horizon-zero-dawn-imported-test" and cfg["version"] == passes[1]["config_version"]
    assert spec["settings"] == {"Vsync": "False"} and spec["env"] == {"A": "1"} and len(spec["preset_sha256"]) == 64
    assert not con.execute("SELECT 1 FROM spec_current WHERE version LIKE 'imported-%'").fetchone()

    assert cli.main(["import-history", "hzd-test"]) == 0     # a second import adds nothing
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM pass").fetchone()[0] == 2


def test_a_dry_run_reads_and_checks_everything_and_writes_nothing(old, capsys):
    hzd_source(old)
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "hzd-test/x: new" in out and "rep 1:" in out and "dry run: nothing written" in out
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 0
    assert not (old / "data" / "runs").exists() and not (old / "data" / "frames").exists()


def test_a_stream_open_over_a_no_stream_pass_makes_that_pass_invalid(old, capsys):
    hzd_source(old)                                         # warm-up 16:00:00.8 to about :02.9, rep 1 from :03.4
    sunshine_log(old, [("15:30:00", "16:00:03")])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "--dry-run"]) == 0
    warmup = next(line for line in capsys.readouterr().out.splitlines() if "rep 0 warm-up" in line)
    assert "Sunshine session open from 2026-12-16 15:30:00" in warmup and "no Sunshine session" not in warmup
    assert cli.main(["import-history"]) == 0
    rows = con.execute("SELECT rep, invalid_reason, stream_json FROM pass ORDER BY rep").fetchall()
    assert rows[0]["invalid_reason"].startswith("a stream was open during the measured seconds of a no-stream run")
    assert json.loads(rows[0]["stream_json"])["sunshine_open"] == ["2026-12-16 15:30:00"]
    assert rows[1]["invalid_reason"] is None


def test_a_dry_run_needs_no_database(old, capsys):
    hzd_source(old)
    sunshine_log(old, [])
    assert cli.main(["import-history", "--dry-run"]) == 0
    assert not paths.db_path().exists()


def test_a_dry_run_on_a_database_before_migrate_shows_the_import_and_changes_nothing(old, capsys):
    hzd_source(old)
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    con.execute("DROP INDEX run_imported_from")
    con.execute("ALTER TABLE run DROP COLUMN imported_from")
    migrations.stamp(con, 3)
    con.commit()
    con.close()
    before = paths.db_path().read_bytes()
    assert cli.main(["import-history", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "== hzd-test: 1 run(s)" in out
    assert "schema 3" in out and "gamekit migrate" in out
    assert paths.db_path().read_bytes() == before
    assert cli.main(["import-history"]) == 1                # a real import still needs the migration
    assert "gamekit migrate" in capsys.readouterr().err


def test_a_file_the_table_does_not_name_stops_the_import(old, capsys):
    folder, _, _ = hzd_source(old)
    shutil.copy(folder / "runs" / "x.json", folder / "runs" / "other.json")
    sunshine_log(old, [])
    migrated(paths.db_path())
    assert cli.main(["import-history", "hzd-test"]) == 1
    assert "neither under `runs` nor `skip`" in capsys.readouterr().err
    table = json.loads((old / "imports" / "hzd-test.yaml").read_text())
    table["skip"] = {"oth*": "a test file"}
    (old / "imports" / "hzd-test.yaml").write_text(yaml_text(table))
    assert cli.main(["import-history", "--dry-run"]) == 0
    assert "left out other: a test file" in capsys.readouterr().out


def test_frames_found_in_no_log_stop_the_import_before_anything_is_written(old, capsys):
    folder, _, _ = hzd_source(old)
    (folder / "runs" / "x-1.frames.json").write_text(json.dumps(series(150, 30.0)))
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "hzd-test"]) == 1
    assert "no MangoHud log holds these 150 frames" in capsys.readouterr().err
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 0


def test_a_broken_table_is_refused_with_what_is_wrong(old, capsys):
    hzd_source(old)
    table = json.loads((old / "imports" / "hzd-test.yaml").read_text())
    table["runs"]["x"]["confg"] = "typo"
    table["configs"]["horizon-zero-dawn-dlaa"] = "neither a config nor imported"
    (old / "imports" / "hzd-test.yaml").write_text(yaml_text(table))
    assert cli.main(["import-history", "--dry-run"]) == 1
    err = capsys.readouterr().err
    assert "unknown key `confg` (did you mean `config`?)" in err
    table["runs"]["x"].pop("confg")
    (old / "imports" / "hzd-test.yaml").write_text(yaml_text(table))
    assert cli.main(["import-history", "--dry-run"]) == 1
    assert "neither in configs/ nor named horizon-zero-dawn-imported-<setup>" in capsys.readouterr().err


def test_a_run_that_fails_while_it_is_written_leaves_no_row_and_no_file(old, monkeypatch):
    hzd_source(old)
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    calls = []

    def store(con, pass_id, values):
        calls.append(pass_id)
        if len(calls) == 2:
            raise RuntimeError("disk full")

    monkeypatch.setattr(history.recompute, "store", store)
    plans, _ = history.plan(old, "hzd-test", set())
    with pytest.raises(RuntimeError, match="disk full"):
        history.write(con, old, plans, site_config.path("history", "bench", old))
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM spec_version").fetchone()[0] == 0
    assert not (old / "data" / "runs" / "1").exists() and not (old / "data" / "frames" / "1").exists()


# ---------- Cyberpunk: cp-bench.py and cp2077-stream-run.py ----------

def results_folder(repo, start: str, fr: list[float], summary: dict | None = None) -> None:
    """A results folder of the game named at `start`, whose frames.csv was last written when the route ended."""
    lib = site_config.path("steam", "library", repo)
    from gamekit import specs
    rd = specs.load(repo)["scenario"]["cyberpunk_2077.builtin_benchmark"].data["results_dir"]
    d = lib / rd / f"benchmark_{DAY}_{start.replace(':', '-')}"
    d.mkdir(parents=True)
    (d / "frames.csv").write_text("Frame,Frame time (ms),Fps\n" + "".join(f"{i},{x}\n" for i, x in enumerate(fr)))
    secs = sum(fr) / 1000
    data = {"time": secs, "frameNumber": len(fr), "averageFps": round(len(fr) / secs, 2), "renderWidth": 2560}
    (d / "summary.json").write_text(json.dumps({"Data": {**data, **(summary or {})}}))
    end = ts(start) + secs
    os.utime(d / "frames.csv", (end, end))


def timeline(t0: float, n: int) -> list[dict]:
    return [{"t": i, "wall": t0 + i, "util": 50.0} for i in range(n)]


def cp_bench_source(repo, runs: dict[str, str], stream: str):
    """One cp-bench.py pass per label, started at the given time, each with its timeline and results folder."""
    bench = site_config.path("history", "bench", repo)
    (bench / "cp2077" / "runs").mkdir(parents=True)
    (bench / "st").mkdir()
    out = {}
    for n, (label, start) in enumerate(runs.items()):
        fr = series(300, 16.0 + n)
        out[label] = fr
        (bench / "cp2077" / "runs" / f"{label}-0.frames.json").write_text(json.dumps(fr))
        (bench / "cp2077" / "runs" / f"{label}.json").write_text(json.dumps({
            "label": label, "changes": {}, "env": [], "when": f"{DAY} 21:00:00",
            "runs": [dict(OLD, run=0, freeze_ms=148, hw=HW, active={"DLSSPreset": 1})]}))
        (bench / "st" / f"cpb-{label}-0.json").write_text(json.dumps({"timeline": timeline(ts(start) - 20, 30)}))
        results_folder(repo, start, fr)
    (repo / "imports" / "cp-test.yaml").write_text(yaml_text({
        "description": "test Cyberpunk runs", "reader": "cp_bench", "folder": "cp2077", "timelines": "st",
        "scenario": "cyberpunk_2077.builtin_benchmark", "measured": "the whole benchmark",
        "preset_file": "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json",
        "configs": {"cyberpunk-2077-rt-ultra-dlss-auto-cap60": "the active settings"},
        "streams": {stream: {"description": "35 Mbit/s", "client": "legion-5pro", "resolution": "2560x1600",
                             "fps": 60, "bitrate_kbps": 35000, "codec": "HEVC"}},
        "runs": {label: {"config": "cyberpunk-2077-rt-ultra-dlss-auto-cap60", "stream": stream} for label in runs}}))
    return out


def test_a_cyberpunk_stream_pass_keeps_its_session_and_one_without_a_session_is_invalid(old):
    stream = "moonlight-5pro-1600p-35mbit"
    fr = cp_bench_source(old, {"held": "20:50:00", "failed": "21:00:00"}, stream)
    table = json.loads((old / "imports" / "cp-test.yaml").read_text())
    table["runs"]["held"]["stream_reported"] = [{"rep": 0, "source": "stream-bitrate.log", "lost_pct": 86.2}]
    table["runs"]["held"]["invalid"] = [{"rep": 0, "reason": "Moonlight lost 86% of the frames"}]
    (old / "imports" / "cp-test.yaml").write_text(yaml_text(table))
    sunshine_log(old, [("20:49:00", "20:52:00")])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "cp-test"]) == 0

    rows = {r["imported_from"]: r for r in con.execute("SELECT * FROM run")}
    held = con.execute("SELECT * FROM pass WHERE run_id = ?", (rows["cp-test/held"]["id"],)).fetchone()
    failed = con.execute("SELECT * FROM pass WHERE run_id = ?", (rows["cp-test/failed"]["id"],)).fetchone()
    s = json.loads(held["stream_json"])
    assert s["sunshine"]["bitrate_kbps"] == 26988 and s["reported"]["lost_pct"] == 86.2
    assert held["invalid_reason"] == "Moonlight lost 86% of the frames"
    assert "no Sunshine session over the measured seconds" in failed["invalid_reason"]
    assert held["wall_start"] == pytest.approx(ts("20:50:00"), abs=0.01)
    assert (old / held["proof_path"]).name == "summary.json"
    notes = json.loads(held["notes_json"])
    assert notes["results_folder"] == f"benchmark_{DAY}_20-50-00" and notes["freeze_ms"] == 148
    assert frames.read(old, held["frames_path"], held["frames_sha256"]) == fr["held"]
    hw = json.loads(held["hw_json"])
    assert hw["summary"] == HW and all(held["wall_start"] <= r["wall"] <= held["wall_end"] for r in hw["samples"])
    assert len(hw["samples"]) > 0


def stream_run_source(repo, label: str, start: str, fr: list[float]):
    bench = site_config.path("history", "bench", repo)
    (bench / "st").mkdir(parents=True, exist_ok=True)
    secs = sum(fr) / 1000
    (bench / "st" / f"{label}.json").write_text(json.dumps({
        "label": label, "n": 30, "preset": "Custom", "render": "2560x1600",
        "fps": {"averageFps": round(len(fr) / secs, 2), "frameNumber": len(fr), "time": secs},
        "gpu": {"util_avg": 60.0}, "timeline": timeline(ts(start) - 20, 30)}))


def stream_run_table(repo, runs: dict, skip: dict | None = None):
    bench = site_config.path("history", "bench", repo)
    (bench / "presets").mkdir(exist_ok=True)
    (bench / "presets" / "cp2077-S1600.json").write_text("{}")
    (repo / "imports" / "st-test.yaml").write_text(yaml_text({
        "description": "test stream tuning runs", "reader": "cp_stream_run", "folder": "st",
        "scenario": "cyberpunk_2077.builtin_benchmark", "measured": "the whole benchmark",
        "configs": {"cyberpunk-2077-imported-medium-1600p-cap60": "Medium, 2560x1600, cap 60"},
        "streams": {"no-stream": {"description": "no stream", "client": None}},
        "runs": {label: {"config": "cyberpunk-2077-imported-medium-1600p-cap60", "stream": "no-stream",
                         "preset": "presets/cp2077-S1600.json", "settings": {"MaximumFPS_OnOff": True}}
                 for label in runs},
        "skip": skip or {}}))


def test_a_stream_tuning_run_gets_the_frames_of_the_one_results_folder_in_its_timeline(old):
    fr = series(300, 16.0)
    results_folder(old, "10:00:00", fr)                 # same count and average, outside the timeline
    results_folder(old, "11:00:00", fr)
    stream_run_source(old, "own1", "11:00:00", fr)
    stream_run_table(old, ["own1"])
    sunshine_log(old, [], first="10:30:00")
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "st-test"]) == 0
    p = con.execute("SELECT * FROM pass").fetchone()
    assert json.loads(p["notes_json"])["results_folder"] == f"benchmark_{DAY}_11-00-00"
    assert frames.read(old, p["frames_path"], p["frames_sha256"]) == fr
    spec = json.loads(con.execute("SELECT spec_json FROM spec_version WHERE kind = 'config'").fetchone()[0])
    assert spec["preset"] == "presets/cp2077-S1600.json" and spec["settings"] == {"MaximumFPS_OnOff": True}
    run_id = con.execute("SELECT id FROM run").fetchone()[0]
    assert (old / "data" / "runs" / str(run_id) / "imported" / "presets" / "cp2077-S1600.json").is_file()


def test_two_results_folders_that_fit_one_run_stop_the_import(old, capsys):
    fr = series(300, 16.0)
    results_folder(old, "11:00:00", fr)
    results_folder(old, "11:00:04", fr)
    stream_run_source(old, "own1", "11:00:00", fr)
    stream_run_table(old, ["own1"])
    sunshine_log(old, [])
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "st-test"]) == 1
    assert "2 results folders" in capsys.readouterr().err
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 0


def test_a_pass_before_sunshines_log_keeps_the_tables_word_and_says_so(old):
    fr = series(300, 16.0)
    results_folder(old, "11:00:00", fr)
    stream_run_source(old, "t1", "11:00:00", fr)
    stream_run_table(old, ["t1"])
    sunshine_log(old, [], first="12:00:00")
    con = migrated(paths.db_path())
    assert cli.main(["import-history", "st-test"]) == 0
    p = con.execute("SELECT invalid_reason, stream_json FROM pass").fetchone()
    assert p["invalid_reason"] is None
    assert json.loads(p["stream_json"])["sunshine_note"] == "Sunshine's log does not reach back to these seconds"
