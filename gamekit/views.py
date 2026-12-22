"""What the dashboard shows: which rows each page takes and the numbers on it (DESIGN.md, "The dashboard"). The server
(gamekit/dashboard.py) only routes a request here and sends the answer as JSON; it decides nothing of its own.

The rules:
  - A comparison is at one metrics version, never two: the page picks one (default: this code's, metrics.VERSION,
    when it has rows, otherwise the version with the most rows) and every number in it is at that version.
  - A comparison has one table per scenario version, one row per machine x config version x stream profile version:
    runs from two machines are never averaged together. Its
    numbers are means over the measured passes: played (status 'ok'), not a warm-up, not invalid, with a metric row
    at the version. Invalid passes, passes that failed and passes without a metric row are counted beside, never in
    the means; the invalid ones are listed with their reasons.
  - A table says which access points its stream runs were on (the environment's wifi_bssid), so a page can say when
    they differ: a stream over a weak access point measures the Wi-Fi (DESIGN.md, "Why the access point is in the
    environment").
  - A table says which platform profiles its rows ran under (the environment's platform_profile, a laptop's
    balanced or performance), so a page can say when they differ.
  - An invalid pass still shows its numbers on its own page, with its reason.
  - The compute notice (compute_notice) shows the gaming hold only on a machine that has one ([machine] hold =
    "desk"), and the
    processes on the GPU always; a GPU that cannot be read is said, not an error. It decides nothing: a run still
    checks the hold itself (DESIGN.md, "Standalone from evalkit").

  - The queue page (queue) shows gamekit's queue file as it is, with whether a worker holds its lock now: a worker
    record or a running item without a worker means the worker died without cleaning up, and the page says so. It
    only shows; items are added and removed with `gamekit queue` (DESIGN.md, "The queue").

Every function but compute_notice and queue takes a connection from db.connect(readonly=True); all of them only read.
"""
import json
import subprocess
from pathlib import Path
from statistics import mean

from . import frames, gaming_hold, metrics, runqueue

MEAN_KEYS = ("avg", "median", "low1", "low01", "worst4s", "over20", "over33", "stutter")   # per pass, averaged
PROOF_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".json": "application/json", ".txt": "text/plain",
               ".csv": "text/plain", ".log": "text/plain"}
# A hardware sample as the pass page charts it: (gamekit's sampler key, the old scripts' key) per value. The samples
# of a gamekit run are hardware_readings.Sampler rows, timed by "t" (seconds since the epoch); those of an imported
# run are the old scripts' timeline, timed by "wall" ("t" there counts from the old sampler's start).
SAMPLE_KEYS = {"gpu_w": ("power_w", "pw"), "gpu_temp_c": ("temp_c", "temp"), "gpu_util_pct": ("util_pct", "util"),
               "gpu_mhz": ("sm_mhz", "sm"), "vram_mib": ("vram_mib", None), "cpu_pct": ("cpu_pct", "cpu")}

# How hardware_readings says the GPU could not be read: no nvidia-smi, one that hangs, output it cannot parse.
GPU_UNREADABLE = (OSError, subprocess.TimeoutExpired, ValueError, IndexError)


class NotFound(LookupError):
    """The request names a run, pass, metrics version or proof file that does not exist."""


def _json(s):
    return None if s is None else json.loads(s)


def _stream_clients(con) -> dict:
    """(stream profile, version) -> its client, None for no stream."""
    return {(r["name"], r["version"]): json.loads(r["spec_json"]).get("client")
            for r in con.execute("SELECT name, version, spec_json FROM spec_version WHERE kind = 'stream'")}


def _current(con) -> dict:
    """(kind, name) -> the version `sync` last recorded from the repo."""
    return {(r["kind"], r["name"]): r["version"] for r in con.execute("SELECT kind, name, version FROM spec_current")}


def environment_summary(snapshot: dict | None) -> dict:
    """What the runs page shows of an environment: the driver, Proton per game, the access point and the platform
    profile."""
    if snapshot is None:
        return {"driver": None, "proton": {}, "access_point": None, "platform_profile": None}
    gpu = snapshot.get("gpu")
    gpu = gpu[0] if isinstance(gpu, list) and gpu else gpu      # a run's snapshot lists the GPUs; an import has one
    return {"driver": (gpu or {}).get("driver"),
            "proton": {g: v.get("proton") for g, v in (snapshot.get("games") or {}).items()},
            "access_point": snapshot.get("wifi_bssid"), "platform_profile": snapshot.get("platform_profile")}


# ---------- metrics versions ----------

