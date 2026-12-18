import shutil
from pathlib import Path

import pytest

from hardware_readings import readings

from gamekit import client, db, desk, drivers, migrations, paths, runqueue, steam, vinput


REAL_PLAY = drivers.play      # for the one test that checks an unknown driver is refused


class RealDesktopInTest(AssertionError):
    """A test reached the real desktop: it would have launched a game, killed a process or sent input."""


@pytest.fixture(autouse=True)
def no_real_desktop(monkeypatch):
    """No test plays a pass, launches a game, kills a process, makes an input device, calls the desktop over SSH or
    opens a stream or runs nvidia-smi for the GPU's processes, whatever path it takes: a test that reaches drivers.play,
    the real steam.Desktop, vinput.Input, client.Desktop, client.HiddenStream, readings.gpu_processes, desk.Desk (the
    `desk` command) or runqueue.Runs (a queue item's `gamekit run`) fails instead. Fakes override these methods and are not touched; the
    driver tests call a driver's own play with a fake desktop."""
    def refuse(*a, **k):
        raise RealDesktopInTest("a test reached the real desktop or client (drivers.play, steam.Desktop, "
                                "vinput.Input, client.Desktop, client.HiddenStream or readings.gpu_processes): "
                                "pass a fake")
    monkeypatch.setattr(steam.Desktop, "launch", refuse)
    monkeypatch.setattr(steam.Desktop, "kill", refuse)
    monkeypatch.setattr(vinput.Input, "__init__", refuse)
    monkeypatch.setattr(drivers, "play", refuse)
    monkeypatch.setattr(client.Desktop, "gamekit", refuse)          # no SSH to the desktop
    monkeypatch.setattr(client.HiddenStream, "start", refuse)       # no Xwayland or Moonlight
    monkeypatch.setattr(client.HiddenStream, "stop", refuse)
    monkeypatch.setattr(readings, "gpu_processes", refuse)          # the dashboard's notice and run's other load
    monkeypatch.setattr(desk.Desk, "call", refuse)                  # never `desk on/off --gaming`
    monkeypatch.setattr(runqueue.Runs, "play", refuse)              # never a real `gamekit run` from the queue


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A copy of the repo's specs and site.toml in a temporary folder, as GAMEKIT_ROOT: its database is
    tmp_path/data/gamekit.sqlite, never the real one."""
    for d in ("games", "scenarios", "configs", "streams", "suites", "presets", "readouts", "imports"):
        if (paths.CHECKOUT / d).exists():
            shutil.copytree(paths.CHECKOUT / d, tmp_path / d)
    site = (paths.CHECKOUT / "site.toml").read_text()
    for key in ("desk_state_dir", "evalkit_run_queue", "desk"):   # never this machine's gaming state
        line = next(x for x in site.splitlines() if x.startswith(f"{key} ="))
        site = site.replace(line, f'{key} = "{tmp_path / "desk" / key}"')
    for key in ("steam_library", "steam_console_log", "desktop_env", "horizon_zero_dawn", "cyberpunk_2077",
                "sunshine_log", "bench"):
        line = next(x for x in site.splitlines() if x.startswith(f"{key} ="))   # never this machine's games
        site = site.replace(line, f'{key} = "{tmp_path / "machine" / key}"')
    (tmp_path / "site.toml").write_text(site)
    monkeypatch.setenv("GAMEKIT_ROOT", str(tmp_path))
    return tmp_path


def migrated(path: Path):
    """A connection (db.connect) to a database at path, created and migrated to LATEST first."""
    con = db.open_raw(path)
    try:
        migrations.migrate(con, log=lambda *a: None)
    finally:
        con.close()
    return db.connect(path)
