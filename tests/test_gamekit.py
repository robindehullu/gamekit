import shutil
from pathlib import Path

import pytest

from gamekit import db, metrics, paths, specs
from gamekit.collectors import mangohud, moonlight

FIX = Path(__file__).parent / "fixtures"


def test_metrics_steady_60_with_one_long_frame():
    ms = [16.6667] * 600
    ms[300] = 80.0
    m = metrics.compute(ms)
    assert m["frames"] == 600
    assert m["median"] == 60.0
    assert m["over20"] == 1 and m["over33"] == 1 and m["stutter"] == 1
    assert m["max_ms"] == 80.0
    assert m["long_frames"] == [(5.0, 80.0)]            # listed with its time, never silently cut


def test_metrics_refuses_too_few_frames():
    with pytest.raises(metrics.TooFewFrames):
        metrics.compute([16.7] * 50)


def test_mangohud_reads_after_the_header():
    rows = mangohud.rows(FIX / "mangohud.csv")
    assert len(rows) == 300
    assert max(ft for _, ft in rows) == 80.0
    assert rows[0][0] == pytest.approx(0.0166667, rel=1e-3)


def test_mangohud_without_header_raises(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(mangohud.NoFrameHeader):
        mangohud.rows(p)


def test_moonlight_stats():
    s = moonlight.read(FIX / "moonlight.log")
    assert s["decode_fps"] == 59.97
    assert s["lost_network_pct"] == 0.06 and s["lost_jitter_pct"] == 0.45
    assert s["network_latency_ms"] == 9 and s["network_latency_var_ms"] == 2
    assert s["host_latency_max_ms"] == 155.5


def test_moonlight_without_block_raises():
    with pytest.raises(moonlight.NoStats):
        moonlight.parse("Frames dropped by your network connection: 0.00%\n")


def test_repo_lints_clean():
    assert specs.lint(specs.load(paths.CHECKOUT)) == []


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for d in ("games", "scenarios", "configs", "streams", "suites"):
        shutil.copytree(paths.CHECKOUT / d, tmp_path / d)
    shutil.copy(paths.CHECKOUT / "site.toml", tmp_path)
    monkeypatch.setenv("GAMEKIT_ROOT", str(tmp_path))
    return tmp_path


def test_lint_catches_bad_names_and_references(repo):
    (repo / "configs/horizon-zero-dawn-final.yaml").write_text("description: x\ngame: horizon_zero_dawn\n")
    (repo / "suites/broken.yaml").write_text("description: x\nscenarios:\n  - id: nope.route\n    reps: 1\n")
    problems = specs.lint(specs.load())
    assert any("history word" in p for p in problems)
    assert any("unknown scenario nope.route" in p for p in problems)


def test_scenario_version_follows_its_files(repo):
    before = specs.load()["scenario"]["horizon_zero_dawn.builtin_benchmark"].version
    (repo / "scenarios/horizon_zero_dawn/builtin_benchmark/ref.png").write_bytes(b"new reference")
    after = specs.load()["scenario"]["horizon_zero_dawn.builtin_benchmark"].version
    assert before != after


def test_plan_needs_one_config_per_game(repo):
    sp = specs.load()
    with pytest.raises(specs.SpecError):
        specs.plan(sp, "stream-check", ["horizon-zero-dawn-dlaa-cap60"], "no-stream")
    p = specs.plan(sp, "stream-check", ["horizon-zero-dawn-dlaa-cap60", "cyberpunk-2077-rt-ultra-dlss-auto-cap60"],
                   "no-stream")
    assert len(p) == 8 and sum(x["warmup"] for x in p) == 2


def test_sync_records_versions_and_retires(repo):
    con = db.connect(paths.db_path(), create=True)
    assert db.sync(con, specs.load())["new_versions"] > 0
    assert db.sync(con, specs.load()) == dict(new_versions=0, retired=0)
    (repo / "streams/no-stream.yaml").unlink()
    assert db.sync(con, specs.load())["retired"] == 1


HARDWARE = ("nvidia-smi", "/proc/meminfo", "/proc/stat", "/sys/class/hwmon", "cpufreq")


def test_only_hardware_readings_reads_the_hardware():
    """gamekit reads the hardware only through the hardware-readings package (DESIGN.md)."""
    import ast
    for p in (paths.CHECKOUT / "gamekit").rglob("*.py"):
        tree = ast.parse(p.read_text())
        prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in prose:
                assert not any(s in n.value for s in HARDWARE), f"{p.relative_to(paths.CHECKOUT)}:{n.lineno} {n.value!r}"
