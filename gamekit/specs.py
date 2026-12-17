"""Loading the repo's spec files, checking them (lint) and their version hashes.

Identity rules (DESIGN.md): a scenario's version is the hash of every file in its folder; a game, config, stream or
suite version is the hash of its name and its parsed spec, so reformatting a file changes nothing.
"""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import drivers, paths

FRAME_SOURCES = ("mangohud", "game_csv")
END_KINDS = ("results_file", "vram_drop")
SNAKE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
HISTORY_WORDS = {"new", "old", "final", "legacy", "v2", "test2", "tmp"}


class SpecError(ValueError):
    pass


@dataclass
class Spec:
    kind: str
    name: str
    path: Path
    data: dict
    version: str


def _hash(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]


def _folder_hash(folder: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def _yaml(p: Path) -> dict:
    d = yaml.safe_load(p.read_text())
    if not isinstance(d, dict):
        raise SpecError(f"{p}: not a mapping")
    return d


def _settings_copy_hash(p: Path, d: dict) -> str | None:
    """A config's `settings_copy` (a file next to it) is part of its version; a missing file is a lint problem."""
    f = p.parent / d["settings_copy"] if d.get("settings_copy") else None
    return hashlib.sha256(f.read_bytes()).hexdigest() if f and f.is_file() else None


def load(root: Path | None = None) -> dict[str, dict[str, Spec]]:
    root = root or paths.root()
    out = {k: {} for k in ("game", "scenario", "config", "stream", "suite")}
    for kind, folder in (("game", "games"), ("config", "configs"), ("stream", "streams"), ("suite", "suites")):
        for p in sorted((root / folder).glob("*.yaml")):
            d = _yaml(p)
            out[kind][p.stem] = Spec(kind, p.stem, p, d, _hash(p.stem, d, _settings_copy_hash(p, d)))
    for p in sorted((root / "scenarios").glob("*/*/scenario.yaml")):
        d = _yaml(p)
        name = d.get("id") or f"{p.parent.parent.name}.{p.parent.name}"
        out["scenario"][name] = Spec("scenario", name, p, d, _folder_hash(p.parent))
    return out


def lint(specs: dict[str, dict[str, Spec]]) -> list[str]:
    """Every problem found, as text for a person. Empty means clean."""
    err = []
    games, scen, confs, streams, suites = (specs[k] for k in ("game", "scenario", "config", "stream", "suite"))

    def words(name):
        return set(re.split(r"[-_.]", name))

    for g in games.values():
        if not SNAKE.match(g.name):
            err.append(f"game {g.name}: name must be snake_case")
        for key in ("description", "steam_app_id", "process", "settings_file", "settings_format"):
            if key not in g.data:
                err.append(f"game {g.name}: missing {key}")
    for s in scen.values():
        game, route = s.path.parent.parent.name, s.path.parent.name
        if s.name != f"{game}.{route}":
            err.append(f"scenario {s.name}: id must be '{game}.{route}' (its folder)")
        if not SNAKE.match(route):
            err.append(f"scenario {s.name}: route must be snake_case")
        if s.data.get("game") != game or game not in games:
            err.append(f"scenario {s.name}: game must be '{game}' and exist in games/")
        if not s.data.get("title"):
            err.append(f"scenario {s.name}: missing title")
        if s.data.get("driver") not in drivers.KINDS:
            err.append(f"scenario {s.name}: driver must be one of {drivers.KINDS}")
        if s.data.get("frames") not in FRAME_SOURCES:
            err.append(f"scenario {s.name}: frames must be one of {FRAME_SOURCES}")
        if s.data.get("end") not in END_KINDS:
            err.append(f"scenario {s.name}: end must be one of {END_KINDS}")
        if not isinstance(s.data.get("measure_seconds"), (int, float)):
            err.append(f"scenario {s.name}: measure_seconds must be a number")
        if s.data.get("driver") == "cli":
            if not isinstance(s.data.get("launch_args"), list):
                err.append(f"scenario {s.name}: a cli scenario needs launch_args (a list)")
            if not s.data.get("results_dir"):
                err.append(f"scenario {s.name}: a cli scenario needs results_dir (in the Steam library)")
            if not isinstance(s.data.get("timeout_seconds"), (int, float)):
                err.append(f"scenario {s.name}: a cli scenario needs timeout_seconds")
    for c in confs.values():
        if not KEBAB.match(c.name):
            err.append(f"config {c.name}: name must be kebab-case")
        g = c.data.get("game")
        if g not in games:
            err.append(f"config {c.name}: game '{g}' is not in games/")
        elif not c.name.startswith(g.replace("_", "-") + "-"):
            err.append(f"config {c.name}: name must start with '{g.replace('_', '-')}-'")
        if not c.data.get("description"):
            err.append(f"config {c.name}: missing description")
        if not isinstance(c.data.get("env", {}), dict):
            err.append(f"config {c.name}: env must be a mapping")
        if c.data.get("settings_copy") and not (c.path.parent / c.data["settings_copy"]).is_file():
            err.append(f"config {c.name}: settings_copy {c.data['settings_copy']} is not in configs/")
    for t in streams.values():
        if not KEBAB.match(t.name):
            err.append(f"stream {t.name}: name must be kebab-case")
        if not t.data.get("description"):
            err.append(f"stream {t.name}: missing description")
        if "client" not in t.data:
            err.append(f"stream {t.name}: missing client (null for no stream)")
        elif t.data["client"] is not None:
            for key in ("resolution", "fps", "bitrate_kbps", "codec"):
                if key not in t.data:
                    err.append(f"stream {t.name}: missing {key}")
    for u in suites.values():
        if not KEBAB.match(u.name):
            err.append(f"suite {u.name}: name must be kebab-case")
        if not u.data.get("description"):
            err.append(f"suite {u.name}: missing description")
        for item in u.data.get("scenarios") or []:
            if item.get("id") not in scen:
                err.append(f"suite {u.name}: unknown scenario {item.get('id')}")
            if not isinstance(item.get("reps"), int) or item["reps"] < 1:
                err.append(f"suite {u.name}: {item.get('id')} needs reps >= 1")
        if not u.data.get("scenarios"):
            err.append(f"suite {u.name}: lists no scenarios")
    listed = {i.get("id") for u in suites.values() for i in u.data.get("scenarios") or []}
    for s in scen:
        if s not in listed:
            err.append(f"scenario {s}: no suite lists it")
    for kind, group in specs.items():
        for name in group:
            if words(name) & HISTORY_WORDS:
                err.append(f"{kind} {name}: name a history word ({', '.join(sorted(words(name) & HISTORY_WORDS))})")
    return err


def plan(specs, suite: str, configs: list[str], stream: str) -> list[dict]:
    """The passes a run would make, in order: one config per game, chosen from `configs`."""
    try:
        su, st = specs["suite"][suite], specs["stream"][stream]
        cs = [specs["config"][c] for c in configs]
    except KeyError as e:
        raise SpecError(f"unknown name {e}") from e
    by_game = {}
    for c in cs:
        if c.data["game"] in by_game:
            raise SpecError(f"two configs for {c.data['game']}: {by_game[c.data['game']].name}, {c.name}")
        by_game[c.data["game"]] = c
    out = []
    for item in su.data["scenarios"]:
        sc = specs["scenario"][item["id"]]
        c = by_game.get(sc.data["game"])
        if c is None:
            raise SpecError(f"no config given for {sc.data['game']} (scenario {sc.name})")
        for rep in range(item.get("warmup", 0) + item["reps"]):
            out.append(dict(scenario=sc.name, scenario_version=sc.version, config=c.name, config_version=c.version,
                            stream=st.name, stream_version=st.version, rep=rep, warmup=rep < item.get("warmup", 0)))
    return out
