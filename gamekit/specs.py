"""Loading the repo's spec files, checking them (lint) and their version hashes.

Identity rules (DESIGN.md): a scenario's version is the hash of every file in its folder; a game, stream or suite
version is the hash of its name and its parsed spec, so reformatting a file changes nothing. A config's version is
the hash of its name, its parsed spec and the content of every file it names (`config_files`: its preset file and its
readout reference images), so changing such a file makes a new config version.

Schemas: each kind has one (GAME, SCENARIO, CONFIG, STREAM, SUITE), checked by a small validator ported from evalkit's
specs.py. A schema says which keys a file may have, of which type, and which are required; an unknown key is an
error, with "did you mean" when it looks like a typo. The schemas describe what gamekit reads: a new key goes into its
schema in the same change that starts reading it. Checks across files (names, references) follow the schemas in
`lint`, for the files whose schema holds.
"""
import difflib
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from PIL import Image, UnidentifiedImageError

from . import drivers, paths, vinput

FRAME_SOURCES = ("mangohud", "game_csv")
END_KINDS = ("results_file", "vram_drop", "results_screen")
SETTINGS_FORMATS = ("cyberpunk_json", "ini")
CODECS = ("H.264", "HEVC", "AV1")
# Where a `log` readout check reads (DESIGN.md, "Frame sources and metrics"): Proton's log (PROTON_LOG, which carries
# the DXVK-NVAPI and VKD3D lines), NGX's own log, or the game's own log. Finding each file is the driver's business.
LOG_SOURCES = ("proton", "ngx", "game")
READOUT_DIR = "readouts"     # a screenshot readout's reference image: readouts/<game>/<what it shows>.png
PRESET_DIR = "presets"       # a config's preset file (the game's whole settings file): presets/<game>/<what>.<ext>
SNAKE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
HISTORY_WORDS = {"new", "old", "final", "legacy", "v2", "test2", "tmp"}


class SpecError(ValueError):
    pass


# ---------- the validator ----------

def _kind(v) -> str:
    return {dict: "a mapping", list: "a list", str: "text", bool: "true/false", int: "a whole number",
            float: "a number", type(None): "empty"}.get(type(v), type(v).__name__)


class Node:
    def check(self, v, where: str, errs: list):
        raise NotImplementedError


class Str(Node):
    def __init__(self, nonempty=True, pattern: str | None = None):
        self.nonempty, self.pattern = nonempty, pattern

    def check(self, v, where, errs):
        if not isinstance(v, str):
            errs.append(f"{where}: must be text, is {_kind(v)}" + (" (quote it)" if isinstance(v, (bool, int, float)) else ""))
        elif self.nonempty and not v.strip():
            errs.append(f"{where}: must not be empty")
        elif self.pattern and not re.fullmatch(self.pattern, v):
            errs.append(f"{where}: {v!r} does not match {self.pattern}")


class Num(Node):
    def __init__(self, min=None, min_open=False, integer=False):
        self.min, self.min_open, self.integer = min, min_open, integer

    def check(self, v, where, errs):
        if isinstance(v, bool) or not isinstance(v, int if self.integer else (int, float)):
            errs.append(f"{where}: must be {'a whole number' if self.integer else 'a number'}, is {_kind(v)}")
        elif self.min is not None and (v <= self.min if self.min_open else v < self.min):
            errs.append(f"{where}: must be {'above' if self.min_open else 'at least'} {self.min}, is {v}")


def Int(min=None):
    return Num(min=min, integer=True)


class Bool(Node):
    def check(self, v, where, errs):
        if not isinstance(v, bool):
            errs.append(f"{where}: must be true or false, is {_kind(v)}")


class Enum(Node):
    def __init__(self, *values):
        self.values = values

    def check(self, v, where, errs):
        if not any(v == x and type(v) is type(x) for x in self.values):
            errs.append(f"{where}: must be one of {', '.join(map(str, self.values))}; is {v!r}")


class Null(Node):
    def check(self, v, where, errs):
        if v is not None:
            errs.append(f"{where}: must be empty, is {_kind(v)}")


