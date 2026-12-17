"""The `cli` driver: the game runs its own benchmark from a launch flag and writes a results folder when the route ends
(Cyberpunk 2077: `--launcher-skip --intro-skip -benchmark`, results in `benchmarkResults/benchmark_<time>/`).

One pass:
1. Refuse if Steam says the game already runs: it may be someone's game in progress, and is never touched.
2. Back up the game's settings file into the run folder, then copy the config's `settings_copy` over it.
3. Launch through Steam and wait for a new results folder with both files, up to the scenario's `timeout_seconds`.
4. Close the game, whether or not results came: launched with the benchmark flag it loads no save, so there is no
   game in progress to lose. Wait until Steam logs it removed (a launch before that is dropped by Steam).
5. Put the backed-up settings back. If the game did not close, they stay in the backup, since a running game can
   still write its file.
6. Prove the benchmark ran: the game's own measured time is within 10% of `measure_seconds`. The results folder is
   copied into the run folder as the proof.
"""
import shutil
from pathlib import Path

from .. import paths, site_config, steam
from ..collectors import cyberpunk
from . import Pass

POLL_SECONDS = 1.0
SETTLE_SECONDS = 2.0      # the game finishes writing frames.csv after summary.json appears
CLOSE_SECONDS = 150.0     # how long Steam may take to log the game removed
CLOSE_RETRY_SECONDS = 3.0
MEASURE_TOLERANCE = 0.10


class GameAlreadyRunning(RuntimeError):
    pass


class EnvNotApplied(RuntimeError):
    pass


class NoResults(RuntimeError):
    pass


class GameDidNotClose(RuntimeError):
    pass


class BenchmarkNotProven(RuntimeError):
    pass


def play(scenario: dict, game: dict, config: dict, run_dir: Path, rep: int, desktop=None,
         library: Path | None = None, configs_dir: Path | None = None) -> Pass:
    desktop = desktop or steam.Desktop()
    library = library or site_config.path("host", "steam_library")
    configs_dir = configs_dir or paths.root() / "configs"
    app = int(game["steam_app_id"])
    if steam.game_running(desktop.steam_log(), app):
        raise GameAlreadyRunning(f"Steam says app {app} is running; close it from its menu first")
    if config.get("env"):
        raise EnvNotApplied("the cli driver launches through Steam and cannot set a config's env yet; "
                            f"this config sets {sorted(config['env'])}")

    settings = library / game["settings_file"]
    results = library / scenario["results_dir"]
    backup = run_dir / f"settings-before-rep{rep}{settings.suffix}"
    shutil.copy2(settings, backup)
    before = set(results.glob("benchmark_*"))
    if config.get("settings_copy"):
        shutil.copyfile(configs_dir / config["settings_copy"], settings)
    try:
        desktop.launch(app, scenario["launch_args"])
        folder = _wait_for_results(desktop, results, before, float(scenario["timeout_seconds"]))
    finally:
        _close(desktop, app, game.get("close_processes", [game["process"]]))
        shutil.copyfile(backup, settings)

    frames = cyberpunk.frames(folder)
    summary = cyberpunk.summary(folder)
    measured, want = float(summary["time"]), float(scenario["measure_seconds"])
    if abs(measured - want) > MEASURE_TOLERANCE * want:
        raise BenchmarkNotProven(f"{folder.name}: the game measured {measured:.1f} s, the route is {want:.0f} s")
    proof_dir = run_dir / "proof" / f"rep{rep}" / folder.name
    shutil.copytree(folder, proof_dir)
    end = (folder / "frames.csv").stat().st_mtime
    return Pass(
        frames_ms=frames, proof=proof_dir / "summary.json", wall_start=end - measured, wall_end=end,
        notes=dict(results_folder=folder.name, readout_unchecked=list(config.get("readout", [])),
                   game_reports={k: summary.get(k) for k in ("gameVersion", "presetName", "renderWidth",
                                                              "renderHeight", "fpsClamp", "DLSSEnabled",
                                                              "DLSSPreset", "DLSSQuality", "averageFps")}),
    )


def _wait_for_results(desktop, results: Path, before: set, timeout: float) -> Path:
    t0 = desktop.clock()
    while desktop.clock() - t0 < timeout:
        for d in sorted(set(results.glob("benchmark_*")) - before):
            if (d / "summary.json").exists() and (d / "frames.csv").exists():
                desktop.sleep(SETTLE_SECONDS)
                return d
        desktop.sleep(POLL_SECONDS)
    raise NoResults(f"no new results folder in {results} within {timeout:.0f} s")


def _close(desktop, app: int, processes: list[str]) -> None:
    patterns = steam.close_patterns(app, processes)
    t0 = desktop.clock()
    while True:
        desktop.kill(patterns)
        if not steam.game_running(desktop.steam_log(), app):
            return
        if desktop.clock() - t0 > CLOSE_SECONDS:
            raise GameDidNotClose(f"Steam still lists app {app} after {CLOSE_SECONDS:.0f} s; "
                                  "the player's settings are left in the run folder's settings-before-* file")
        desktop.sleep(CLOSE_RETRY_SECONDS)
