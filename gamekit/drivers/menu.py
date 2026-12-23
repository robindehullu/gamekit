"""The `menu` driver: the game has no launch flag for its benchmark, so the driver steers its menus with injected
input (Horizon Zero Dawn: Main menu > Settings > Graphics > X; Assassin's Creed Mirage: title screen > Main menu >
Benchmark > Yes), ported from `~/bench/bin/hzd-bench.py` and `~/bench/bin/acm-bench.py`.

Every input waits for its guard first: a screen that shows (a region of the screenshot matches a reference image in
the scenario's folder) or the screen of the step before that is gone. The main menu also holds Continue and New Game,
so no click can happen anywhere a screen check did not put it.

One pass, one launch:
1. Refuse if Steam says the game already runs: it may be someone's game in progress, and is never touched.
2. Back up the game's settings file and its launch env file into the run folder. Write the config's settings
   (`gamekit/game_settings.py`) and the launch env: the config's `env` plus MangoHud logging into the run folder
   (`gamekit/launch_env.py`).
3. Launch through Steam and play the scenario's `start` steps. When the first screen shows, the MangoHud log must
   exist: without it the launch did not read the env file, and no input is sent. A game that opens in a window of
   another size and stays there is closed and launched once more: Mirage sometimes stays at 1280x720 with 2560x1600 in
   its settings. No input was sent and nothing measured by then; the pass notes it (`relaunched`).
4. The route's end, within the scenario's `timeout_seconds`, is what the scenario's `end` says:
   - `vram_drop`: VRAM falls back to menu level (more than VRAM_DROP_MIB below its peak, after MIN_ROUTE_SECONDS). Then
     the results screen must show.
   - `results_screen`: the results screen shows. No screenshot is taken before the longest route could be over, so
     none is taken while the frames are measured.
   The screenshot of the results screen is the proof.
5. Close the game: launched from the main menu with no save loaded, there is no game in progress to lose. Put the
   env file back, and the settings once Steam logs the game removed (a running game can still write its file).
6. The measured window is cut from the MangoHud log, which must cover all of it:
   - `vram_drop`: the route ends at the teardown frame, the longest frame within END_SEARCH of the VRAM drop. The window
     is the scenario's `measure_seconds` before it.
   - `results_screen`: the results screen leaves no mark in the log, so the window is counted from the start of the
     route: of the frames over LOADING_FRAME_MS within LOADING_SEARCH_SECONDS of the last input, the last one from
     which the results took the scenario's `route_seconds` ends the loading. A later one that is shorter is a slow
     frame of the route itself; one as long could be the loading's end on a route cut short, so the pass fails. The
     window is `measure_seconds` long and starts `skip_seconds` after the loading.

MangoHud writes the log in blocks of about 64 KB (19 s at 60 fps), so its last line is usually old. The log's clock is
set against the wall clock just after a block was written, when its last line is new; that block also holds the end of
the route (_settled_rows).
"""
import shutil
import subprocess
from pathlib import Path

from .. import game_settings, launch_env, paths, screen, site_config, steam, vinput
from ..collectors import mangohud
from . import Pass, PassFailed

POLL_SECONDS = 1.5            # between screenshots while a guard waits
ROUTE_POLL_SECONDS = 1.0      # between VRAM readings during the route
MIN_ROUTE_SECONDS = 120       # no VRAM drop counts before this: loading the route moves VRAM too
VRAM_DROP_MIB = 3000          # the drop from the route's peak that ends it (Horizon: about 7 GB)
AFTER_DROP_SECONDS = 3.0      # the results screen fades in
RESULTS_SECONDS = 30.0        # how long the results screen may take to show
END_SEARCH = (-12.0, 4.0)     # seconds around the VRAM drop where the teardown frame is looked for
LOADING_FRAME_MS = 60.0       # a frame this long after the last input belongs to the loading screen
LOADING_SEARCH_SECONDS = 30.0 # how long after the last input the loading is looked for
ROUTE_LOOK_SECONDS = 1.0      # looks for the results screen are this far apart: a route can measure that much shorter
LOG_POLL_SECONDS = 0.1        # between looks at the log's size: how far off the log's clock can be
LOG_GROW_SECONDS = 60.0       # how long MangoHud may take to write its next block
WRONG_SIZE_SECONDS = 30.0     # how long a window of another size may show (a splash screen) before the pass stops


class EnvNotApplied(PassFailed):
    pass


class ScreenTimeout(PassFailed):
    pass


class WrongWindowSize(PassFailed):
    """The game window is not the scenario's screen_size: its regions and clicks would land on other spots."""


class GameDied(PassFailed):
    pass


class NoEnd(PassFailed):
    pass


class BenchmarkNotProven(PassFailed):
    pass


