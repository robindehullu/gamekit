"""The dashboard's rules (gamekit/views.py) against a temporary database built row by row: which passes a comparison
counts, one metrics version at a time, access points, a pass's frames and samples, and where a proof may be."""
import json

import pytest

from gamekit import frames, metrics, views

from conftest import migrated

AP1, AP2 = "aa:aa:aa:00:00:01", "bb:bb:bb:00:00:02"
OLD = "metrics@00000000"


class Db:
    """A migrated database in the test's repo, with helpers that write rows as run and import-history do."""

    def __init__(self, root):
        self.root = root
        self.con = migrated(root / "data" / "gamekit.sqlite")
        for name, client in (("no-stream", None), ("moonlight", "legion-5pro")):
            self.con.execute("INSERT INTO spec_version VALUES ('stream', ?, 'v1', ?, '2026-12-18 10:00:00')",
                             (name, json.dumps({"client": client})))
        self.con.execute("INSERT INTO spec_current VALUES ('scenario', 'game.route', 's1')")
        self.con.execute("INSERT INTO spec_current VALUES ('config', 'cfg-a', 'c1')")
        self.envs = {}

    def env(self, ap, profile=None):
        if (ap, profile) not in self.envs:
            snap = {"gpu": {"driver": "620.73.04"}, "games": {"game": {"proton": "Proton 11"}}, "wifi_bssid": ap,
                    "platform_profile": profile}
            self.envs[ap, profile] = self.con.execute("INSERT INTO environment (hash, snapshot_json) VALUES (?, ?)",
                                                      (f"h{len(self.envs)}", json.dumps(snap))).lastrowid
        return self.envs[ap, profile]

    def run(self, stream="no-stream", ap=AP1, provenance=None, started="2026-12-18 10:00:00", status="done",
            machine="desktop", profile=None):
        return self.con.execute(
            "INSERT INTO run (suite, suite_version, stream, stream_version, environment_id, git_commit, git_dirty,"
            " provenance, machine, started, status) VALUES ('suite', 'u1', ?, 'v1', ?, 'abc1234', 0, ?, ?, ?, ?)",
            (stream, self.env(ap, profile), provenance, machine, started, status)).lastrowid

    def pass_(self, run_id, rep, avg=None, config="cfg-a", warmup=0, status="ok", invalid=None, version=None,
              scenario_version="s1", frames_ms=None, hw=None, proof=None):
        pid = self.con.execute(
            "INSERT INTO pass (run_id, scenario, scenario_version, config, config_version, rep, warmup, wall_start,"
            " wall_end, status, error, invalid_reason, hw_json, proof_path) VALUES (?, 'game.route', ?, ?, 'c1', ?,"
            " ?, 1000.0, 1060.0, ?, ?, ?, ?, ?)",
            (run_id, scenario_version, config, rep, warmup, status, "PassFailed: lost the screen" if status == "error"
             else None, invalid, json.dumps(hw) if hw else None, proof)).lastrowid
        if frames_ms is not None:
            path, sha = frames.write(self.root, run_id, "game.route", rep, frames_ms)
            self.con.execute("UPDATE pass SET frames_path = ?, frames_sha256 = ? WHERE id = ?", (path, sha, pid))
        if avg is not None:
            values = {"avg": avg, "median": avg, "low1": avg - 10, "low01": avg - 20, "worst4s": avg - 5,
                      "over20": 2, "over33": 1, "stutter": 0, "max_ms": 50.0 + rep}
            self.con.execute("INSERT INTO metric VALUES (?, ?, ?, '2026-12-18 10:00:00')",
                             (pid, version or metrics.VERSION, json.dumps(values)))
        self.con.commit()
        return pid


@pytest.fixture
def db(repo):
    d = Db(repo)
    yield d
    d.con.close()


def only_row(comparison):
    [table] = comparison["tables"]
    [row] = table["rows"]
    return table, row


def test_a_comparison_counts_measured_passes_only(db):
    r = db.run()
    db.pass_(r, 0, avg=200.0, warmup=1)
    measured = [db.pass_(r, 1, avg=100.0), db.pass_(r, 2, avg=110.0)]
    invalid = db.pass_(r, 3, avg=50.0, invalid="the stream did not hold")
    db.pass_(r, 4, status="error")
    db.pass_(r, 5)                                  # played, valid, but no metric row (too few frames)
    _, row = only_row(views.comparison(db.con, metrics.VERSION))
    assert row["n"] == 2 and row["passes"] == measured
    assert row["mean"]["avg"] == 105.0 and row["avg_range"] == [100.0, 110.0] and row["max_ms"] == 52.0
    assert row["invalid"] == [{"pass": invalid, "run": r, "reason": "the stream did not hold"}]
    assert (row["errors"], row["no_metric"]) == (1, 1)
    assert row["config_current"] and row["client"] is None


