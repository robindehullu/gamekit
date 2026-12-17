import shutil
from pathlib import Path

import pytest

from gamekit import db, migrations, paths


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A copy of the repo's specs and site.toml in a temporary folder, as GAMEKIT_ROOT: its database is
    tmp_path/data/gamekit.sqlite, never the real one."""
    for d in ("games", "scenarios", "configs", "streams", "suites", "presets", "readouts"):
        if (paths.CHECKOUT / d).exists():
            shutil.copytree(paths.CHECKOUT / d, tmp_path / d)
    shutil.copy(paths.CHECKOUT / "site.toml", tmp_path)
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