class MenuDesktop(steam.Desktop):
    """The real desktop, plus what the menu driver needs: screenshots of the game window, injected input and the GPU's
    memory. Input devices are made on the first input and removed by close_input."""

    def __init__(self, window: str, screen_size: str):
        self.window = window
        self.width, self.height = map(int, screen_size.split("x"))
        self.env = screen.session_env()
        self.input = None

    def screenshot(self):
        """The game window, or None while there is none (still launching, or gone)."""
        try:
            return screen.grab(self.window, self.env)
        except (screen.NoWindow, subprocess.CalledProcessError):
            return None

    def click(self, x: int, y: int) -> None:
        self._input().click(x, y)

    def keys(self, names: list[str]) -> None:
        self._input().keys(names)

    def vram_mib(self) -> int:
        from hardware_readings import readings
        return readings.gpu_memory_used(timeout=5)[0]     # the first NVIDIA GPU: the one a game renders on

    def close_input(self) -> None:
        if self.input is not None:
            self.input.close()
            self.input = None

    def _input(self):
        if self.input is None:
            self.input = vinput.Input(self.width, self.height)
        return self.input


def play(scenario: dict, game: dict, config: dict, run_dir: Path, rep: int, desktop=None,
         library: Path | None = None, root: Path | None = None, env_file: Path | None = None) -> Pass:
    root = root or paths.root()
    library = library or site_config.path("steam", "library")
    env_file = env_file or site_config.path("launch_env_files", scenario["game"])
    desktop = desktop or MenuDesktop(game["window"], scenario["screen_size"])
    folder = root / "scenarios" / scenario["game"] / scenario["id"].split(".", 1)[1]
    refs = {name: screen.load_reference(folder / s["reference"]) for name, s in scenario["screens"].items()}
    app = int(game["steam_app_id"])
    steam.refuse_if_running(desktop, app)

    settings = library / game["settings_file"]
    settings_backup = run_dir / f"settings-before-rep{rep}{settings.suffix}"
    env_backup = run_dir / f"launch-env-before-rep{rep}.sh"
    log_dir = run_dir / f"mangohud-rep{rep}"
    shutil.copy2(settings, settings_backup)
    variables = launch_env.merge(config.get("env") or {},
                                 launch_env.mangohud(run_dir / f"mangohud-rep{rep}.conf", log_dir))
    proof = run_dir / "proof" / f"rep{rep}-results.png"

    def close() -> None:
        steam.close(desktop, app, game.get("close_processes", [game["process"]]))

    try:
        launch_env.write(env_file, variables, env_backup, f"pass {rep} of {scenario['id']}")
        game_settings.write(game["settings_format"], config, root, settings)
        try:
            relaunched = _launch(desktop, app, scenario, refs, log_dir, run_dir, rep, close)
            route_start = _start(desktop, scenario, refs, log_dir, run_dir, rep)
            if scenario["end"] == "vram_drop":
                ended, peak = _wait_for_drop(desktop, app, route_start, float(scenario["timeout_seconds"]))
                desktop.sleep(AFTER_DROP_SECONDS)
                shot = _wait_for(desktop, scenario, refs, scenario["results_screen"], RESULTS_SECONDS, run_dir, rep)
            else:
                ended, shot = _wait_for_results(desktop, app, scenario, refs, route_start, run_dir, rep)
            proof.parent.mkdir(parents=True, exist_ok=True)
            shot.save(proof)
            log = _mangohud_log(log_dir)
            rows, log_to_wall = _settled_rows(desktop, log)
        finally:
            desktop.close_input()
            close()
            shutil.copyfile(settings_backup, settings)
    finally:
        launch_env.restore(env_file, env_backup)

    want = float(scenario["measure_seconds"])
    if scenario["end"] == "vram_drop":
        end, end_ms = _route_end(rows, ended - log_to_wall)
        start = end - want
        marks = dict(end_marker_ms=round(end_ms, 1), vram_peak_mib=peak)
    else:
        loaded, route = _loading_end(rows, route_start - log_to_wall, ended - log_to_wall, scenario["route_seconds"])
        start = loaded + float(scenario["skip_seconds"])
        end = start + want
        marks = dict(loading_seconds=round(loaded + log_to_wall - route_start, 1), route_seconds=round(route, 1))
    if relaunched:
        marks["relaunched"] = relaunched
    if rows[0][0] > start:
        raise BenchmarkNotProven(f"{log.name}: the log starts {end - rows[0][0]:.0f} s before the window's end, "
                                 f"the window is {want:.0f} s")
    frames = [ft for e, ft in rows if start <= e < end]
    return Pass(
        frames_ms=frames, proof=proof, wall_start=start + log_to_wall, wall_end=end + log_to_wall,
        notes=dict(mangohud_log=str(log.relative_to(run_dir)), **marks,
                   start_to_window_seconds=round(start + log_to_wall - route_start, 1),
                   readout_unchecked=[c["what"] for c in config.get("readout", [])]),
    )


