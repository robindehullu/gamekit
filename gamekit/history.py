"""`gamekit import-history`: the results of the scripts before gamekit, each imported once as a run with provenance
`imported:<source>` (DESIGN.md, porting plan step 6). An imported run can never be rerun: its specs are versions
named `imported-<hash>`, which no spec file has.

A source is a folder of old results under [history] bench in site.toml, and a table in the repo,
`imports/<source>.yaml` (schema specs.IMPORT_TABLE), which says what the files cannot: under which config and stream
profile each old label goes, what the notes of the time say about it (an invalid pass and why, Moonlight's numbers
from the client's own log), and why a file is left out. Every result file of the folder is either in the table's
`runs` or matched by its `skip`, so nothing is left out unseen. `imports/desktop.yaml` (specs.IMPORT_DESKTOP) holds
what the desktop ran on then: the driver and Proton. The access point by time (kernel journal) is this machine's own
and stays out of git: site.toml, [history] access_points.

Everything else comes from the files, by the reader the table names:
  hzd_bench      ~/bench/bin/hzd-bench.py: runs/<label>.json, runs/<label>-<i>.frames.json (the measured 175 s),
                 shots/<label>-<i>.png (the results screen: the proof). A pass's wall-clock window is where its frames
                 sit in the launch's MangoHud log (logs/HorizonZeroDawn_<start time>.csv).
  acm_bench      ~/bench/bin/acm-bench.py (Assassin's Creed Mirage): as hzd_bench, with the measured 85 s and the logs
                 logs/ACMirage_<start time>.csv. The results the old stream script set aside are in disturbed/ in place
                 of runs/, and their label is disturbed/<label>.
  cp_bench       ~/bench/bin/cp-bench.py: runs/<label>.json, runs/<label>-<i>.frames.json (the whole benchmark, as
                 gamekit's cli driver keeps it), and the pass's hardware timeline cpb-<label>-<i>.json in the table's
                 `timelines` folder.
  cp_stream_run  ~/bench/bin/cp2077-stream-run.py: <label>.json, one pass with a hardware timeline but no frames.
A Cyberpunk pass's frames and proof are the game's own results folder (benchmarkResults/benchmark_<time>/ of the
scenario's results_dir): the one with the pass's frames (cp_bench) or its frame count and average (cp_stream_run)
whose time falls in the pass's timeline. Its window is that folder's, as the cli driver takes it.

A metric is never copied from an old file: the frames are stored (gamekit/frames.py) and the metric row computed by
this code's metrics (gamekit/recompute.py). The old script's own numbers are kept in the pass's notes for reference.

A pass is checked like a pass `run` plays, and stored with its reason when it fails:
  - Sunshine's log (every rotated file of [stream_host] sunshine_log) is the desktop's account of the stream. Where it
    reaches back to a pass: a pass of a stream run with no session over its measured seconds is invalid, and so is a
    pass of a no-stream run with a session open at any moment of them. Where it does not, the table's word stands
    and the pass says so.
  - fewer frames than metrics.MIN_FRAMES (no metric row);
  - what the table's `invalid` says (from the notes of the time).
A source file that is not as the reader expects (frames in no log, no results folder or more than one) stops the
import before anything is written (SourceMismatch); so does a table that does not fit its folder (ImportTableError).

Each old label becomes one run, written in one transaction with its files: the frames, the proof under
data/runs/<run>/<scenario>/proof/, and a copy of every source file it was read from under data/runs/<run>/imported/,
so the import stands when the old folders are cleaned up. run.imported_from (`<source>/<label>`, unique) keeps a
label from being imported twice: a second import adds nothing.
"""
import fnmatch
import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from . import code_state, db, environment, frames, metrics, paths, recompute, site_config, specs
from .collectors import cyberpunk, mangohud, sunshine

