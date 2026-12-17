"""The database: the one way to open it. Results are append-only (CLAUDE.md).

Opening changes nothing (connect). The shape of the file is the business of gamekit/migrations.py, run by
`gamekit migrate`; filling it from the repo is `gamekit sync`. A pass's frame times are stored as a JSON file under
data/frames/ with its sha256 in the row, so metrics can be recomputed and the file checked.
"""
import json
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


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def schema_version(con) -> int:
    """meta.schema_version, 0 for a database without one (new, or empty)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return 0
    row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def open_raw(path: Path) -> sqlite3.Connection:
    """The file as it is, created when missing, in autocommit mode (each step opens its own transaction). For
    gamekit/migrations.py only: nothing is checked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    """Open the database. It changes nothing: migrations are `gamekit migrate`, syncing is `gamekit sync`.

    readonly: open the file read-only (`mode=ro`), for commands that only read. A database behind this code's schema
    raises SchemaMismatch either way; one ahead of it is refused for writing only."""
    from . import migrations
    want = migrations.LATEST
    if not path.exists():
        raise SchemaMismatch(path, 0, want)
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        con = sqlite3.connect(path, timeout=60)
    have = schema_version(con)
    if have < want or (have > want and not readonly):
        con.close()
        raise SchemaMismatch(path, have, want)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def sync(con: sqlite3.Connection, specs) -> dict:
    """Record every current spec version; mark names whose file is gone as retired. Returns counts."""
    new = retired = 0
    seen = set()
    with con:
        for kind, group in specs.items():
            for s in group.values():
                seen.add((kind, s.name))
                cur = con.execute("INSERT OR IGNORE INTO spec_version VALUES (?,?,?,?,?)",
                                  (kind, s.name, s.version, json.dumps(s.data, sort_keys=True), now()))
                new += cur.rowcount
                con.execute("INSERT INTO spec_current VALUES (?,?,?) ON CONFLICT (kind, name) DO UPDATE SET "
                            "version = excluded.version", (kind, s.name, s.version))
        for kind, name in con.execute("SELECT kind, name FROM spec_current WHERE version IS NOT NULL").fetchall():
            if (kind, name) not in seen:
                con.execute("UPDATE spec_current SET version = NULL WHERE kind = ? AND name = ?", (kind, name))
                retired += 1
    return dict(new_versions=new, retired=retired)
