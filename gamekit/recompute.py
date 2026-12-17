"""Metric rows: `run` writes one per pass as it goes, and `gamekit recompute` adds the ones a new metrics version
(gamekit/metrics.py) is missing, from the stored frame times.

A metric row is never changed: a new metrics version gets rows of its own, next to the old ones, so a comparison can
pick one version and never mix two. A pass gets a metric row when it played (status 'ok') and has a frames file,
whether or not it was marked invalid: an invalid pass still shows its numbers, with its reason.
"""
import json
from pathlib import Path

from . import db, frames, metrics


def store(con, pass_id: int, values: dict) -> None:
    """The metric row of a pass at this code's metrics version. The caller commits."""
    con.execute("INSERT INTO metric (pass_id, metrics_version, values_json, computed) VALUES (?, ?, ?, ?)",
                (pass_id, metrics.VERSION, json.dumps(values), db.now()))


def missing(con) -> list:
    """The passes that played and have frames but no metric row at metrics.VERSION, oldest first."""
    return con.execute(
        "SELECT id, frames_path, frames_sha256 FROM pass WHERE status = 'ok' AND frames_path IS NOT NULL"
        " AND id NOT IN (SELECT pass_id FROM metric WHERE metrics_version = ?) ORDER BY id",
        (metrics.VERSION,)).fetchall()


def run(con, root: Path, log=print) -> dict:
    """Add the missing metric rows; {added, too_few_frames: [pass ids]}. A frames file whose sha changed stops it
    (frames.FramesChanged) before that pass gets a row; the rows added before it stay."""
    added, few = 0, []
    for p in missing(con):
        ms = frames.read(root, p["frames_path"], p["frames_sha256"])
        try:
            values = metrics.compute(ms)
        except metrics.TooFewFrames as e:
            log(f"pass {p['id']}: no metrics ({e})")
            few.append(p["id"])
            continue
        store(con, p["id"], values)
        con.commit()
        added += 1
    return {"added": added, "too_few_frames": few}