def _launch(desktop, app: int, scenario: dict, refs: dict, log_dir: Path, run_dir: Path, rep: int, close) -> str | None:
    """Launch the game and wait for its first screen; launch it once more when its window stays another size. Returns
    why it was launched again, or None. The first launch's MangoHud log moves to a folder of its own."""
    first = scenario["start"][0]
    desktop.launch(app, [])
    try:
        _wait_for(desktop, scenario, refs, first["shows"], float(first["timeout_seconds"]), run_dir, rep)
        return None
    except WrongWindowSize as e:
        why = str(e)
    close()
    log_dir.rename(log_dir.with_name(f"{log_dir.name}-small-window"))
    log_dir.mkdir()
    desktop.launch(app, [])
    _wait_for(desktop, scenario, refs, first["shows"], float(first["timeout_seconds"]), run_dir, rep)
    return why


def _start(desktop, scenario: dict, refs: dict, log_dir: Path, run_dir: Path, rep: int) -> float:
    """Play the start steps; return the clock when the last input was sent (the route starts loading)."""
    for i, step in enumerate(scenario["start"]):
        timeout = float(step["timeout_seconds"])
        if "shows" in step:
            _wait_for(desktop, scenario, refs, step["shows"], timeout, run_dir, rep)
        else:
            _wait_gone(desktop, scenario, refs, step["gone"], timeout, run_dir, rep)
        if i == 0 and not _has_mangohud_log(log_dir):
            raise EnvNotApplied("the game shows its first screen but MangoHud writes no log: its Steam launch option "
                                "does not source the launch env file (site.toml [launch_env_files])")
        desktop.sleep(float(step.get("settle_seconds", 0)))
        if "click" in step:
            desktop.click(*step["click"])
        else:
            desktop.keys(step["keys"])
    return desktop.clock()


def _shows(scenario: dict, refs: dict, name: str, shot) -> bool:
    return screen.shows(shot, scenario["screens"][name]["region"], refs[name])


def _screenshot(desktop, scenario: dict, run_dir: Path, rep: int):
    """The game window, checked to be the scenario's screen_size (WrongWindowSize) before anything is judged on it, so
    no input follows a screen of another size; None while there is no window."""
    shot = desktop.screenshot()
    if shot is not None and f"{shot.width}x{shot.height}" != scenario["screen_size"]:
        _keep(shot, run_dir / f"wrong-size-rep{rep}.png")
        raise WrongWindowSize(f"the game window is {shot.width}x{shot.height}, the scenario's screens are for "
                              f"{scenario['screen_size']}: set the game to that resolution (fullscreen), or play a "
                              "scenario made for this screen")
    return shot


def _wait_for(desktop, scenario, refs, name: str, timeout: float, run_dir: Path, rep: int):
    t0, wrong_since = desktop.clock(), None
    while True:
        try:
            shot, wrong_since = _screenshot(desktop, scenario, run_dir, rep), None
        except WrongWindowSize:
            wrong_since = wrong_since if wrong_since is not None else desktop.clock()
            if desktop.clock() - wrong_since > WRONG_SIZE_SECONDS:
                raise
            shot = None
        if _shows(scenario, refs, name, shot):
            return shot
        if desktop.clock() - t0 > timeout:
            _keep(shot, run_dir / f"screen-not-seen-rep{rep}-{name}.png")
            raise ScreenTimeout(f"screen '{name}' not seen within {timeout:.0f} s; the last screenshot is in the "
                                "run folder")
        desktop.sleep(POLL_SECONDS)


def _wait_gone(desktop, scenario, refs, name: str, timeout: float, run_dir: Path, rep: int) -> None:
    t0 = desktop.clock()
    while True:
        shot = _screenshot(desktop, scenario, run_dir, rep)
        if shot is not None and not _shows(scenario, refs, name, shot):
            return
        if desktop.clock() - t0 > timeout:
            _keep(shot, run_dir / f"screen-not-gone-rep{rep}-{name}.png")
            raise ScreenTimeout(f"screen '{name}' still shows after {timeout:.0f} s")
        desktop.sleep(POLL_SECONDS)


def _keep(shot, path: Path) -> None:
    if shot is not None:
        shot.save(path)