def metrics_versions(con) -> list[dict]:
    """Every metrics version with metric rows: {version, passes, first, current}, this code's first."""
    rows = [{"version": r["metrics_version"], "passes": r["n"], "first": r["first"],
             "current": r["metrics_version"] == metrics.VERSION}
            for r in con.execute("SELECT metrics_version, COUNT(*) AS n, MIN(computed) AS first FROM metric"
                                 " GROUP BY metrics_version")]
    return sorted(rows, key=lambda r: (not r["current"], -r["passes"], r["version"]))


def pick_metrics_version(con, asked: str | None) -> str:
    """The metrics version a page shows: the one asked for (NotFound when no row has it and it is not this code's),
    else this code's when it has rows, else the one with the most rows, else this code's."""
    have = metrics_versions(con)
    if asked is not None:
        if asked != metrics.VERSION and asked not in {v["version"] for v in have}:
            raise NotFound(f"no metric rows at {asked}")
        return asked
    return have[0]["version"] if have else metrics.VERSION


# ---------- runs ----------

def runs(con) -> list[dict]:
    """Every run, newest first, with its configs, environment summary and pass counts."""
    configs = {}
    for r in con.execute("SELECT DISTINCT run_id, config, config_version FROM pass ORDER BY config"):
        configs.setdefault(r["run_id"], []).append({"name": r["config"], "version": r["config_version"]})
    clients = _stream_clients(con)
    out = []
    for r in con.execute(
            "SELECT r.*, e.snapshot_json, COUNT(p.id) AS passes, COALESCE(SUM(p.warmup), 0) AS warmups,"
            " COALESCE(SUM(p.status = 'error'), 0) AS errors,"
            " COALESCE(SUM(p.status = 'ok' AND p.invalid_reason IS NOT NULL), 0) AS invalid"
            " FROM run r LEFT JOIN environment e ON e.id = r.environment_id LEFT JOIN pass p ON p.run_id = r.id"
            " GROUP BY r.id ORDER BY r.started DESC, r.id DESC"):
        row = {k: r[k] for k in r.keys() if k != "snapshot_json"}
        row["configs"] = configs.get(r["id"], [])
        row["client"] = clients.get((r["stream"], r["stream_version"]))
        row["environment"] = environment_summary(_json(r["snapshot_json"]))
        out.append(row)
    return out


def run(con, run_id: int, metrics_version: str) -> dict:
    """One run: its row, the code state, the whole environment snapshot and its passes with their metrics at
    metrics_version."""
    r = con.execute("SELECT r.*, e.hash AS environment_hash, e.snapshot_json FROM run r"
                    " LEFT JOIN environment e ON e.id = r.environment_id WHERE r.id = ?", (run_id,)).fetchone()
    if r is None:
        raise NotFound(f"no run {run_id}")
    out = {k: r[k] for k in r.keys() if k != "snapshot_json"}
    out["environment"] = _json(r["snapshot_json"])
    out["client"] = _stream_clients(con).get((r["stream"], r["stream_version"]))
    out["metrics_version"] = metrics_version
    out["passes"] = [
        {**{k: p[k] for k in ("id", "scenario", "scenario_version", "config", "config_version", "rep", "warmup",
                              "wall_start", "wall_end", "status", "error", "invalid_reason")},
         "metric": _json(p["values_json"])}
        for p in con.execute("SELECT p.*, m.values_json FROM pass p LEFT JOIN metric m ON m.pass_id = p.id"
                             " AND m.metrics_version = ? WHERE p.run_id = ? ORDER BY p.id",
                             (metrics_version, run_id))]
    return out


# ---------- comparison ----------