TABLES = "imports"                  # imports/<source>.yaml; imports/desktop.yaml
DESKTOP = "desktop"
LAUNCH_LOGS = {"hzd_bench": "HorizonZeroDawn_*.csv", "acm_bench": "ACMirage_*.csv"}   # the readers of MangoHud logs
LOG_TIME = "%Y-%m-%d_%H-%M-%S"      # in the MangoHud log's name: when the log started, local time
OTHER_LOAD = {                      # what an `other_load` file lists, by the script that wrote it
    "hzd_bench": "a pytest, `evalkit run` or llama-server process was running (hzd-rerun.sh)",
    "acm_bench": "a pytest, `evalkit run`, llama-server or busy-loop process was running (acm-stream.sh)",
}
CP_FOLDER_TIME = "benchmark_%Y-%m-%d_%H-%M-%S"
TIMELINE_SLACK = 5.0                # s: a results folder is named a moment after the last timeline sample
MATCH_HEAD = 12                     # frames that locate a stored list in a MangoHud log before all are compared
OLD_METRICS = ("frames", "secs", "avg", "median", "low1", "low01", "worst4s", "max_ms", "over20", "over33", "stutter")
GAME_REPORTS = ("gameVersion", "presetName", "renderWidth", "renderHeight", "fpsClamp", "DLSSEnabled", "DLSSPreset",
                "DLSSQuality", "averageFps")


class ImportTableError(ValueError):
    """An import table is broken, or does not fit its source folder."""


class SourceMismatch(ValueError):
    """An old result file is not as its reader expects."""


# ---------- what the readers return ----------

@dataclass
class OldPass:
    rep: int
    warmup: bool
    frames_ms: list[float]
    wall_start: float
    wall_end: float
    proof: Path                         # a file, or a results folder (its summary.json is the proof)
    hw: dict                            # the old summary, its format and its samples over the window
    notes: dict
    files: list[Path] = field(default_factory=list)     # source files to keep a copy of


@dataclass
class OldRun:
    label: str
    file: Path
    setup: dict                         # what the source file says the run set: settings, env, wrap
    passes: list[OldPass]
    ended: str | None                   # the old script's own end time, local
    error: str | None = None
    files: list[Path] = field(default_factory=list)


# ---------- tables ----------

def table_names(root: Path) -> list[str]:
    return sorted(p.stem for p in (root / TABLES).glob("*.yaml") if p.stem != DESKTOP)


def load_table(root: Path, name: str, schema=specs.IMPORT_TABLE) -> dict:
    p = root / TABLES / f"{name}.yaml"
    if not p.is_file():
        raise ImportTableError(f"no table {p.relative_to(root)}; {TABLES}/ has {', '.join(table_names(root))}")
    try:
        d = specs._yaml(p)
    except specs.SpecError as e:
        raise ImportTableError(str(e)) from e
    errs = specs.run_schema(schema, d, f"{TABLES}/{name}.yaml")
    if errs:
        raise ImportTableError("\n".join(errs))
    return d


def check_table(name: str, t: dict, sp: dict) -> None:
    """The checks across the table and the repo's specs."""
    where = f"{TABLES}/{name}.yaml"
    errs = []
    scenario = sp["scenario"].get(t["scenario"])
    if scenario is None:
        raise ImportTableError(f"{where}: scenario {t['scenario']!r} is not in scenarios/")
    game = scenario.data["game"]
    prefix = game.replace("_", "-") + "-"
    for c in t["configs"]:
        if not specs.KEBAB.match(c) or not c.startswith(prefix):
            errs.append(f"{where}: config {c!r} must be kebab-case and start with {prefix!r}")
        elif c not in sp["config"] and not c.startswith(prefix + "imported-"):
            errs.append(f"{where}: config {c!r} is neither in configs/ nor named {prefix}imported-<setup>")
    for label, r in t["runs"].items():
        if r["config"] not in t["configs"]:
            errs.append(f"{where}: run {label!r}: config {r['config']!r} is not under `configs`")
        if r["stream"] not in t["streams"]:
            errs.append(f"{where}: run {label!r}: stream {r['stream']!r} is not under `streams`")
        if t["reader"] == "cp_stream_run" and "preset" not in r:
            errs.append(f"{where}: run {label!r}: a cp_stream_run run names its `preset`")
    if t["reader"] in ("hzd_bench", "acm_bench", "cp_bench") and "preset_file" not in t:
        errs.append(f"{where}: reader {t['reader']} needs `preset_file`")
    if t["reader"] == "cp_bench" and "timelines" not in t:
        errs.append(f"{where}: reader cp_bench needs `timelines`")
    if errs:
        raise ImportTableError("\n".join(errs))


# ---------- readers ----------

def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except FileNotFoundError as e:
        raise SourceMismatch(f"{p} is missing") from e