class Either(Node):
    """The first alternative that accepts the value; when none does, `expected` says what was expected."""

    def __init__(self, *alts, expected: str):
        self.alts, self.expected = alts, expected

    def check(self, v, where, errs):
        for a in self.alts:
            e = []
            a.check(v, where, e)
            if not e:
                return
        errs.append(f"{where}: must be {self.expected}, is {_kind(v)}")


class List(Node):
    def __init__(self, item: Node, min=0, max=None):
        self.item, self.min, self.max = item, min, max

    def check(self, v, where, errs):
        if not isinstance(v, list):
            errs.append(f"{where}: must be a list, is {_kind(v)}")
            return
        if len(v) < self.min:
            errs.append(f"{where}: needs at least {self.min} item(s)")
        if self.max is not None and len(v) > self.max:
            errs.append(f"{where}: takes at most {self.max} item(s)")
        for i, x in enumerate(v):
            self.item.check(x, f"{where}[{i}]", errs)


def _key_text(k, where, errs) -> bool:
    if not isinstance(k, str):
        errs.append(f"{where}: key {k!r} is {_kind(k)}, not text (yaml reads on/off/yes/no and numbers as values: "
                    "quote the key)")
        return False
    return True


class Map(Node):
    """A mapping with free keys (names chosen by the file) and one schema for the values."""

    def __init__(self, value: Node, keys: Node | None = None):
        self.value, self.keys = value, keys

    def check(self, v, where, errs):
        if not isinstance(v, dict):
            errs.append(f"{where}: must be a mapping, is {_kind(v)}")
            return
        for k, x in v.items():
            if _key_text(k, where, errs):
                if self.keys:
                    self.keys.check(k, f"{where}: key {k!r}", errs)
                self.value.check(x, f"{where}.{k}", errs)


class Obj(Node):
    """A mapping with known keys. Unknown keys are errors."""

    def __init__(self, fields: dict, required=(), extra_check=None):
        self.fields, self.required, self.extra_check = fields, tuple(required), extra_check

    def check(self, v, where, errs):
        if not isinstance(v, dict):
            errs.append(f"{where}: must be a mapping, is {_kind(v)}")
            return
        for k in self.required:
            if k not in v:
                errs.append(f"{where}: missing `{k}`")
        for k, x in v.items():
            if not _key_text(k, where, errs):
                continue
            if k not in self.fields:
                near = difflib.get_close_matches(k, self.fields, n=1)
                errs.append(f"{where}: unknown key `{k}`" + (f" (did you mean `{near[0]}`?)" if near else
                                                            f"; known: {', '.join(self.fields)}"))
            else:
                self.fields[k].check(x, f"{where}.{k}", errs)
        if self.extra_check:
            self.extra_check(v, where, errs)


def run_schema(schema: Node, value, where: str) -> list[str]:
    errs: list[str] = []
    schema.check(value, where, errs)
    return errs


# ---------- the schemas ----------

GAME = Obj({
    "description": Str(),
    "steam_app_id": Int(min=1),
    "process": Str(),                       # the process name of the running game, e.g. Cyberpunk2077.exe
    "window": Str(),                        # a regular expression for the game window's title (menu driver screenshots)
    "close_processes": List(Str()),         # what is killed when a pass ends; default: process
    "settings_file": Str(),                 # relative to the Steam library
    "settings_format": Enum(*SETTINGS_FORMATS),
}, required=("description", "steam_app_id", "process", "settings_file", "settings_format"))


DRIVER_KEYS = {
    "cli": {
        "launch_args": "the flag that runs the benchmark",
        "results_dir": "where the game writes its results, in the Steam library",
        "timeout_seconds": "how long from launch to the results",
    },
    "menu": {
        "screen_size": "the screenshot size its regions and clicks are for",
        "screens": "the screens it recognises",
        "start": "the guarded steps from launch to the start of the route",
        "results_screen": "the screen that proves the route ran to its end",
        "timeout_seconds": "how long from the start of the route to its end",
    },
}


