"""The database: tables and the one way to open it. Results are append-only (CLAUDE.md).

Schema 1 holds the versioned specs, runs, passes and metrics. A pass's frame times are stored as a JSON file under
data/frames/ with its sha256 in the row, so metrics can be recomputed and the file checked.
"""
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 1

TABLES = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS spec_version (
  kind TEXT NOT NULL CHECK (kind IN ('game','scenario','config','stream','suite')),
  name TEXT NOT NULL, version TEXT NOT NULL, spec_json TEXT NOT NULL, first_seen TEXT NOT NULL,
  PRIMARY KEY (kind, name, version));
CREATE TABLE IF NOT EXISTS spec_current (
  kind TEXT NOT NULL, name TEXT NOT NULL, version TEXT,          -- version NULL = retired (file deleted)
  PRIMARY KEY (kind, name));
CREATE TABLE IF NOT EXISTS environment (
  id INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL, snapshot_json TEXT NOT NULL);  -- driver, Proton, game build, DLLs, access point
CREATE TABLE IF NOT EXISTS run (
  id INTEGER PRIMARY KEY, suite TEXT NOT NULL, suite_version TEXT NOT NULL,
  stream TEXT NOT NULL, stream_version TEXT NOT NULL,
  environment_id INTEGER REFERENCES environment(id),
  git_commit TEXT, git_dirty INTEGER, provenance TEXT,         -- provenance: NULL, or imported:<source>
  started TEXT NOT NULL, ended TEXT, status TEXT NOT NULL CHECK (status IN ('running','done','error','stopped')),
  error TEXT);
CREATE TABLE IF NOT EXISTS pass (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES run(id),
  scenario TEXT NOT NULL, scenario_version TEXT NOT NULL, config TEXT NOT NULL, config_version TEXT NOT NULL,
  rep INTEGER NOT NULL, warmup INTEGER NOT NULL,
  wall_start REAL, wall_end REAL, frames_path TEXT, frames_sha256 TEXT, proof_path TEXT,
  hw_json TEXT, stream_json TEXT, other_load_json TEXT,
  status TEXT NOT NULL CHECK (status IN ('ok','error')), error TEXT,
  invalid_reason TEXT,                                          -- set aside with a reason, never deleted
  UNIQUE (run_id, scenario_version, rep));
CREATE TABLE IF NOT EXISTS metric (
  pass_id INTEGER NOT NULL REFERENCES pass(id), metrics_version TEXT NOT NULL, values_json TEXT NOT NULL,
  computed TEXT NOT NULL, PRIMARY KEY (pass_id, metrics_version));
"""


class SchemaMismatch(RuntimeError):
    pass


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect(path: Path, create: bool = False, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        if not create and not path.exists():
            raise FileNotFoundError(f"{path} does not exist; `gamekit sync` creates it")
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if create and not readonly:
        con.executescript(TABLES)
        con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        con.commit()
    v = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if v is None or int(v[0]) != SCHEMA_VERSION:
        raise SchemaMismatch(f"database schema {v and v[0]}, code expects {SCHEMA_VERSION}")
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