def _env(lines: list[str]) -> dict:
    return dict(x.split("=", 1) for x in lines)


def _local(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def labels(folder: Path, reader: str) -> list[str]:
    """The result files of a source folder, by label."""
    if reader == "acm_bench":
        return sorted(p.stem if d == "runs" else f"{d}/{p.stem}" for d in ("runs", "disturbed")
                      for p in (folder / d).glob("*.json") if not p.name.endswith(".frames.json"))
    if reader in ("hzd_bench", "cp_bench"):
        return sorted(p.stem for p in (folder / "runs").glob("*.json") if not p.name.endswith(".frames.json"))
    return sorted(p.relative_to(folder).with_suffix("").as_posix() for p in folder.rglob("*.json"))


class MangoHudLogs:
    """The MangoHud logs of a game's launches, to find where a stored frames list sits in them."""

    def __init__(self, folder: Path, names: str):
        self.logs = []
        for p in sorted(folder.glob(names)):
            if p.stem.endswith("_summary"):
                continue
            start = datetime.strptime(p.stem.split("_", 1)[1], LOG_TIME).timestamp()
            rows = mangohud.rows(p)
            self.logs.append((p, start, rows, [round(ft, 3) for _, ft in rows]))

    def window(self, fr: list[float]) -> tuple[Path, float, float]:
        head = fr[:MATCH_HEAD]
        for p, start, rows, rounded in self.logs:
            for i in range(len(rounded) - len(fr) + 1):
                if rounded[i:i + MATCH_HEAD] == head and rounded[i:i + len(fr)] == fr:
                    j = i + len(fr) - 1
                    return p, start + rows[i][0] - rows[i][1] / 1000, start + rows[j][0]
        raise SourceMismatch(f"no MangoHud log holds these {len(fr)} frames")


class ResultsFolders:
    """Cyberpunk's own results folders: benchmarkResults/benchmark_<time>/ with frames.csv and summary.json."""

    def __init__(self, folder: Path):
        self.folders = []
        for d in sorted(folder.glob("benchmark_*")):
            if (d / "frames.csv").is_file() and (d / "summary.json").is_file():
                self.folders.append((d, datetime.strptime(d.name, CP_FOLDER_TIME).timestamp()))
        self._frames, self._summary = {}, {}

    def frames(self, d: Path) -> list[float]:
        if d not in self._frames:
            self._frames[d] = cyberpunk.frames(d)
        return self._frames[d]

    def summary(self, d: Path) -> dict:
        if d not in self._summary:
            self._summary[d] = cyberpunk.summary(d)
        return self._summary[d]

    def find(self, t0: float, t1: float, what: str, same) -> Path:
        """The one folder named within [t0, t1 + TIMELINE_SLACK] for which same(folder) holds."""
        hits = [d for d, t in self.folders if t0 <= t <= t1 + TIMELINE_SLACK and same(d)]
        if len(hits) != 1:
            raise SourceMismatch(f"{len(hits)} results folders of {_local(t0)}-{_local(t1)} have {what}"
                                 + (f": {', '.join(d.name for d in hits)}" if hits else ""))
        return hits[0]

    def window(self, d: Path) -> tuple[float, float]:
        """The measured seconds, as the cli driver takes them: the game's own measured time before frames.csv was
        last written."""
        end = (d / "frames.csv").stat().st_mtime
        return end - float(self.summary(d)["time"]), end


def _timeline(rows: list[dict], t0: float, t1: float) -> list[dict]:
    return [r for r in rows if t0 <= r["wall"] <= t1]


def read_hzd(folder: Path, label: str, logs: MangoHudLogs) -> OldRun:
    f = folder / "runs" / f"{label}.json"
    d = _json(f)
    passes = []
    for r in d["runs"]:
        i = r["run"]
        ff = folder / "runs" / f"{label}-{i}.frames.json"
        fr = _json(ff)
        try:
            log, t0, t1 = logs.window(fr)
        except SourceMismatch as e:
            raise SourceMismatch(f"{ff}: {e}") from e
        shot = folder / "shots" / f"{label}-{i}.png"
        if not shot.is_file():
            raise SourceMismatch(f"{shot} is missing: the pass has no proof")
        passes.append(OldPass(
            rep=i, warmup=bool(r["warmup"]), frames_ms=fr, wall_start=t0, wall_end=t1, proof=shot,
            hw={"format": "benchlib.Sampler summary (hzd-bench.py)", "summary": r["hw"], "samples": []},
            notes={"mangohud_log": log.name, "old_script": {k: r[k] for k in OLD_METRICS},
                   "end_marker_ms": r["end_marker_ms"], "load_s": r["load_s"]},
            files=[ff]))
    return OldRun(label=label, file=f, setup={"settings": d["changes"], "env": _env(d["env"]), "wrap": d["wrap"]},
                  passes=passes, ended=d["when"], error=d["error"], files=[f])


def read_acm(folder: Path, label: str, logs: MangoHudLogs) -> OldRun:
    f = folder / (f"{label}.json" if "/" in label else f"runs/{label}.json")
    d = _json(f)
    passes = []
    for r in d["runs"]:
        i = r["run"]
        ff = f.with_name(f"{f.stem}-{i}.frames.json")
        fr = _json(ff)
        try:
            log, t0, t1 = logs.window(fr)
        except SourceMismatch as e:
            raise SourceMismatch(f"{ff}: {e}") from e
        shot = folder / "shots" / f"{f.stem}-{i}.png"
        if not shot.is_file():
            raise SourceMismatch(f"{shot} is missing: the pass has no proof")
        passes.append(OldPass(
            rep=i, warmup=bool(r["warmup"]), frames_ms=fr, wall_start=t0, wall_end=t1, proof=shot,
            hw={"format": "benchlib.Sampler summary (acm-bench.py)", "summary": r["hw"], "samples": []},
            notes={"mangohud_log": log.name, "old_script": {k: r[k] for k in OLD_METRICS},
                   "load_s": r["load_s"], "results_s": r["results_s"]},
            files=[ff]))
    return OldRun(label=label, file=f, setup={"settings": d["changes"], "env": _env(d["env"])},
                  passes=passes, ended=d["when"], error=d["error"], files=[f])


def read_cp_bench(folder: Path, timelines: Path, label: str, results: ResultsFolders) -> OldRun:
    f = folder / "runs" / f"{label}.json"
    d = _json(f)
    passes = []
    for r in d["runs"]:
        i = r["run"]
        ff = folder / "runs" / f"{label}-{i}.frames.json"
        fr = _json(ff)
        tf = timelines / f"cpb-{label}-{i}.json"
        rows = _json(tf)["timeline"]
        try:
            res = results.find(rows[0]["wall"], rows[-1]["wall"], "these frames", lambda x: results.frames(x) == fr)
        except SourceMismatch as e:
            raise SourceMismatch(f"{ff}: {e}") from e
        t0, t1 = results.window(res)
        passes.append(OldPass(
            rep=i, warmup=False, frames_ms=fr, wall_start=t0, wall_end=t1, proof=res,
            hw={"format": "benchlib.Sampler summary (cp-bench.py); samples: cp2077-stream-run.py timeline",
                "summary": r["hw"], "samples": _timeline(rows, t0, t1)},
            notes={"results_folder": res.name, "game_reports": {k: results.summary(res).get(k) for k in GAME_REPORTS},
                   "old_script": {k: r[k] for k in OLD_METRICS}, "freeze_ms": r["freeze_ms"], "active": r["active"]},
            files=[ff, tf]))
    return OldRun(label=label, file=f, setup={"settings": d["changes"], "env": _env(d["env"])},
                  passes=passes, ended=d["when"], files=[f])


def read_cp_stream_run(folder: Path, label: str, results: ResultsFolders) -> OldRun:
    f = folder / f"{label}.json"
    d = _json(f)
    rows = d["timeline"]
    want = (d["fps"]["frameNumber"], d["fps"]["averageFps"])

    def same(x):
        s = results.summary(x)
        return (s["frameNumber"], round(s["averageFps"], 2)) == want

    try:
        res = results.find(rows[0]["wall"], rows[-1]["wall"], f"{want[0]} frames at {want[1]} fps", same)
    except SourceMismatch as e:
        raise SourceMismatch(f"{f}: {e}") from e
    t0, t1 = results.window(res)
    p = OldPass(
        rep=0, warmup=False, frames_ms=results.frames(res), wall_start=t0, wall_end=t1, proof=res,
        hw={"format": "cp2077-stream-run.py summary and timeline", "summary": d["gpu"],
            "samples": _timeline(rows, t0, t1)},
        notes={"results_folder": res.name, "game_reports": {k: results.summary(res).get(k) for k in GAME_REPORTS},
               "old_script": {"fps": d["fps"], "preset": d["preset"], "render": d["render"]}})
    return OldRun(label=label, file=f, setup={}, passes=[p], ended=None, files=[f])


# ---------- the stream check ----------

class SunshineLogs:
    """Every rotated file of Sunshine's log, each with the seconds it covers."""

    def __init__(self, path: Path):
        self.files = []
        for p in sorted(path.parent.glob(path.name + "*")):
            text = p.read_text(errors="ignore")
            span = sunshine.span(text)
            if span:
                self.files.append((p, text, span))

    def covering(self, t0: float, t1: float):
        """The text of the file that covers [t0, t1], or None."""
        for _, text, (a, b) in self.files:
            if a <= t0 and t1 <= b:
                return text
        return None


def check_stream(logs: SunshineLogs, profile: dict, t0: float, t1: float) -> tuple[dict, str | None]:
    """(what Sunshine's log says about the pass, the reason it is invalid or None)."""
    text = logs.covering(t0, t1)
    if text is None:
        return {"sunshine": None, "sunshine_note": "Sunshine's log does not reach back to these seconds"}, None
    if profile["client"] is not None:
        try:
            return {"sunshine": sunshine.during(text, t0, t1)}, None
        except sunshine.NoSession as e:
            return {"sunshine": None}, f"no Sunshine session over the measured seconds ({e})"
    found = sunshine.open_during(text, t0, t1)
    if found:
        return {"sunshine": None, "sunshine_open": [_local(s.started) for s in found]}, (
            f"a stream was open during the measured seconds of a no-stream run (Sunshine session from "
            f"{_local(found[0].started)})")
    return {"sunshine": None}, None


# ---------- planning ----------

def spec_version(kind: str, name: str, spec: dict) -> str:
    return "imported-" + hashlib.sha256(json.dumps([kind, name, spec], sort_keys=True).encode()).hexdigest()[:12]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def access_point(points: list[dict], t: float) -> dict:
    """The entry of site.toml's [history] access_points that was current at time t."""
    current = None
    for w in points:
        if datetime.strptime(w["from"], "%Y-%m-%d %H:%M:%S").timestamp() <= t:
            current = w
    if current is None:
        raise ImportTableError(f"site.toml [history] access_points: none known before {_local(t)}")
    return current


@dataclass
class Plan:
    """One old label as it will be written."""
    imported_from: str
    label: str
    done: bool                          # imported before: nothing is written
    run: dict
    specs: list[tuple[str, str, str, dict]]
    environment: dict
    access_point: dict
    passes: list[dict]                  # pass columns, plus frames_ms, values, proof, files
    files: list[Path]


def plan(root: Path, source: str, done: set[str]) -> tuple[list[Plan], dict[str, str]]:
    """Every run of a source as it would be written, and the files left out with why. Reads only."""
    t = load_table(root, source)
    sp = specs.load(root)
    check_table(source, t, sp)
    desktop = load_table(root, DESKTOP, specs.IMPORT_DESKTOP)
    bench = site_config.path("history", "bench", root)
    folder = bench / t["folder"]
    found = labels(folder, t["reader"])
    skipped = {}
    for label in found:
        if label in t["runs"]:
            continue
        why = next((w for pat, w in t.get("skip", {}).items() if fnmatch.fnmatch(label, pat)), None)
        if why is None:
            raise ImportTableError(f"{TABLES}/{source}.yaml: {folder / label} is neither under `runs` nor `skip`")
        skipped[label] = why
    missing = sorted(set(t["runs"]) - set(found))
    if missing:
        raise ImportTableError(f"{TABLES}/{source}.yaml: runs {', '.join(missing)} have no file in {folder}")

    scenario = sp["scenario"][t["scenario"]]
    game = scenario.data["game"]
    logs = SunshineLogs(site_config.path("stream_host", "sunshine_log", root))
    launch_logs = results = None
    if t["reader"] in LAUNCH_LOGS:
        launch_logs = MangoHudLogs(folder / "logs", LAUNCH_LOGS[t["reader"]])
    else:
        results = ResultsFolders(site_config.path("steam", "library", root) / scenario.data["results_dir"])
    code = code_state.code_state()

    suite_spec = {"description": t["description"], "folder": t["folder"], "reader": t["reader"]}
    scenario_spec = {"title": scenario.data["title"], "measured": t["measured"]}
    out = []
    for label, entry in sorted(t["runs"].items()):
        if t["reader"] == "hzd_bench":
            old = read_hzd(folder, label, launch_logs)
        elif t["reader"] == "acm_bench":
            old = read_acm(folder, label, launch_logs)
        elif t["reader"] == "cp_bench":
            old = read_cp_bench(folder, bench / t["timelines"], label, results)
        else:
            old = read_cp_stream_run(folder, label, results)
        files = list(old.files)
        config_spec = {"description": t["configs"][entry["config"]], "game": game}
        if "preset_file" in t:
            config_spec.update(preset_file=t["preset_file"], preset_sha256=_sha(root / t["preset_file"]))
        if "preset" in entry:
            preset = bench / entry["preset"]
            config_spec.update(preset=entry["preset"], preset_sha256=_sha(preset) if preset.is_file() else None)
            if preset.is_file():
                files.append(preset)
        settings = {**old.setup.get("settings", {}), **entry.get("settings", {})}
        env = {**old.setup.get("env", {}), **entry.get("env", {})}
        if settings:
            config_spec["settings"] = settings
        if env:
            config_spec["env"] = env
        if old.setup.get("wrap"):
            config_spec["wrap"] = old.setup["wrap"]
        stream_spec = t["streams"][entry["stream"]]
        versions = {
            "suite": spec_version("suite", source, suite_spec),
            "scenario": spec_version("scenario", t["scenario"], scenario_spec),
            "config": spec_version("config", entry["config"], config_spec),
            "stream": spec_version("stream", entry["stream"], stream_spec),
        }
        rows = [("suite", source, versions["suite"], suite_spec),
                ("scenario", t["scenario"], versions["scenario"], scenario_spec),
                ("config", entry["config"], versions["config"], config_spec),
                ("stream", entry["stream"], versions["stream"], stream_spec)]

        start = min(p.wall_start for p in old.passes)
        ap = access_point(site_config.value("history", "access_points", root), start)
        env_snapshot = {
            "imported": (f"{TABLES}/{DESKTOP}.yaml, {TABLES}/{source}.yaml and site.toml [history] access_points;"
                         " null: not recorded at the time"),
            "gpu": {"driver": desktop["gpu_driver"]}, "kernel": None, "mangohud": None,
            "wifi_bssid": ap["bssid"], "hardware_readings": None,
            "games": {game: {"steam_build_id": None, "proton": desktop["proton"],
                             "dlss": {"nvngx_dlss.dll": entry["dlss"]} if "dlss" in entry else None}},
        }
        busy = []
        if "other_load" in entry:
            bf = folder / entry["other_load"]
            busy = [x.strip() for x in bf.read_text().splitlines() if x.strip()]
            files.append(bf)
        invalid_by_rep = {}
        for x in entry.get("invalid", []):
            invalid_by_rep.setdefault(x["rep"], []).append(x["reason"])
        reported = {x["rep"]: {k: v for k, v in x.items() if k != "rep"} for x in entry.get("stream_reported", [])}
        unknown = sorted((set(invalid_by_rep) | set(reported)) - {p.rep for p in old.passes})
        if unknown:
            raise ImportTableError(f"{TABLES}/{source}.yaml: run {label!r} names reps {unknown} it does not have")

        passes = []
        for p in old.passes:
            invalid = list(invalid_by_rep.get(p.rep, []))
            stream_json, why = check_stream(logs, stream_spec, p.wall_start, p.wall_end)
            if why:
                invalid.append(why)
            if p.rep in reported:
                stream_json["reported"] = reported[p.rep]
            try:
                values = metrics.compute(p.frames_ms)
            except metrics.TooFewFrames as e:
                values = None
                invalid.append(f"too few frames: {e}")
            other = None
            if "other_load" in entry:
                day = time.strftime("%Y-%m-%d ", time.localtime(p.wall_start))
                seen = [b for b in busy if p.wall_start <= datetime.strptime(day + b, "%Y-%m-%d %H:%M:%S").timestamp()
                        <= p.wall_end]
                other = {"source": entry["other_load"], "seen_every_5s": seen,
                         "what": OTHER_LOAD[t["reader"]]}
            notes = dict(p.notes)
            notes["imported"] = {"source": source, "file": old.file.relative_to(folder).as_posix(),
                                 "sha256": _sha(old.file), "label": label, "run": p.rep}
            if "notes" in entry:
                notes["table_notes"] = entry["notes"]
            passes.append(dict(
                scenario=t["scenario"], scenario_version=versions["scenario"], config=entry["config"],
                config_version=versions["config"], rep=p.rep, warmup=int(p.warmup), wall_start=p.wall_start,
                wall_end=p.wall_end, hw_json=json.dumps(p.hw), stream_json=json.dumps(stream_json),
                other_load_json=json.dumps(other) if other is not None else None, status="ok",
                invalid_reason="; ".join(invalid) or None, notes_json=json.dumps(notes),
                frames_ms=p.frames_ms, values=values, proof=p.proof, files=p.files))
        run = dict(suite=source, suite_version=versions["suite"], stream=entry["stream"],
                   stream_version=versions["stream"], git_commit=code["commit"], git_dirty=code["dirty"],
                   git_diff_sha=code["diff_sha"], provenance=f"imported:{source}",
                   imported_from=f"{source}/{label}", started=_local(start),
                   ended=old.ended or _local(max(p.wall_end for p in old.passes)),
                   status="error" if old.error else "done", error=old.error)
        out.append(Plan(imported_from=run["imported_from"], label=label, done=run["imported_from"] in done, run=run,
                        specs=rows, environment=env_snapshot, access_point=ap, passes=passes, files=files))
    return out, skipped


# ---------- writing ----------

def imported(con) -> set[str]:
    """The old results imported before; none in a database from before migration step 4 (run.imported_from)."""
    if "imported_from" not in {r[1] for r in con.execute("PRAGMA table_info(run)")}:
        return set()
    return {r[0] for r in con.execute("SELECT imported_from FROM run WHERE imported_from IS NOT NULL")}


def write(con, root: Path, plans: list[Plan], bench: Path) -> list[int]:
    """Write the plans not imported before, one transaction and one run each; their run ids. A run that fails is
    rolled back with the files it wrote, and the error raised."""
    ids = []
    for pl in plans:
        if pl.done:
            continue
        written: list[Path] = []
        try:
            ids.append(_write_one(con, root, pl, bench, written))
            con.commit()
        except BaseException:
            con.rollback()
            for p in reversed(written):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            raise
    return ids


def _copy(src: Path, dest: Path, written: list[Path]) -> None:
    if dest.exists():
        raise FileExistsError(f"{dest} exists already")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dest)
    else:
        shutil.copy2(src, dest)
    written.append(dest)