def _scenario_driver(v, where, errs):
    for k, what in DRIVER_KEYS.get(v.get("driver"), {}).items():
        if k not in v:
            errs.append(f"{where}: driver {v['driver']} needs `{k}` ({what})")


RESULTS_SCREEN_KEYS = {
    "skip_seconds": "how long after the loading the measured window starts",
    "route_seconds": "the shortest and the longest time from the loading to the results screen",
}


def _scenario_end(v, where, errs):
    """Only the cli driver reads a results file, only the menu driver sees the rest; a route that ends at its results
    screen is measured from its start."""
    end, driver = v.get("end"), v.get("driver")
    if end in END_KINDS and driver in drivers.KINDS and (end == "results_file") != (driver == "cli"):
        errs.append(f"{where}: driver {driver} cannot find the end `{end}`")
    for k, what in RESULTS_SCREEN_KEYS.items():
        if end == "results_screen" and k not in v:
            errs.append(f"{where}: end results_screen needs `{k}` ({what})")
        elif end in END_KINDS and end != "results_screen" and k in v:
            errs.append(f"{where}: `{k}` belongs to end results_screen, this is {end}")
    route, skip, want = v.get("route_seconds"), v.get("skip_seconds"), v.get("measure_seconds")
    if isinstance(route, list) and len(route) == 2 and all(type(x) in (int, float) for x in (*route, skip, want)):
        if route[0] > route[1]:
            errs.append(f"{where}.route_seconds: the shortest time comes first")
        elif skip + want > route[0]:
            errs.append(f"{where}: skip_seconds + measure_seconds is {skip + want:g} s, the route can be over after "
                        f"{route[0]:g} s")


def _scenario(v, where, errs):
    _scenario_driver(v, where, errs)
    _scenario_end(v, where, errs)


def _start_step(v, where, errs):
    """A step waits for its guard, then acts: exactly one guard and exactly one action, so no input goes unchecked."""
    if ("shows" in v) == ("gone" in v):
        errs.append(f"{where}: needs exactly one guard, `shows` (a screen shows) or `gone` (it no longer shows)")
    if ("click" in v) == ("keys" in v):
        errs.append(f"{where}: needs exactly one action, `click` or `keys`")


SCREEN = Obj({
    "region": List(Int(min=0), min=4, max=4),   # x, y, width, height in the full screenshot, pixels
    "reference": Str(),                     # the expected region as an image, in the scenario's folder
}, required=("region", "reference"))

START_STEP = Obj({
    "shows": Str(),                         # wait until this screen shows
    "gone": Str(),                          # wait until the screen of the step before no longer shows
    "timeout_seconds": Num(min=0, min_open=True),
    "settle_seconds": Num(min=0),           # wait this long after the guard holds, before acting
    "click": List(Int(min=0), min=2, max=2),    # x, y
    "keys": List(Str(), min=1),             # key names of gamekit/vinput.py
}, required=("timeout_seconds",), extra_check=_start_step)


SCENARIO = Obj({
    "id": Str(),                            # <game>.<route>, the folder's names
    "title": Str(),
    "game": Str(),
    "driver": Enum(*drivers.KINDS),
    "launch_args": List(Str()),
    "results_dir": Str(),                   # cli: relative to the Steam library
    "timeout_seconds": Num(min=0, min_open=True),
    "screen_size": Str(pattern=r"[1-9]\d*x[1-9]\d*"),
    "screens": Map(SCREEN, keys=Str(pattern=r"[a-z0-9]+(_[a-z0-9]+)*")),
    "start": List(START_STEP, min=1),
    "results_screen": Str(),
    "frames": Enum(*FRAME_SOURCES),
    "end": Enum(*END_KINDS),
    "measure_seconds": Num(min=0, min_open=True),
    "skip_seconds": Num(min=0),             # end results_screen: from the end of the loading to the measured window
    "route_seconds": List(Num(min=0, min_open=True), min=2, max=2),   # end results_screen: shortest, longest route
    "known_hitches": List(Str()),
}, required=("title", "game", "driver", "frames", "end", "measure_seconds"), extra_check=_scenario)

