import pytest

from gamekit import cli, paths, specs, sync

from conftest import migrated


def record(con):
    with con:
        return sync.record(con, specs.load())


def test_record_versions_and_retire(repo):
    con = migrated(paths.db_path())
    assert record(con)["new_versions"] > 0
    assert record(con) == dict(new_versions=0, retired=0)
    (repo / "streams/no-stream.yaml").unlink()
    assert record(con)["retired"] == 1


def test_sync_is_cached_by_fingerprint(repo):
    con = migrated(paths.db_path())
    assert sync.due(con, repo) == list(sync.PARTS)            # never synced
    assert sync.run(con, repo, log=lambda *a: None) == list(sync.PARTS)
    assert sync.due(con, repo) == []
    assert sync.run(con, repo, log=lambda *a: None) == []     # nothing changed: nothing written
    (repo / "suites/stream-check.yaml").write_text((repo / "suites/stream-check.yaml").read_text() + "\n# a comment\n")
    assert sync.due(con, repo) == ["suites"]                   # by file hash, not by parsed spec
    (repo / "scenarios/horizon_zero_dawn/builtin_benchmark/ref.png").write_bytes(b"x")
    assert sync.due(con, repo) == ["scenarios", "suites"]
    sync.run(con, repo, log=lambda *a: None)
    assert sync.due(con, repo) == []


def test_sync_writes_nothing_when_lint_fails(repo):
    con = migrated(paths.db_path())
    (repo / "suites/broken.yaml").write_text("description: x\nscenarios:\n  - id: nope.route\n    reps: 1\n")
    with pytest.raises(specs.SpecError, match="unknown scenario nope.route"):
        sync.run(con, repo, log=lambda *a: None)
    assert sync.stored(con) == {}
    assert con.execute("SELECT count(*) FROM spec_version").fetchone()[0] == 0


RUN = ["run", "-s", "stream-check", "-c", "horizon-zero-dawn-dlaa-cap60", "-c", "cyberpunk-2077-rt-ultra-dlss-auto-cap60",
       "-t", "no-stream"]


def test_run_refuses_while_a_sync_is_due_and_run_sync_syncs_first(repo, capsys):
    migrated(paths.db_path()).close()
    assert cli.main(RUN) == 1
    assert "a sync is due" in capsys.readouterr().err
    assert cli.main(RUN + ["--dry-run"]) == 0                  # a dry run reports it and changes nothing
    assert "sync: refuses: a sync is due" in capsys.readouterr().out
    con = migrated(paths.db_path())
    assert sync.stored(con) == {}
    assert cli.main(RUN + ["--sync"]) == 1                     # synced, then refused: desk holds no queue here
    assert "gaming mode is off" in capsys.readouterr().err
    assert sync.due(con, repo) == []


def test_a_changed_preset_makes_a_sync_due(repo):
    con = migrated(paths.db_path())
    sync.run(con, repo, log=lambda *a: None)
    p = repo / "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json"
    p.write_bytes(p.read_bytes() + b"\n")
    assert sync.due(con, repo) == ["configs"]