def _write_one(con, root: Path, pl: Plan, bench: Path, written: list[Path]) -> int:
    for kind, name, version, spec in pl.specs:
        con.execute("INSERT OR IGNORE INTO spec_version VALUES (?,?,?,?,?)",
                    (kind, name, version, json.dumps(spec, sort_keys=True), db.now()))
    env_id = environment.store(con, pl.environment)
    r = pl.run
    run_id = con.execute(
        "INSERT INTO run (suite, suite_version, stream, stream_version, environment_id, git_commit, git_dirty,"
        " git_diff_sha, provenance, imported_from, machine, started, ended, status, error)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (r["suite"], r["suite_version"], r["stream"], r["stream_version"], env_id, r["git_commit"], r["git_dirty"],
         r["git_diff_sha"], r["provenance"], r["imported_from"], site_config.machine(root), r["started"], r["ended"],
         r["status"], r["error"])).lastrowid
    run_dir = root / "data" / "runs" / str(run_id)
    for d in (run_dir, root / "data" / "frames" / str(run_id)):
        if d.exists():
            raise FileExistsError(f"{d} exists, but no run {run_id} does: look at it before importing")
        d.mkdir(parents=True)
        written.append(d)               # a run that fails takes its folders with it
    for f in pl.files:
        _copy(f, run_dir / "imported" / f.relative_to(bench), written)
    for p in pl.passes:
        frames_path, sha = frames.write(root, run_id, p["scenario"], p["rep"], p["frames_ms"])
        written.append(root / frames_path)
        for f in p["files"]:
            _copy(f, run_dir / "imported" / f.relative_to(bench), written)
        proof_dir = run_dir / p["scenario"] / "proof"
        if p["proof"].is_dir():
            _copy(p["proof"], proof_dir / f"rep{p['rep']}" / p["proof"].name, written)
            proof = proof_dir / f"rep{p['rep']}" / p["proof"].name / "summary.json"
        else:
            proof = proof_dir / f"rep{p['rep']}{p['proof'].suffix}"
            _copy(p["proof"], proof, written)
        row = {k: v for k, v in p.items() if k not in ("frames_ms", "values", "proof", "files")}
        row.update(run_id=run_id, frames_path=frames_path, frames_sha256=sha,
                   proof_path=proof.relative_to(root).as_posix())
        cols = ", ".join(row)
        pass_id = con.execute(f"INSERT INTO pass ({cols}) VALUES ({', '.join('?' * len(row))})",
                              tuple(row.values())).lastrowid
        if p["values"] is not None:
            recompute.store(con, pass_id, p["values"])
    return run_id