READOUT_KEYS = {"log": ("log", "pattern"), "screenshot": ("region", "reference")}


def _readout_type(v, where, errs):
    """A log check names its log and a regular expression; a screenshot check a region and a reference image."""
    kind = v.get("type")
    if kind not in READOUT_KEYS:
        return
    for k in READOUT_KEYS[kind]:
        if k not in v:
            errs.append(f"{where}: a {kind} check needs `{k}`")
    for other, keys in READOUT_KEYS.items():
        for k in keys:
            if other != kind and k in v:
                errs.append(f"{where}: `{k}` belongs to a {other} check, this is a {kind} check")
    if isinstance(v.get("pattern"), str):
        try:
            re.compile(v["pattern"])
        except re.error as e:
            errs.append(f"{where}.pattern: not a regular expression ({e})")
    region = v.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(x, int) for x in region):
        if region[2] < 1 or region[3] < 1:
            errs.append(f"{where}.region: width and height must be at least 1")


READOUT = Obj({
    "what": Str(),                          # what the check proves, for a person: "DLSS runs preset J at 1485x928"
    "type": Enum(*READOUT_KEYS),
    "log": Enum(*LOG_SOURCES),
    "pattern": Str(),                       # a regular expression; one matching line in the log passes the check
    "region": List(Int(min=0), min=4, max=4),   # x, y, width, height in the full screenshot, pixels
    "reference": Str(),                     # the expected region as an image: readouts/<game>/<what>.png
}, required=("what", "type"), extra_check=_readout_type)

CONFIG = Obj({
    "description": Str(),
    "game": Str(),
    "preset_file": Str(),                   # presets/<game>/<what>.json: the game's settings file, whole
    "settings": Map(Either(Str(nonempty=False), Num(), Bool(), expected="text, a number or true/false")),
    "env": Map(Str(nonempty=False), keys=Str(pattern=r"[A-Za-z_][A-Za-z0-9_]*")),
    "readout": List(READOUT),
}, required=("description", "game"))

STREAM_PICTURE = ("resolution", "fps", "bitrate_kbps", "codec")


def _stream_client(v, where, errs):
    if "client" not in v:
        return
    if v["client"] is None:
        for k in STREAM_PICTURE + ("options",):
            if k in v:
                errs.append(f"{where}: `{k}` needs a client (client is empty: no stream)")
    else:
        for k in STREAM_PICTURE:
            if k not in v:
                errs.append(f"{where}: missing `{k}`")


STREAM = Obj({
    "description": Str(),
    "client": Either(Null(), Str(), expected="a client's name, or empty for no stream"),
    "resolution": Str(pattern=r"[1-9]\d*x[1-9]\d*"),
    "fps": Int(min=1),
    "bitrate_kbps": Int(min=1),
    "codec": Enum(*CODECS),
    "options": List(Str()),                 # extra Moonlight command-line options
}, required=("description", "client"), extra_check=_stream_client)

SUITE = Obj({
    "description": Str(),
    "scenarios": List(Obj({
        "id": Str(),
        "warmup": Int(min=0),
        "reps": Int(min=1),
    }, required=("id", "reps")), min=1),
}, required=("description", "scenarios"))

SCHEMAS = {"game": GAME, "scenario": SCENARIO, "config": CONFIG, "stream": STREAM, "suite": SUITE}

# The tables of `gamekit import-history` (gamekit/history.py): imports/<source>.yaml says what an old source's files
# cannot (under which config and stream profile each old label goes, what the notes of the time say about it, which
# files are left out and why); imports/desktop.yaml says what the desktop ran on before gamekit recorded it.
IMPORT_READERS = ("hzd_bench", "acm_bench", "cp_bench", "cp_stream_run")