def _wait_for_drop(desktop, app: int, t0: float, timeout: float) -> tuple[float, int]:
    """The clock when VRAM fell VRAM_DROP_MIB below its peak, and the peak."""
    peak = 0
    while True:
        desktop.sleep(ROUTE_POLL_SECONDS)
        if not steam.game_running(desktop.steam_log(), app):
            raise GameDied("Steam logged the game removed during the route")
        vram = desktop.vram_mib()
        peak = max(peak, vram)
        elapsed = desktop.clock() - t0
        if elapsed > MIN_ROUTE_SECONDS and vram < peak - VRAM_DROP_MIB:
            return desktop.clock(), peak
        if elapsed > timeout:
            raise NoEnd(f"VRAM did not drop {VRAM_DROP_MIB} MiB below its peak ({peak} MiB) within {timeout:.0f} s")


def _wait_for_results(desktop, app: int, scenario: dict, refs: dict, t0: float, run_dir: Path, rep: int):
    """(the clock when the results screen showed, its screenshot). Looks only once the longest route is over."""
    name, timeout = scenario["results_screen"], float(scenario["timeout_seconds"])
    while True:
        desktop.sleep(ROUTE_POLL_SECONDS)
        if not steam.game_running(desktop.steam_log(), app):
            raise GameDied("Steam logged the game removed during the route")
        elapsed = desktop.clock() - t0
        if elapsed < scenario["route_seconds"][1]:
            continue
        seen = desktop.clock()
        shot = _screenshot(desktop, scenario, run_dir, rep)
        if _shows(scenario, refs, name, shot):
            return seen, shot
        if elapsed > timeout:
            _keep(shot, run_dir / f"screen-not-seen-rep{rep}-{name}.png")
            raise NoEnd(f"the results screen did not show within {timeout:.0f} s; the last screenshot is in the run "
                        "folder")


def _settled_rows(desktop, log: Path) -> tuple[list[tuple[float, float]], float]:
    """(the log's rows up to now, the wall clock at the log's zero), read just after MangoHud wrote a block."""
    size, t0 = log.stat().st_size, desktop.clock()
    while log.stat().st_size == size:
        if desktop.clock() - t0 > LOG_GROW_SECONDS:
            raise BenchmarkNotProven(f"{log.name} did not grow for {LOG_GROW_SECONDS:.0f} s after the route")
        desktop.sleep(LOG_POLL_SECONDS)
    now = desktop.clock()
    rows = mangohud.rows(log)
    return rows, now - rows[-1][0]


def _has_mangohud_log(log_dir: Path) -> bool:
    return any(p for p in log_dir.glob("*.csv") if not p.stem.endswith("_summary"))


def _mangohud_log(log_dir: Path) -> Path:
    logs = sorted((p for p in log_dir.glob("*.csv") if not p.stem.endswith("_summary")),
                  key=lambda p: p.stat().st_mtime)
    if not logs:
        raise EnvNotApplied(f"no MangoHud log in {log_dir}")
    return logs[-1]


def _route_end(rows: list[tuple[float, float]], drop: float) -> tuple[float, float]:
    """(end of the route in log seconds, the teardown frame in ms): the longest frame near the drop (log seconds)
    ends the route; the route ends where that frame starts."""
    near = [(ft, e) for e, ft in rows if drop + END_SEARCH[0] < e < drop + END_SEARCH[1]]
    if not near:
        raise BenchmarkNotProven(f"no frames in the MangoHud log near the VRAM drop ({drop:.0f} s into the log)")
    ft, e = max(near)
    return e - ft / 1000, ft


def _loading_end(rows: list[tuple[float, float]], t0: float, results: float, route_seconds: list) -> tuple[float, float]:
    """(end of the loading in log seconds, seconds from there to the results screen), from the last input and the
    results screen in log seconds: the last long frame from which the route took its usual time."""
    long = [(e, ft) for e, ft in rows if t0 < e < t0 + LOADING_SEARCH_SECONDS and ft > LOADING_FRAME_MS]
    if not long:
        raise BenchmarkNotProven(f"no frame over {LOADING_FRAME_MS:.0f} ms within {LOADING_SEARCH_SECONDS:.0f} s of the "
                                 "last input: the end of the loading is not in the MangoHud log")
    low, high = route_seconds
    fits = [(e, ft) for e, ft in long if low - ROUTE_LOOK_SECONDS <= results - e <= high]
    if not fits:
        raise BenchmarkNotProven(f"the results screen showed {results - long[0][0]:.1f} to {results - long[-1][0]:.1f} s after "
                                 f"the {len(long)} long frame(s) near the loading, the route takes {low} to {high} s: the "
                                 "loading's end is not among them, or the route did not run as usual")
    end, end_ms = fits[-1]
    later = [(e, ft) for e, ft in long if e > end and ft >= end_ms]
    if later:
        e, ft = later[-1]
        raise BenchmarkNotProven(f"a {ft:.0f} ms frame came {e - end:.1f} s after the {end_ms:.0f} ms frame that fits the "
                                 "end of the loading: either can be it, so the route's start is not known")
    return end, results - end