# ---------- the command ----------

def describe(pl: Plan) -> list[str]:
    r = pl.run
    head = (f"{pl.imported_from}: {'already imported' if pl.done else 'new'}; "
            f"{pl.passes[0]['config']}@{pl.passes[0]['config_version']}, {r['stream']}@{r['stream_version']}; "
            f"{r['started']} to {r['ended']}, access point {pl.access_point['name']}"
            + (f"; run error: {r['error']}" if r["error"] else ""))
    out = [head]
    for p in pl.passes:
        v = p["values"]
        s = json.loads(p["stream_json"])
        if s.get("sunshine"):
            stream = f"Sunshine {s['sunshine']['encoder']} {s['sunshine']['bitrate_kbps']} kbit/s"
        elif s.get("sunshine_open"):
            stream = f"Sunshine session open from {', '.join(s['sunshine_open'])}"
        else:
            stream = s.get("sunshine_note", "no Sunshine session")
        out.append(f"  rep {p['rep']}{' warm-up' if p['warmup'] else ''}: {_local(p['wall_start'])[11:]}-"
                   f"{_local(p['wall_end'])[11:]}, {len(p['frames_ms'])} frames"
                   + (f", {v['avg']} fps avg, 1% low {v['low1']}, >20 ms {v['over20']}, max {v['max_ms']} ms"
                      if v else "") + f"; {stream}"
                   + (f"; INVALID: {p['invalid_reason']}" if p["invalid_reason"] else ""))
    return out