STREAM_REPORT = Obj({                       # what the client's own log of the time says about one pass's stream
    "rep": Int(min=0),
    "source": Str(),                        # the file it was read from
    "lost_pct": Num(min=0),                 # Moonlight: frames dropped by the network
    "latency_ms": Num(min=0),               # Moonlight: average network latency
    "latency_variance_ms": Num(min=0),
    "ping_loss_pct": Num(min=0),            # the client's ping to the desktop during the stream
    "ping_rtt_avg_ms": Num(min=0),
    "note": Str(),
}, required=("rep", "source"))

IMPORT_STREAM = Obj({                       # a stream profile as the old notes record it: what is not known is left out
    "description": Str(),
    "client": Either(Null(), Str(), expected="a client's name, or empty for no stream"),
    "resolution": Str(pattern=r"[1-9]\d*x[1-9]\d*"),
    "fps": Int(min=1),
    "bitrate_kbps": Int(min=1),
    "codec": Enum(*CODECS),
    "options": List(Str()),
    "opened_by": Str(),                     # how the stream was opened, in words (a script, Moonlight by hand)
}, required=("description", "client"))

IMPORT_RUN = Obj({
    "config": Str(),                        # a config of configs/, or <game>-imported-<setup>, under `configs`
    "stream": Str(),                        # a stream profile under the table's `streams`
    "dlss": Str(),                          # the version of the game's nvngx_dlss.dll for this run
    "preset": Str(),                        # cp_stream_run: the settings file the run used, under [history] bench
    "settings": Map(Either(Str(nonempty=False), Num(), Bool(), expected="text, a number or true/false")),
    "env": Map(Str(nonempty=False), keys=Str(pattern=r"[A-Za-z_][A-Za-z0-9_]*")),
    "other_load": Str(),                    # a file of the source folder: times other work was seen, one per line
    "notes": Str(),                         # what the notes of the time say about the run, for a person
    "invalid": List(Obj({"rep": Int(min=0), "reason": Str()}, required=("rep", "reason"))),
    "stream_reported": List(STREAM_REPORT),
}, required=("config", "stream"))

IMPORT_TABLE = Obj({
    "description": Str(),
    "reader": Enum(*IMPORT_READERS),
    "folder": Str(),                        # the source folder, under [history] bench
    "timelines": Str(),                     # cp_bench: the folder of its passes' hardware timelines (cpb-<label>-<i>.json)
    "scenario": Str(),                      # the scenario its passes are passes of
    "measured": Str(),                      # what the old script measured, in words
    "preset_file": Str(),                   # hzd_bench, acm_bench, cp_bench: the preset in presets/ every launch started from
    "configs": Map(Str()),                  # name: description, for each config the runs name
    "streams": Map(IMPORT_STREAM),          # name: profile, for each stream profile the runs name
    "runs": Map(IMPORT_RUN),                # old label: where it goes
    "skip": Map(Str()),                     # old label or glob: why it is left out
}, required=("description", "reader", "folder", "scenario", "measured", "configs", "streams", "runs"))

IMPORT_DESKTOP = Obj({
    "description": Str(),
    "gpu_driver": Str(),
    "proton": Str(),                        # the Proton version both games ran on
}, required=("description", "gpu_driver", "proton"))   # the access points are this machine's: site.toml [history]


# ---------- site.toml: this machine's values (read by gamekit/site_config.py) ----------

