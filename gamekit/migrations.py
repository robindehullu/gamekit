"""Numbered migrations: `gamekit migrate` is the only code that changes the shape of the database.

Each step has a number, the schema version it brings the database to. `migrate` applies the steps above the
database's `meta.schema_version` in order; `db.connect` refuses a database whose version is not LATEST. A step runs
in one transaction (BEGIN IMMEDIATE ... COMMIT) and the version is stamped last, inside it: a step that fails leaves
the database at the version before. Every step checks the state it changes (does the table or column exist), never a
date or a marker of its own, so a step run on a database that already has its shape changes nothing.

Adding a migration (the next free number):
  @step(N, "what it changes, in a few words")
  def _something(con):
      if <the state is already there>:     # a table, a column, rows in the old shape
          return {}
      con.execute("ALTER TABLE ...")
      return {"columns added": 1}
Never edit a step that has shipped: a database that ran it keeps what it did. Then say what the new shape means in the
step's docstring, and add a test that runs the step on a database at the version before.

No step runs while a run is unfinished (status 'running'): code from before the step could still be writing the old
shape (UnfinishedRuns). A run that crashed and will never finish can be named in GAMEKIT_MIGRATE_IGNORE_RUNS.
"""
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db, paths

IGNORE_RUNS = "GAMEKIT_MIGRATE_IGNORE_RUNS"   # run ids a migration may leave unfinished (crashed runs)


@dataclass(frozen=True)
class Step:
    version: int
    title: str
    apply: Callable


STEPS: dict[int, Step] = {}


def step(version: int, title: str):
    def register(fn):
        assert version not in STEPS, f"two migration steps numbered {version}"
        STEPS[version] = Step(version, title, fn)
        return fn
    return register


class UnfinishedRuns(RuntimeError):
    """A migration would run while runs are unfinished: code from before it may still be writing."""

    def __init__(self, run_ids, version):
        self.run_ids = run_ids
        ids = ",".join(map(str, run_ids))
        super().__init__(
            f"runs {ids} are unfinished (status running): the database moves to schema {version} only when no run is"
            f" going. Let them finish. If they crashed and will never finish, run this once with {IGNORE_RUNS}={ids}.")


def refuse_while_running(con, version: int):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'run'").fetchone():
        return
    running = [r[0] for r in con.execute("SELECT id FROM run WHERE status = 'running' ORDER BY id")]
    allowed = {int(x) for x in os.environ.get(IGNORE_RUNS, "").replace(",", " ").split()}
    if [r for r in running if r not in allowed]:
        raise UnfinishedRuns(running, version)


def stamp(con, version: int):
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(version),))


def pending(version: int) -> list[Step]:
    """The steps `migrate` applies to a database at `version`, in order."""
    return [STEPS[v] for v in sorted(STEPS) if v > version]


def migrate(con, log=print) -> list[tuple[int, dict]]:
    """Apply the pending steps, each in its own transaction. `con` comes from db.open_raw (autocommit). Returns
    [(version, {what: count})]; [] when the database was up to date."""
    have = db.schema_version(con)
    if have > LATEST:
        raise db.SchemaMismatch(db_file(con), have, LATEST)
    done = []
    for s in pending(have):
        con.execute("BEGIN IMMEDIATE")
        try:
            refuse_while_running(con, s.version)
            n = s.apply(con) or {}
            stamp(con, s.version)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        done.append((s.version, n))
        changed = {k: v for k, v in n.items() if v}
        log(f"schema {s.version}: {s.title}" + (f" ({', '.join(f'{k} {v}' for k, v in changed.items())})" if changed else ""))
    return done