def test_a_comparison_is_at_one_metrics_version(db):
    r = db.run()
    db.pass_(r, 1, avg=100.0)
    db.pass_(r, 2, avg=300.0, version=OLD)
    _, row = only_row(views.comparison(db.con, metrics.VERSION))
    assert (row["n"], row["mean"]["avg"], row["no_metric"]) == (1, 100.0, 1)
    _, row = only_row(views.comparison(db.con, OLD))
    assert (row["n"], row["mean"]["avg"]) == (1, 300.0)


def test_rows_and_tables_split_by_version_and_stream(db):
    db.pass_(db.run(), 1, avg=100.0)
    db.pass_(db.run(stream="moonlight"), 1, avg=90.0)
    db.pass_(db.run(), 1, avg=80.0, scenario_version="s0")
    tables = views.comparison(db.con, metrics.VERSION)["tables"]
    assert [(t["scenario_version"], t["current"]) for t in tables] == [("s1", True), ("s0", False)]
    assert [(r["stream"], r["client"]) for r in tables[0]["rows"]] == [("no-stream", None), ("moonlight", "legion-5pro")]


def test_a_table_names_the_access_points_of_its_stream_runs(db):
    db.pass_(db.run(stream="moonlight", ap=AP1), 1, avg=60.0)
    db.pass_(db.run(stream="moonlight", ap=AP2), 1, avg=40.0)
    db.pass_(db.run(stream="no-stream", ap="cc:cc:cc:00:00:03"), 1, avg=100.0)   # not a stream: not listed
    db.pass_(db.run(stream="moonlight", ap=None), 2, avg=59.0, config="cfg-b")
    [table] = views.comparison(db.con, metrics.VERSION)["tables"]
    assert table["stream_access_points"] == [AP1, AP2]
    assert table["stream_access_point_unknown"] == 1
    row = next(r for r in table["rows"] if r["stream"] == "moonlight" and r["config"] == "cfg-a")
    assert row["access_points"] == [AP1, AP2]


def test_runs_of_two_machines_are_never_averaged_together(db):
    db.pass_(db.run(machine="desktop"), 1, avg=100.0)
    db.pass_(db.run(machine="laptop", profile="performance"), 1, avg=60.0)
    [table] = views.comparison(db.con, metrics.VERSION)["tables"]
    assert [(r["machine"], r["mean"]["avg"]) for r in table["rows"]] == [("desktop", 100.0), ("laptop", 60.0)]
    assert table["platform_profiles"] == ["performance"]


def test_a_table_names_the_platform_profiles_its_rows_mix(db):
    db.pass_(db.run(machine="laptop", profile="performance"), 1, avg=60.0)
    db.pass_(db.run(machine="laptop", profile="balanced"), 2, avg=50.0)
    [table] = views.comparison(db.con, metrics.VERSION)["tables"]
    [row] = table["rows"]
    assert table["platform_profiles"] == ["balanced", "performance"] and row["platform_profiles"] == table["platform_profiles"]


def test_the_default_metrics_version(db):
    assert views.pick_metrics_version(db.con, None) == metrics.VERSION      # no rows at all
    r = db.run()
    db.pass_(r, 1, avg=1.0, version=OLD)
    assert views.pick_metrics_version(db.con, None) == OLD                  # this code's has no rows yet
    db.pass_(r, 2, avg=1.0)
    assert views.pick_metrics_version(db.con, None) == metrics.VERSION
    assert views.pick_metrics_version(db.con, OLD) == OLD
    with pytest.raises(views.NotFound):
        views.pick_metrics_version(db.con, "metrics@nothere")


def test_runs_list_counts_and_environment(db):
    r = db.run(stream="moonlight", ap=AP2, provenance="imported:old")
    db.pass_(r, 0, avg=1.0, warmup=1)
    db.pass_(r, 1, avg=1.0, invalid="why")
    db.pass_(r, 2, status="error")
    [row] = views.runs(db.con)
    assert (row["passes"], row["warmups"], row["invalid"], row["errors"]) == (3, 1, 1, 1)
    assert row["configs"] == [{"name": "cfg-a", "version": "c1"}] and row["client"] == "legion-5pro"
    assert row["environment"] == {"driver": "620.73.04", "proton": {"game": "Proton 11"}, "access_point": AP2,
                                  "platform_profile": None}
    assert row["machine"] == "desktop"
    assert [p["id"] for p in views.set_aside(db.con)] == [3, 2]