ACCESS_POINT = Obj({                        # an access point [machine] wifi_interface was associated with
    "from": Str(pattern=r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"),   # it holds from this time until the next entry's
    "bssid": Str(pattern=r"([0-9a-f]{2}:){5}[0-9a-f]{2}"),
    "name": Str(),
}, required=("from", "bssid", "name"))


def _site_hold(v, where, errs):
    hold = v.get("machine", {}).get("hold") if isinstance(v.get("machine"), dict) else None
    if hold == "desk" and "gaming_hold" not in v:
        errs.append(f"{where}: [machine] hold = \"desk\" needs a [gaming_hold] section")
    elif hold == "none" and "gaming_hold" in v:
        errs.append(f"{where}: [gaming_hold] is set but [machine] hold is \"none\": set hold = \"desk\" or remove it")


SITE = Obj({
    "machine": Obj({
        "name": Str(pattern=KEBAB.pattern),     # recorded with every run: desktop, legion-5pro
        "hold": Enum("desk", "none"),           # desk: `desk on --gaming` must hold evalkit's queue; none: no one shares the GPU
        "cpu_chip": Str(),                      # the hwmon chip of the CPU package temperature (coretemp, k10temp)
        "cool_to_c": Num(min=0),                # the GPU temperature a pass starts at (it waits at most runner.COOL_MAX_SECONDS)
        "wifi_interface": Str(),                # optional: its access point is captured per run
        "session_env": Str(),                   # optional: a script that exports the desktop session's DISPLAY and
                                                # XAUTHORITY, for a run started over ssh; without it, this process's own
    }, required=("name", "hold", "cpu_chip", "cool_to_c")),
    "steam": Obj({"library": Str(), "console_log": Str()}, required=("library", "console_log")),
    "launch_env_files": Map(Str(), keys=Str(pattern=SNAKE.pattern)),   # game: the env file its launch option sources
    "gaming_hold": Obj({
        "desk": Str(),                          # `gamekit queue work` calls it to take and release the hold
        "desk_state_dir": Str(),                # desk writes `on` here when `desk on --gaming` is done
        "evalkit": Str(),                       # evalkit's command: `evalkit queue list --json` shows desk's hold
    }, required=("desk", "desk_state_dir", "evalkit")),
    "stream_host": Obj({
        "sunshine_address": Str(),              # the address a client's Moonlight connects to
        "sunshine_log": Str(),                  # Sunshine's account of each stream session
        "clients": List(Str(pattern=KEBAB.pattern), min=1),   # the stream profiles' `client` names it serves
    }, required=("sunshine_address", "sunshine_log", "clients")),
    "stream_client": Obj({
        "name": Str(pattern=KEBAB.pattern),     # the stream profiles' `client` name of this machine
        "desktop_ssh": Str(),                   # the ssh host (an alias in ~/.ssh/config) of the stream host
        "desktop_checkout": Str(),              # gamekit's checkout there, where the SSH calls run
        "moonlight": Str(),                     # the command that runs Moonlight as an X11 program
        "moonlight_settings": Str(),            # its settings file, copied for each stream (never written)
        "moonlight_version": Str(),             # a command whose output is stored with each stream pass
        "xwayland_display": Str(pattern=r":\d+"),   # the invisible screen's own X display
        "wifi_interface": Str(),                # its access point is stored with each stream pass
    }, required=("name", "desktop_ssh", "desktop_checkout", "moonlight", "moonlight_settings", "moonlight_version",
                 "xwayland_display", "wifi_interface")),
    "dashboard": Obj({"port": Int(min=1)}, required=("port",)),        # `gamekit dashboard` on 127.0.0.1
    "history": Obj({                            # the results of the scripts before gamekit (`gamekit import-history`)
        "bench": Str(),                         # the folders imports/<source>.yaml names are under it
        "access_points": List(ACCESS_POINT, min=1),
    }, required=("bench", "access_points")),
}, required=("machine", "steam", "dashboard"), extra_check=_site_hold)


# ---------- loading and versions ----------

@dataclass
class Spec:
    kind: str
    name: str
    path: Path
    data: dict
    version: str
    files: dict = field(default_factory=dict)   # config: {path relative to the repo: sha256, None when missing}


def _hash(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]


def _folder_hash(folder: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def _yaml(p: Path):
    try:
        d = yaml.safe_load(p.read_text())
    except yaml.YAMLError as e:
        raise SpecError(f"{p}: not valid yaml ({e})") from e
    if not isinstance(d, dict):
        raise SpecError(f"{p}: not a mapping")
    return d


def config_files(data: dict) -> list[tuple[str, str]]:
    """[(path relative to the repo, the folder it must be in)] of the files a config names, as written; for its
    version and for lint. Values that are not text are left to the schema."""
    out = []
    if isinstance(data.get("preset_file"), str):
        out.append((data["preset_file"], PRESET_DIR))
    for check in data.get("readout") or []:
        if isinstance(check, dict) and isinstance(check.get("reference"), str):
            out.append((check["reference"], READOUT_DIR))
    return out


def _inside(root: Path, rel: str) -> Path | None:
    """root/rel when rel is a relative path that stays inside root, else None."""
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return None
    return root / p


def _file_hashes(root: Path, data: dict) -> dict:
    out = {}
    for rel, _ in config_files(data):
        p = _inside(root, rel)
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p is not None and p.is_file() else None
    return out


def load(root: Path | None = None) -> dict[str, dict[str, Spec]]:
    root = root or paths.root()
    out = {k: {} for k in SCHEMAS}
    for kind, folder in (("game", "games"), ("stream", "streams"), ("suite", "suites")):
        for p in sorted((root / folder).glob("*.yaml")):
            d = _yaml(p)
            out[kind][p.stem] = Spec(kind, p.stem, p, d, _hash(p.stem, d))
    for p in sorted((root / "configs").glob("*.yaml")):
        d = _yaml(p)
        files = _file_hashes(root, d)
        out["config"][p.stem] = Spec("config", p.stem, p, d, _hash(p.stem, d, files), files)
    for p in sorted((root / "scenarios").glob("*/*/scenario.yaml")):
        d = _yaml(p)
        name = d.get("id") if isinstance(d.get("id"), str) else f"{p.parent.parent.name}.{p.parent.name}"
        out["scenario"][name] = Spec("scenario", name, p, d, _folder_hash(p.parent))
    return out


# ---------- lint ----------

def lint(specs: dict[str, dict[str, Spec]], root: Path | None = None) -> list[str]:
    """Every problem found, as text for a person. Empty means clean. First each file against its kind's schema, then
    the checks across files, for the files whose schema holds."""
    root = root or paths.root()
    err = []
    valid = {}
    for kind, group in specs.items():
        valid[kind] = {}
        for name, s in group.items():
            problems = run_schema(SCHEMAS[kind], s.data, f"{kind} {name}")
            err += problems
            if not problems:
                valid[kind][name] = s
    games, scen, confs, streams, suites = (valid[k] for k in ("game", "scenario", "config", "stream", "suite"))

    def words(name):
        return set(re.split(r"[-_.]", name))

    for g in games.values():
        if not SNAKE.match(g.name):
            err.append(f"game {g.name}: name must be snake_case")
    for s in scen.values():
        game, route = s.path.parent.parent.name, s.path.parent.name
        if s.name != f"{game}.{route}":
            err.append(f"scenario {s.name}: id must be '{game}.{route}' (its folder)")
        if not SNAKE.match(route):
            err.append(f"scenario {s.name}: route must be snake_case")
        if s.data["game"] != game or game not in specs["game"]:
            err.append(f"scenario {s.name}: game must be '{game}' and exist in games/")
        if s.data["driver"] == "menu":
            err += [f"scenario {s.name}: {x}" for x in _menu_problems(s, games.get(s.data["game"]))]
    for c in confs.values():
        if not KEBAB.match(c.name):
            err.append(f"config {c.name}: name must be kebab-case")
        g = c.data["game"]
        if g not in specs["game"]:
            err.append(f"config {c.name}: game '{g}' is not in games/")
        elif not c.name.startswith(g.replace("_", "-") + "-"):
            err.append(f"config {c.name}: name must start with '{g.replace('_', '-')}-'")
        for rel, folder in config_files(c.data):
            p = _inside(root, rel)
            if p is None or Path(rel).parts[0] != folder:
                err.append(f"config {c.name}: {rel} must be a path inside the repo's {folder}/ folder")
            elif not p.is_file():
                err.append(f"config {c.name}: {rel} does not exist")
        preset = c.data.get("preset_file")
        if preset and g in games and games[g].data["settings_format"] == "cyberpunk_json":
            p = _inside(root, preset)
            if p is not None and p.is_file():
                try:
                    json.loads(p.read_text())
                except ValueError as e:
                    err.append(f"config {c.name}: {preset} is not JSON ({e})")
    for t in streams.values():
        if not KEBAB.match(t.name):
            err.append(f"stream {t.name}: name must be kebab-case")
        if t.data["client"] is not None and not KEBAB.match(t.data["client"]):
            err.append(f"stream {t.name}: client '{t.data['client']}' must be kebab-case")
    for u in suites.values():
        if not KEBAB.match(u.name):
            err.append(f"suite {u.name}: name must be kebab-case")
        ids = [item["id"] for item in u.data["scenarios"]]
        for i in ids:
            if i not in specs["scenario"]:
                err.append(f"suite {u.name}: unknown scenario {i}")
        for i in sorted({i for i in ids if ids.count(i) > 1}):
            err.append(f"suite {u.name}: lists {i} more than once")
    listed = {i.get("id") for u in specs["suite"].values() for i in u.data.get("scenarios") or [] if isinstance(i, dict)}
    for s in specs["scenario"]:
        if s not in listed:
            err.append(f"scenario {s}: no suite lists it")
    for kind, group in specs.items():
        for name in group:
            if words(name) & HISTORY_WORDS:
                err.append(f"{kind} {name}: name a history word ({', '.join(sorted(words(name) & HISTORY_WORDS))})")
    return err


def _menu_problems(s: Spec, game: Spec | None) -> list[str]:
    """A menu scenario's screens are files in its folder of their region's size, inside the screen; every step and
    the results screen name a known screen; a `gone` guard follows a step that waited for that screen."""
    d, err = s.data, []
    if game is not None and "window" not in game.data:
        err.append(f"its game {game.name} needs `window` (the window title, for screenshots)")
    width, height = map(int, d["screen_size"].split("x"))
    for name, sc in d["screens"].items():
        x, y, w, h = sc["region"]
        if w < 1 or h < 1 or x + w > width or y + h > height:
            err.append(f"screen {name}: region {sc['region']} is not inside {d['screen_size']}")
        p = _inside(s.path.parent, sc["reference"])
        if p is None:
            err.append(f"screen {name}: {sc['reference']} must be a path inside the scenario's folder")
        elif not p.is_file():
            err.append(f"screen {name}: {sc['reference']} does not exist")
        else:
            try:
                with Image.open(p) as im:
                    size = im.size
            except UnidentifiedImageError:
                err.append(f"screen {name}: {sc['reference']} is not an image")
            else:
                if size != (w, h):
                    err.append(f"screen {name}: {sc['reference']} is {size[0]}x{size[1]}, its region {w}x{h}")
    named = [("results_screen", d["results_screen"])]
    for i, step in enumerate(d["start"]):
        where = f"start[{i}]"
        named += [(f"{where}.{k}", step[k]) for k in ("shows", "gone") if k in step]
        if "gone" in step and (i == 0 or d["start"][i - 1].get("shows") != step["gone"]):
            err.append(f"{where}: `gone: {step['gone']}` must follow a step `shows: {step['gone']}`")
        if "click" in step and not (step["click"][0] < width and step["click"][1] < height):
            err.append(f"{where}: click {step['click']} is not inside {d['screen_size']}")
        for k in step.get("keys", []):
            if k not in vinput.KEYS:
                err.append(f"{where}: unknown key '{k}'")
    for where, name in named:
        if name not in d["screens"]:
            err.append(f"{where}: no screen '{name}' in `screens`")
    return err


def require_clean(specs: dict[str, dict[str, Spec]], root: Path | None = None):
    """SpecError listing every problem lint finds; nothing when the specs are clean."""
    problems = lint(specs, root)
    if problems:
        raise SpecError(f"{len(problems)} problem(s) in the specs (gamekit lint):\n  " + "\n  ".join(problems))


def plan(specs, suite: str, configs: list[str], stream: str) -> list[dict]:
    """The passes a run would make, in order: one config per game, chosen from `configs`. The specs must lint clean."""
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