def db_file(con) -> str:
    return next(r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main")


def backup(path: Path) -> Path:
    """A copy of the database at path, taken with SQLite's backup API, in data/backups/; for `gamekit migrate` before
    it changes an existing file."""
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        dest_path = paths.backup_dir() / f"{path.stem}-schema{db.schema_version(src)}-{time.strftime('%Y%m%d-%H%M%S')}.sqlite"
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(dest_path)
        try:
            src.backup(dest)
        finally:
            dest.close()
    finally:
        src.close()
    return dest_path


def status(path: Path) -> dict:
    """{version, latest, pending: [(version, title)]} of the database at path, read-only; nothing is applied."""
    if not path.exists():
        return {"version": 0, "latest": LATEST, "pending": [(s.version, s.title) for s in pending(0)]}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        have = db.schema_version(con)
    finally:
        con.close()
    return {"version": have, "latest": LATEST, "pending": [(s.version, s.title) for s in pending(have)]}


def _statements(sql: str):
    """The statements of a script, one by one (executescript would commit the transaction they belong to)."""
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            yield buf.strip()
            buf = ""
    assert not buf.strip(), f"incomplete statement: {buf[:200]}"


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


# ---------- step 1: the tables of schema 1 ----------

SCHEMA_1 = """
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


@step(1, "the tables of schema 1: specs, environment, run, pass, metric")
def _schema_1(con):
    """The shape `connect(create=True)` made before migrations existed; such a database is stamped 1 already."""
    before = _tables(con)
    for statement in _statements(SCHEMA_1):
        con.execute(statement)
    return {"tables added": len(_tables(con) - before)}


# ---------- step 2: the sha of the uncommitted code a run used ----------

@step(2, "run.git_diff_sha: the sha of the uncommitted code a run used")
def _git_diff_sha(con):
    """run.git_diff_sha (code_state.code_state's diff_sha): NULL when the code was clean (git_dirty 0) or for a run
    from before this step; with git_dirty 1 it tells runs made with the same uncommitted code from others."""
    if "git_diff_sha" in {r[1] for r in con.execute("PRAGMA table_info(run)")}:
        return {}
    con.execute("ALTER TABLE run ADD COLUMN git_diff_sha TEXT")
    return {"columns added": 1}


# ---------- step 3: what a driver and the run noted about a pass ----------

@step(3, "pass.notes_json: what the driver and the run noted about a pass")
def _pass_notes(con):
    """pass.notes_json: the driver's notes (drivers.Pass.notes: its results folder or MangoHud log, the end marker,
    the readout checks it could not run, what the game reported) and the run's own (the cool-down before the pass).
    NULL for a pass written before this step, and for a pass that failed before its driver returned."""
    if "notes_json" in {r[1] for r in con.execute("PRAGMA table_info(pass)")}:
        return {}
    con.execute("ALTER TABLE pass ADD COLUMN notes_json TEXT")
    return {"columns added": 1}


# ---------- step 4: which old result a run was imported from ----------

@step(4, "run.imported_from: the old result an imported run comes from, once each")
def _imported_from(con):
    """run.imported_from: `<source>/<label>` for a run `gamekit import-history` made from the results of the scripts
    before gamekit (its provenance is `imported:<source>`); NULL for a run gamekit played. A unique index keeps one
    run per old label, so an import that is run twice adds nothing."""
    n = {}
    if "imported_from" not in {r[1] for r in con.execute("PRAGMA table_info(run)")}:
        con.execute("ALTER TABLE run ADD COLUMN imported_from TEXT")
        n["columns added"] = 1
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'run_imported_from'").fetchone():
        con.execute("CREATE UNIQUE INDEX run_imported_from ON run (imported_from) WHERE imported_from IS NOT NULL")
        n["indexes added"] = 1
    return n


# ---------- step 5: which machine ----------

@step(5, "run.machine and meta.machine: the machine a run was played on, and the database's own")
def _machine(con):
    """run.machine: [machine] name of the site.toml where the run was played (or imported); runs from different
    machines are never averaged together. meta.machine: the machine the database belongs to; db.connect refuses it
    on another one (db.MachineMismatch), so a copied data/ folder never mixes machines. A database is kept on the
    machine that made it, so the runs from before this step are that machine's: they get site.toml's name now."""
    from . import site_config
    name = site_config.machine()
    n = {}
    if "machine" not in {r[1] for r in con.execute("PRAGMA table_info(run)")}:
        con.execute("ALTER TABLE run ADD COLUMN machine TEXT")
        n["columns added"] = 1
        n["runs named"] = con.execute("UPDATE run SET machine = ? WHERE machine IS NULL", (name,)).rowcount
    if db.machine(con) is None:
        con.execute("INSERT INTO meta VALUES ('machine', ?)", (name,))
        n["machine named"] = 1
    return n


LATEST = max(STEPS)
