import functools
import shutil
from pathlib import Path

import pytest

from hardware_readings import readings

from gamekit import client, db, desk, drivers, migrations, paths, runqueue, site_config, steam, vinput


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
    monkeypatch.setattr(steam.Desktop, "stop_leftovers", refuse)
    monkeypatch.setattr(vinput.Input, "__init__", refuse)
    monkeypatch.setattr(drivers, "play", refuse)
    monkeypatch.setattr(client.Desktop, "gamekit", refuse)          # no SSH to the desktop
    monkeypatch.setattr(client.HiddenStream, "start", refuse)       # no Xwayland or Moonlight
    monkeypatch.setattr(client.HiddenStream, "stop", refuse)
    monkeypatch.setattr(readings, "gpu_processes", refuse)          # the dashboard's notice and run's other load
    monkeypatch.setattr(readings, "power_state", lambda: None)      # on AC whatever the machine running the tests
    monkeypatch.setattr(desk.Desk, "call", refuse)                  # never `desk on/off --gaming`
    monkeypatch.setattr(runqueue.Runs, "play", refuse)              # never a real `gamekit run` from the queue


FIXTURES = Path(__file__).parent / "fixtures"


class RealSiteInTest(AssertionError):
    """A test read this checkout's site.toml: this machine's values, not in git, so no test may depend on them."""


@pytest.fixture(autouse=True)
def no_real_site(monkeypatch):
    """No test reads the real site.toml: a test that needs one takes the `repo` (or `laptop`) fixture, whose site.toml
    is a fixture file with every path in the test's folder."""
    real, read = paths.CHECKOUT / site_config.FILE, site_config._read.__wrapped__

    @functools.cache
    def guarded(p: Path) -> dict:
        if p == real:
            raise RealSiteInTest(f"a test read {real}: take the `repo` fixture")
        return read(p)
    monkeypatch.setattr(site_config, "_read", guarded)


def write_site(root: Path, which: str) -> None:
    """Make tests/fixtures/site-<which>.toml the site.toml of root: every path in it is under root, so no test reaches
    this machine's games, gaming state or Sunshine. Never the real site.toml, which is not in git."""
    (root / "site.toml").write_text((FIXTURES / f"site-{which}.toml").read_text().replace("@TMP@", str(root)))
    site_config._read.cache_clear()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A copy of the repo's specs in a temporary folder with a desktop's site.toml (tests/fixtures/site-desktop.toml),
    as GAMEKIT_ROOT: its database is tmp_path/data/gamekit.sqlite, never the real one."""
    for d in ("games", "scenarios", "configs", "streams", "suites", "presets", "readouts", "imports"):
        if (paths.CHECKOUT / d).exists():
            shutil.copytree(paths.CHECKOUT / d, tmp_path / d)
    write_site(tmp_path, "desktop")
    monkeypatch.setenv("GAMEKIT_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture
def laptop(repo):
    """The temporary repo on a laptop: no gaming hold, no streams (tests/fixtures/site-laptop.toml)."""
    write_site(repo, "laptop")
    return repo


def migrated(path: Path):
    """A connection (db.connect) to a database at path, created and migrated to LATEST first."""
    con = db.open_raw(path)
    try:
        migrations.migrate(con, log=lambda *a: None)
    finally:
        con.close()
    return db.connect(path)