def run(con, root: Path, sources: list[str], dry_run: bool, log=print) -> dict:
    """Import the sources (all tables when empty); with dry_run only show what would be written. `con` may be None
    for a dry run without a database."""
    names = sources or table_names(root)
    done = imported(con) if con is not None else set()
    bench = site_config.path("history", "bench", root)
    counts = {"runs": 0, "passes": 0, "already": 0, "skipped": 0}
    plans_by_source = {}
    for name in names:                  # every source is read and checked before anything is written
        plans_by_source[name] = plan(root, name, done)
    for name, (plans, skipped) in plans_by_source.items():
        log(f"== {name}: {len(plans)} run(s), {sum(len(p.passes) for p in plans)} pass(es)"
            f"{', ' + str(len(skipped)) + ' file(s) left out' if skipped else ''}")
        for pl in plans:
            for line in describe(pl):
                log(line)
        for label, why in sorted(skipped.items()):
            log(f"  left out {label}: {why}")
        new = [p for p in plans if not p.done]
        counts["already"] += len(plans) - len(new)
        counts["skipped"] += len(skipped)
        if dry_run:
            continue
        first = new[0].run if new else None
        if first and first["git_dirty"]:
            log(f"warning: gamekit's code has uncommitted changes; these runs record commit {first['git_commit']}"
                f" + changes {first['git_diff_sha'][:12]}")
        ids = write(con, root, new, bench)
        counts["runs"] += len(ids)
        counts["passes"] += sum(len(p.passes) for p in new)
        if ids:
            log(f"{name}: imported as run(s) {ids[0]}-{ids[-1]}")
    return counts