def comparison(con, metrics_version: str) -> dict:
    """The comparison at one metrics version: {metrics_version, tables}. A table is one scenario version:
    {scenario, scenario_version, current, rows, stream_access_points, stream_access_point_unknown}; a row is one
    config version x stream profile version (see the module's rules)."""
    clients = _stream_clients(con)
    current = _current(con)
    groups: dict[tuple, list] = {}
    for p in con.execute(
            "SELECT p.id, p.run_id, p.scenario, p.scenario_version, p.config, p.config_version, p.status,"
            " p.invalid_reason, r.stream, r.stream_version, r.provenance, r.machine, e.snapshot_json, m.values_json"
            " FROM pass p JOIN run r ON r.id = p.run_id LEFT JOIN environment e ON e.id = r.environment_id"
            " LEFT JOIN metric m ON m.pass_id = p.id AND m.metrics_version = ?"
            " WHERE p.warmup = 0 ORDER BY p.id", (metrics_version,)):
        key = (p["scenario"], p["scenario_version"], p["machine"], p["config"], p["config_version"], p["stream"],
               p["stream_version"])
        groups.setdefault(key, []).append(p)

    tables: dict[tuple, dict] = {}
    for (scenario, scenario_version, machine, config, config_version, stream, stream_version), ps in groups.items():
        t = tables.setdefault((scenario, scenario_version), {
            "scenario": scenario, "scenario_version": scenario_version,
            "current": current.get(("scenario", scenario)) == scenario_version, "rows": []})
        t["rows"].append(_comparison_row(ps, machine, config, config_version, stream, stream_version,
                                         clients.get((stream, stream_version)), current))
    for t in tables.values():
        stream_rows = [r for r in t["rows"] if r["client"] is not None]
        t["stream_access_points"] = sorted({a for r in stream_rows for a in r["access_points"] if a is not None})
        t["stream_access_point_unknown"] = sum(None in r["access_points"] for r in stream_rows)
        t["platform_profiles"] = sorted({x for r in t["rows"] for x in r["platform_profiles"]})
        for r in t["rows"]:
            r["access_points"] = sorted(a for a in r["access_points"] if a is not None) + \
                ([None] if None in r["access_points"] else [])
        t["rows"].sort(key=lambda r: (r["n"] == 0, -(r["mean"]["avg"] or 0) if r["n"] else 0, r["config"],
                                      r["machine"] or ""))
    return {"metrics_version": metrics_version,
            "tables": sorted(tables.values(), key=lambda t: (t["scenario"], not t["current"], t["scenario_version"]))}


def _comparison_row(ps, machine, config, config_version, stream, stream_version, client, current) -> dict:
    measured = [p for p in ps if p["status"] == "ok" and p["invalid_reason"] is None and p["values_json"] is not None]
    values = [json.loads(p["values_json"]) for p in measured]
    invalid = [{"pass": p["id"], "run": p["run_id"], "reason": p["invalid_reason"]}
               for p in ps if p["status"] == "ok" and p["invalid_reason"] is not None]
    envs = [environment_summary(_json(p["snapshot_json"])) for p in ps]
    return {
        "machine": machine, "config": config, "config_version": config_version,
        "config_current": current.get(("config", config)) == config_version,
        "stream": stream, "stream_version": stream_version, "client": client,
        "imported": any((p["provenance"] or "").startswith("imported:") for p in ps),
        "n": len(values), "passes": [p["id"] for p in measured], "runs": sorted({p["run_id"] for p in ps}),
        "mean": {k: round(mean(v[k] for v in values), 1) if values else None for k in MEAN_KEYS},
        "avg_range": [min(v["avg"] for v in values), max(v["avg"] for v in values)] if values else None,
        "max_ms": max(v["max_ms"] for v in values) if values else None,
        "invalid": invalid, "errors": sum(p["status"] == "error" for p in ps),
        "no_metric": sum(p["status"] == "ok" and p["invalid_reason"] is None and p["values_json"] is None
                         for p in ps),
        "access_points": {e["access_point"] for e in envs},
        "platform_profiles": sorted({e["platform_profile"] for e in envs if e["platform_profile"] is not None}),
    }


# ---------- invalid and failed passes ----------

def set_aside(con) -> list[dict]:
    """Every pass that is not measured because it is invalid (with its reason) or failed (with its error), newest
    first."""
    return [dict(r) for r in con.execute(
        "SELECT p.id, p.run_id, p.scenario, p.scenario_version, p.config, p.config_version, p.rep, p.warmup,"
        " p.status, p.error, p.invalid_reason, r.stream, r.started, r.provenance FROM pass p JOIN run r ON"
        " r.id = p.run_id WHERE p.status = 'error' OR p.invalid_reason IS NOT NULL ORDER BY r.started DESC, p.id DESC")]


# ---------- one pass ----------

def pass_detail(con, root: Path, pass_id: int) -> dict:
    """One pass: its row, its run, its metrics at every version, its frame times (checked against their sha256) with
    the frames over metrics.VERY_LATE_MS and metrics.LONG_MS, its hardware samples, notes, stream and other load."""
    p = con.execute("SELECT p.*, r.suite, r.stream, r.stream_version, r.provenance, r.imported_from,"
                    " r.status AS run_status, r.started AS run_started FROM pass p JOIN run r ON r.id = p.run_id"
                    " WHERE p.id = ?", (pass_id,)).fetchone()
    if p is None:
        raise NotFound(f"no pass {pass_id}")
    out = {k: p[k] for k in p.keys() if not k.endswith("_json")}
    out["notes"], out["stream_report"], out["other_load"] = (_json(p["notes_json"]), _json(p["stream_json"]),
                                                             _json(p["other_load_json"]))
    out["metrics"] = [{"version": m["metrics_version"], "computed": m["computed"], "values": json.loads(m["values_json"]),
                       "current": m["metrics_version"] == metrics.VERSION}
                      for m in con.execute("SELECT * FROM metric WHERE pass_id = ? ORDER BY computed", (pass_id,))]
    out["frames_ms"], out["frames_error"] = None, None
    if p["frames_path"] is not None:
        try:
            out["frames_ms"] = frames.read(root, p["frames_path"], p["frames_sha256"])
        except frames.FramesChanged as e:
            out["frames_error"] = str(e)
        except FileNotFoundError:
            out["frames_error"] = f"{p['frames_path']} is missing"
    out["slow_frames"] = slow_frames(out["frames_ms"] or [])
    hw = _json(p["hw_json"])
    out["hardware"] = None if hw is None else {
        "format": hw.get("format"), "summary": hw.get("summary"),
        "samples": hardware_samples(hw.get("samples") or [], p["wall_start"])}
    out["proof"] = None if p["proof_path"] is None else {
        "path": p["proof_path"], "type": PROOF_TYPES.get(Path(p["proof_path"]).suffix.lower())}
    return out


