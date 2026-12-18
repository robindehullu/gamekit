"""The database: the one way to open it. Results are append-only (CLAUDE.md).

Opening changes nothing (connect). The shape of the file is the business of gamekit/migrations.py, run by
`gamekit migrate`; filling it from the repo is `gamekit sync`. A pass's frame times are stored as a JSON file under
data/frames/ with its sha256 in the row, so metrics can be recomputed and the file checked.
"""
import sqlite3
import time
from pathlib import Path


class SchemaMismatch(RuntimeError):
    """The database is not at the schema this code is written for: run `gamekit migrate`."""

    def __init__(self, path, have: int, want: int):
        self.have, self.want = have, want
        if not Path(path).exists():
            msg = f"no database at {path}: `gamekit migrate` creates it"
        elif have < want:
            msg = f"{path} is at schema {have}, this code needs schema {want}: run `gamekit migrate`"
        else:
            msg = f"{path} is at schema {have}, newer than this code (schema {want}): update gamekit"
        super().__init__(msg)


class MachineMismatch(RuntimeError):
    """The database belongs to another machine (meta.machine) than this site.toml's [machine] name."""


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def schema_version(con) -> int:
    """meta.schema_version, 0 for a database without one (new, or empty)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return 0
    row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def machine(con) -> str | None:
    """meta.machine, the machine the database belongs to; None before migration step 5."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return None
    row = con.execute("SELECT value FROM meta WHERE key = 'machine'").fetchone()
    return row[0] if row else None


def open_raw(path: Path) -> sqlite3.Connection:
    """The file as it is, created when missing, in autocommit mode (each step opens its own transaction). For
    gamekit/migrations.py only: nothing is checked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def connect(path: Path, readonly: bool = False, behind_ok: bool = False) -> sqlite3.Connection:
    """Open the database. It changes nothing: migrations are `gamekit migrate`, syncing is `gamekit sync`.

    readonly: open the file read-only (`mode=ro`), for commands that only read. A database behind this code's schema
    raises SchemaMismatch, unless it is opened read-only with behind_ok (a dry run that shows what a command would do
    once migrated, and reads only tables every schema has); one ahead of it is refused for writing only.
    A database of another machine than site.toml's [machine] name raises MachineMismatch."""
    from . import migrations, site_config
    want = migrations.LATEST
    if not path.exists():
        raise SchemaMismatch(path, 0, want)
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        con = sqlite3.connect(path, timeout=60)
    have = schema_version(con)
    if (have < want and not (readonly and behind_ok)) or (have > want and not readonly):
        con.close()
        raise SchemaMismatch(path, have, want)
    owner, here = machine(con), site_config.machine()
    if owner is not None and owner != here:
        con.close()
        raise MachineMismatch(f"{path} belongs to machine {owner}, and this is {here} ([machine] name in site.toml):"
                              " each machine keeps its own database")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con

