"""`gamekit sync`: bring the database in line with the repo. Runs on demand, never as a side effect of another command.

A sync checks every spec (specs.lint: a broken file stops it before anything is written), records every current spec
version in spec_version and spec_current, and retires names whose file is gone.

It is cached by file hash: `fingerprint` hashes everything a sync reads (below), and the database keeps the
fingerprint of the last sync in meta.sync_inputs. When nothing changed, `gamekit sync` says so and writes nothing.
`due` compares the two: `gamekit run` refuses to start while a sync is due (SyncDue), so a run never works from specs
the database has not seen; `gamekit run --sync` syncs first and says so.

What the fingerprint covers, by part:
  games      games/*.yaml
  scenarios  every file under scenarios/ (a scenario's version is the hash of its folder)
  configs    configs/*.yaml, and every file under presets/ and readouts/ (a config's version hashes the files it names)
  streams    streams/*.yaml
  suites     suites/*.yaml
  site       the client names in site.toml (lint checks a stream's client against them)
  code       the gamekit modules whose rules decide what a sync writes (CODE)
"""
import hashlib
import json
from pathlib import Path

from . import db, paths, site_config, specs

PARTS = ("games", "scenarios", "configs", "streams", "suites", "site", "code")
CODE = ("specs.py", "sync.py", "drivers/__init__.py")
SKIP = {"__pycache__", ".pytest_cache"}


class SyncDue(RuntimeError):
    """The repo changed since the last sync: the database does not know what a run would use."""

    def __init__(self, parts):
        self.parts = parts
        super().__init__(f"a sync is due ({', '.join(parts)} changed since the last sync): run `gamekit sync` first,"
                         " or `gamekit run --sync`")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tree(root: Path, *patterns: str) -> str:
    out = []
    for pattern in patterns:
        for p in sorted(root.glob(pattern)):
            if p.is_file() and not (set(p.relative_to(root).parts) & SKIP) and p.suffix != ".pyc":
                out.append((p.relative_to(root).as_posix(), _sha(p.read_bytes())))
    return _sha(json.dumps(out).encode())


def fingerprint(root: Path) -> dict:
    """{part: hash} of everything a sync reads (see the module docstring)."""
    code = paths.CHECKOUT / "gamekit"   # the code that runs, which GAMEKIT_ROOT does not move
    return {
        "games": _tree(root, "games/*.yaml"),
        "scenarios": _tree(root, "scenarios/**/*"),
        "configs": _tree(root, "configs/*.yaml", "presets/**/*", "readouts/**/*"),
        "streams": _tree(root, "streams/*.yaml"),
        "suites": _tree(root, "suites/*.yaml"),
        "site": _sha(json.dumps(site_config.clients(root)).encode()),
        "code": _sha(json.dumps([(n, _sha((code / n).read_bytes())) for n in CODE]).encode()),
    }


def stored(con) -> dict:
    row = con.execute("SELECT value FROM meta WHERE key = 'sync_inputs'").fetchone()
    return json.loads(row[0]) if row else {}


def due(con, root: Path) -> list[str]:
    """The parts that changed since the last sync, in PARTS order; [] when the database is in line with the repo.
    Reads files only, writes nothing: safe on a read-only connection."""
    last, now = stored(con), fingerprint(root)
    return [p for p in PARTS if last.get(p) != now[p]]


def require(con, root: Path):
    """SyncDue unless the database is in line with the repo."""
    parts = due(con, root)
    if parts:
        raise SyncDue(parts)


def run(con, root: Path, force=False, log=print) -> list[str]:
    """Sync when due (always with force). Returns the parts that had changed ([] when nothing was due). A spec that
    fails lint raises specs.SpecError before anything is written."""
    now = fingerprint(root)
    changed = [p for p in PARTS if stored(con).get(p) != now[p]]
    if not changed and not force:
        log("sync: up to date")
        return []
    sp = specs.load(root)
    specs.require_clean(sp, root)
    with con:
        counts = record(con, sp)
        con.execute("INSERT OR REPLACE INTO meta VALUES ('sync_inputs', ?)", (json.dumps(now, sort_keys=True),))
    log(f"sync: {', '.join(changed) or 'nothing'} changed{' (forced)' if force else ''}; "
        f"{counts['new_versions']} new version(s), {counts['retired']} retired")
    return changed


def record(con, sp) -> dict:
    """Record every current spec version; mark names whose file is gone as retired. Returns counts. The caller holds
    the transaction."""
    new = retired = 0
    seen = set()
    for kind, group in sp.items():
        for s in group.values():
            seen.add((kind, s.name))
            cur = con.execute("INSERT OR IGNORE INTO spec_version VALUES (?,?,?,?,?)",
                              (kind, s.name, s.version, json.dumps(s.data, sort_keys=True), db.now()))
            new += cur.rowcount
            con.execute("INSERT INTO spec_current VALUES (?,?,?) ON CONFLICT (kind, name) DO UPDATE SET "
                        "version = excluded.version", (kind, s.name, s.version))
    for kind, name in con.execute("SELECT kind, name FROM spec_current WHERE version IS NOT NULL").fetchall():
        if (kind, name) not in seen:
            con.execute("UPDATE spec_current SET version = NULL WHERE kind = ? AND name = ?", (kind, name))
            retired += 1
    return dict(new_versions=new, retired=retired)