def slow_frames(ms: list[float]) -> dict:
    """The frames over VERY_LATE_MS (33.4) and LONG_MS (60), each as [seconds into the pass, ms], timed as
    metrics.compute times its long frames."""
    over33, over60, t = [], [], 0.0
    for x in ms:
        if x > metrics.VERY_LATE_MS:
            over33.append([round(t, 2), round(x, 1)])
        if x > metrics.LONG_MS:
            over60.append([round(t, 2), round(x, 1)])
        t += x / 1000
    return {"over33_ms": metrics.VERY_LATE_MS, "over60_ms": metrics.LONG_MS, "over33": over33, "over60": over60}


def hardware_samples(samples: list[dict], wall_start: float | None) -> list[dict]:
    """The samples as {s: seconds into the pass, gpu_w, gpu_temp_c, ...} (SAMPLE_KEYS), from either format."""
    out = []
    for s in samples:
        wall = s["wall"] if "wall" in s else s["t"]
        row = {"s": None if wall_start is None else round(wall - wall_start, 2)}
        for key, (new, old) in SAMPLE_KEYS.items():
            row[key] = s.get(new, s.get(old) if old else None)
        out.append(row)
    return out


def proof_file(con, root: Path, pass_id: int) -> tuple[Path, str]:
    """The proof file of a pass and its content type. NotFound unless it is a file of a known type under
    data/runs/ (a path in the database never reaches another file)."""
    r = con.execute("SELECT proof_path FROM pass WHERE id = ?", (pass_id,)).fetchone()
    if r is None or r["proof_path"] is None:
        raise NotFound(f"pass {pass_id} has no proof")
    runs_dir = (root / "data" / "runs").resolve()
    f = (root / r["proof_path"]).resolve()
    kind = PROOF_TYPES.get(f.suffix.lower())
    if runs_dir not in f.parents or not f.is_file() or kind is None:
        raise NotFound(f"pass {pass_id}: no proof file at {r['proof_path']}")
    return f, kind


def compute_notice(root: Path, read_gpu) -> dict:
    """Whether the GPU is free for a game, for the line on top of every page: {"hold": {"held", "why"} or None when
    this machine has no hold ([machine] hold = "none"), "gpu": {"vram_used_mib", "processes": [{pid, type, name,
    mib}], largest first} or {"error"}}. read_gpu returns what hardware_readings.readings.gpu_processes does."""
    hold = None
    if gaming_hold.configured(root):
        why = gaming_hold.why_not_held(root)
        hold = {"held": why is None, "why": why}
    try:
        used, procs = read_gpu()
    except GPU_UNREADABLE as e:
        return {"hold": hold, "gpu": {"error": f"{type(e).__name__}: {e}"}}
    processes = [{"pid": pid, "type": typ, "name": name, "mib": mib} for pid, typ, name, mib in procs]
    return {"hold": hold, "gpu": {"vram_used_mib": used,
                                  "processes": sorted(processes, key=lambda p: (-p["mib"], p["pid"]))}}


def queue(root: Path) -> dict:
    """gamekit's queue for its page: {"working": a worker holds the lock now, "worker": its record or None, "stale":
    a record or a running item is left without a worker, "items": [...], oldest first}. Reads only."""
    q = runqueue.read(root)
    working = runqueue.working(root)
    running = [x["id"] for x in q["items"] if x["state"] == "running"]
    stale = None
    if not working and (q["worker"] is not None or running):
        stale = ("the last worker ended without cleaning up"
                 + (f": item(s) {', '.join(map(str, running))} still say running" if running else "")
                 + "; check its log in data/logs/ and the gaming hold")
    return {"working": working, "worker": q["worker"], "stale": stale, "items": q["items"]}