def test_one_run_with_its_passes(db):
    r = db.run()
    db.pass_(r, 1, avg=100.0)
    db.pass_(r, 2, avg=50.0, invalid="too few frames")
    out = views.run(db.con, r, metrics.VERSION)
    assert [p["metric"]["avg"] for p in out["passes"]] == [100.0, 50.0]
    assert out["passes"][1]["invalid_reason"] == "too few frames"
    assert out["environment"]["wifi_bssid"] == AP1
    with pytest.raises(views.NotFound):
        views.run(db.con, 999, metrics.VERSION)


def test_a_pass_shows_its_frames_and_slow_ones(db):
    ms = [10.0] * 100 + [40.0, 70.0] + [10.0] * 10
    p = db.pass_(db.run(), 1, avg=90.0, frames_ms=ms, invalid="readout checks not run: dlss")
    out = views.pass_detail(db.con, db.root, p)
    assert out["frames_ms"] == ms and out["frames_error"] is None
    assert out["invalid_reason"] == "readout checks not run: dlss" and out["metrics"][0]["values"]["avg"] == 90.0
    assert out["slow_frames"]["over33"] == [[1.0, 40.0], [1.04, 70.0]]
    assert out["slow_frames"]["over60"] == [[1.04, 70.0]]


def test_a_changed_frames_file_is_said_not_shown(db):
    p = db.pass_(db.run(), 1, frames_ms=[10.0] * 120)
    path = db.con.execute("SELECT frames_path FROM pass WHERE id = ?", (p,)).fetchone()[0]
    (db.root / path).write_text(json.dumps([5.0] * 120))
    out = views.pass_detail(db.con, db.root, p)
    assert out["frames_ms"] is None and "changed after the pass" in out["frames_error"]


def test_hardware_samples_of_both_formats_are_timed_into_the_pass(db):
    new = {"summary": {"gpu_w": 300}, "samples": [{"t": 1010.0, "power_w": 300.0, "temp_c": 70.0, "util_pct": 99,
                                                   "sm_mhz": 1900, "vram_mib": 9000, "cpu_pct": 40.0}]}
    old = {"format": "old", "samples": [{"t": 29.0, "wall": 1005.5, "pw": 250.0, "temp": 65.0, "util": 50,
                                         "sm": 1800, "cpu": 70.0}]}
    r = db.run()
    out_new = views.pass_detail(db.con, db.root, db.pass_(r, 1, hw=new))["hardware"]["samples"]
    out_old = views.pass_detail(db.con, db.root, db.pass_(r, 2, hw=old))["hardware"]["samples"]
    assert out_new == [{"s": 10.0, "gpu_w": 300.0, "gpu_temp_c": 70.0, "gpu_util_pct": 99, "gpu_mhz": 1900,
                        "vram_mib": 9000, "cpu_pct": 40.0}]
    assert out_old == [{"s": 5.5, "gpu_w": 250.0, "gpu_temp_c": 65.0, "gpu_util_pct": 50, "gpu_mhz": 1800,
                        "vram_mib": None, "cpu_pct": 70.0}]


@pytest.mark.parametrize("proof", ["site.toml", "data/runs/../../site.toml", "data/runs/1/secret.key",
                                   "data/runs/1/missing.png"])
def test_a_proof_is_served_only_from_a_known_file_under_data_runs(db, proof):
    (db.root / "data" / "runs" / "1").mkdir(parents=True, exist_ok=True)
    (db.root / "data" / "runs" / "1" / "secret.key").write_text("x")
    p = db.pass_(db.run(), 1, proof=proof)
    with pytest.raises(views.NotFound):
        views.proof_file(db.con, db.root, p)


def test_a_proof_screenshot_is_served(db):
    f = db.root / "data" / "runs" / "1" / "game.route" / "proof" / "rep1.png"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"\x89PNG")
    p = db.pass_(db.run(), 1, proof="data/runs/1/game.route/proof/rep1.png")
    assert views.proof_file(db.con, db.root, p) == (f.resolve(), "image/png")


def test_the_summary_of_a_played_runs_environment_lists_its_gpus():
    snap = {"gpu": [{"name": "NVIDIA GeForce RTX 3070 Laptop GPU", "driver": "620.73.04"}], "games": {},
            "wifi_bssid": None, "platform_profile": "performance"}                 # environment.capture's shape
    assert views.environment_summary(snap) == {"driver": "620.73.04", "proton": {}, "access_point": None,
                                               "platform_profile": "performance"}
