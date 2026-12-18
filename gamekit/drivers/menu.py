"""The `menu` driver: the game has no launch flag for its benchmark, so the driver steers its menus with injected
input (Horizon Zero Dawn: Main menu > Settings > Graphics > X), ported from `~/bench/bin/hzd-bench.py`.

Every input waits for its guard first: a screen that shows (a region of the screenshot matches a reference image in
the scenario's folder) or the screen of the step before that is gone. The main menu also holds Continue and New Game,
so no click can happen anywhere a screen check did not put it.

One pass, one launch:
1. Refuse if Steam says the game already runs: it may be someone's game in progress, and is never touched.
2. Back up the game's settings file and its launch env file into the run folder. Write the config's settings
   (`gamekit/game_settings.py`) and the launch env: the config's `env` plus MangoHud logging into the run folder
   (`gamekit/launch_env.py`).
3. Launch through Steam and play the scenario's `start` steps. When the first screen shows, the MangoHud log must
   exist: without it the launch did not read the env file, and no input is sent.
4. The route ends when VRAM falls back to menu level (more than VRAM_DROP_MIB below its peak, after MIN_ROUTE_SECONDS),
   within the scenario's `timeout_seconds`. Then the results screen must show; its screenshot is the proof.
5. Close the game: launched from the main menu with no save loaded, there is no game in progress to lose. Put the
   env file back, and the settings once Steam logs the game removed (a running game can still write its file).
6. The end of the route is the teardown frame: the longest frame within END_SEARCH of the VRAM drop. The measured
   window is the scenario's `measure_seconds` before it, and the MangoHud log must cover all of it.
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
    try:
        launch_env.write(env_file, variables, env_backup, f"pass {rep} of {scenario['id']}")
        game_settings.write(game["settings_format"], config, root, settings)
        try:
            desktop.launch(app, [])
            route_start = _start(desktop, scenario, refs, log_dir, run_dir, rep)
            drop, peak = _wait_for_drop(desktop, app, route_start, float(scenario["timeout_seconds"]))
            desktop.sleep(AFTER_DROP_SECONDS)
            shot = _wait_for(desktop, scenario, refs, scenario["results_screen"], RESULTS_SECONDS, run_dir, rep)
            proof.parent.mkdir(parents=True, exist_ok=True)
            shot.save(proof)
            log = _mangohud_log(log_dir)
            rows = mangohud.rows(log)
            log_to_wall = desktop.clock() - rows[-1][0]
        finally:
            desktop.close_input()
            steam.close(desktop, app, game.get("close_processes", [game["process"]]))
            shutil.copyfile(settings_backup, settings)
    finally:
        launch_env.restore(env_file, env_backup)

    end, end_ms = _route_end(rows, drop - log_to_wall)
    want = float(scenario["measure_seconds"])
    if rows[0][0] > end - want:
        raise BenchmarkNotProven(f"{log.name}: the log starts {end - rows[0][0]:.0f} s before the route's end, "
                                 f"the window is {want:.0f} s")
    frames = [ft for e, ft in rows if end - want <= e < end]
    return Pass(
        frames_ms=frames, proof=proof, wall_start=end - want + log_to_wall, wall_end=end + log_to_wall,
        notes=dict(mangohud_log=str(log.relative_to(run_dir)), end_marker_ms=round(end_ms, 1), vram_peak_mib=peak,
                   start_to_window_seconds=round(end - want + log_to_wall - route_start, 1),
                   readout_unchecked=[c["what"] for c in config.get("readout", [])]),
    )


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
    t0 = desktop.clock()
    while True:
        shot = _screenshot(desktop, scenario, run_dir, rep)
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
