"""The cli driver (Cyberpunk's built-in benchmark), played against a fake desktop: no game, Steam or GPU is touched."""
import json
import shutil
from pathlib import Path

import pytest

from gamekit import drivers, paths, specs, steam
from gamekit.collectors import cyberpunk
from gamekit.drivers import cli

from conftest import REAL_PLAY

FIX = Path(__file__).parent / "fixtures"
RESULT = FIX / "cyberpunk_results" / "benchmark_2026-12-16_21-32-00"
APP = 1091500


def test_cyberpunk_frames_and_summary():
    ms = cyberpunk.frames(RESULT)
    assert len(ms) == 3840 and max(ms) == 145.0
    assert cyberpunk.summary(RESULT)["renderWidth"] == 2560


def test_cyberpunk_folder_without_frame_column_raises(tmp_path):
    (tmp_path / "frames.csv").write_text("a, b\n1, 2\n")
    with pytest.raises(cyberpunk.NoFrameColumn):
        cyberpunk.frames(tmp_path)


def test_steam_log_says_whether_the_game_runs():
    added = f'[2026-12-16 21:31:50] Game process added : AppID {APP} "x", ProcID 1\n'
    updated = f'[2026-12-16 21:31:51] Game process updated : AppID {APP} "x", ProcID 2\n'
    removed = f'[2026-12-16 21:33:21] Game process removed: AppID {APP} "x", ProcID 2\n'
    other = '[2026-12-16 21:34:00] Game process added : AppID 1151640 "y", ProcID 3\n'
    assert not steam.game_running("", APP)
    assert steam.game_running(added + updated, APP)
    assert not steam.game_running(added + updated + removed + other, APP)


class FakeDesktop:
    """Steam, the game and the clock. Launching writes the result folder and logs the game as added; killing logs it
    removed, unless `stuck`."""

    def __init__(self, results: Path, settings: Path, result_src: Path | None = RESULT, stuck=False):
        self.results, self.settings, self.result_src, self.stuck = results, settings, result_src, stuck
        self.log, self.now, self.launched, self.killed = "", 1000.0, [], []
        self.leftovers_stopped = []
        self.settings_at_launch = None

    def launch(self, app_id, args):
        self.launched.append((app_id, list(args)))
        self.settings_at_launch = self.settings.read_text()
        self.log += f"Game process added : AppID {app_id} \"x\"\n"
        if self.result_src:
            shutil.copytree(self.result_src, self.results / self.result_src.name)

    def kill(self, patterns):
        self.killed.append(list(patterns))
        if not self.stuck:
            self.log += f"Game process removed: AppID {APP} \"x\"\n"

    def stop_leftovers(self, app_id):
        self.leftovers_stopped.append((app_id, steam.game_running(self.log, app_id)))

    def steam_log(self):
        return self.log

    def sleep(self, s):
        self.now += s

    def clock(self):
        return self.now


@pytest.fixture
def desk(tmp_path):
    lib = tmp_path / "library"
    sp = specs.load(paths.CHECKOUT)
    game = sp["game"]["cyberpunk_2077"].data
    scen = sp["scenario"]["cyberpunk_2077.builtin_benchmark"].data
    settings = lib / game["settings_file"]
    settings.parent.mkdir(parents=True)
    settings.write_text("the player's own settings")
    (lib / scen["results_dir"]).mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def play(desktop=None, config=None, scenario=None):
        d = desktop or FakeDesktop(lib / scen["results_dir"], settings)
        c = config if config is not None else sp["config"]["cyberpunk-2077-rt-ultra-dlss-auto-cap60"].data
        return d, cli.play(scenario or scen, game, c, run_dir, rep=0, desktop=d, library=lib,
                           root=paths.CHECKOUT)

    return dict(play=play, settings=settings, results=lib / scen["results_dir"], run_dir=run_dir, scen=scen)


def test_pass_runs_the_benchmark_with_the_config_settings_and_puts_the_players_back(desk):
    d, p = desk["play"]()
    assert d.launched == [(APP, ["--launcher-skip", "--intro-skip", "-benchmark"])]
    copy = paths.CHECKOUT / "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json"
    assert d.settings_at_launch == copy.read_text()
    assert desk["settings"].read_text() == "the player's own settings"
    assert len(p.frames_ms) == 3840
    assert json.loads(p.proof.read_text())["Data"]["renderWidth"] == 2560
    assert p.proof.is_relative_to(desk["run_dir"])
    assert p.wall_end - p.wall_start == pytest.approx(64.14, abs=0.01)
    assert p.notes["readout_unchecked"] == []
    assert any("Cyberpunk2077.exe" in k for k in d.killed[0])
    assert d.leftovers_stopped == [(APP, False)]        # once, after Steam logged the game removed
    assert list(desk["run_dir"].glob("settings-before-*"))


def test_a_pass_lists_the_configs_readout_checks_as_unchecked(desk):
    c = dict(specs.load(paths.CHECKOUT)["config"]["cyberpunk-2077-rt-ultra-dlss-auto-cap60"].data)
    c["readout"] = [dict(what="DLSS runs preset J at 1485x928", type="log", log="game", pattern="preset J")]
    _, p = desk["play"](config=c)
    assert p.notes["readout_unchecked"] == ["DLSS runs preset J at 1485x928"]


def test_pass_refuses_when_the_game_already_runs(desk):
    d = FakeDesktop(desk["results"], desk["settings"])
    d.log = f"Game process added : AppID {APP} \"x\"\n"
    with pytest.raises(steam.GameAlreadyRunning):
        desk["play"](d)
    assert d.launched == [] and d.killed == []
    assert desk["settings"].read_text() == "the player's own settings"


def test_pass_without_results_closes_the_game_and_restores_settings(desk):
    d = FakeDesktop(desk["results"], desk["settings"], result_src=None)
    with pytest.raises(cli.NoResults):
        desk["play"](d)
    assert d.killed
    assert desk["settings"].read_text() == "the player's own settings"


def test_pass_that_measured_too_little_is_not_proven(desk):
    short = dict(desk["scen"], measure_seconds=200)
    with pytest.raises(cli.BenchmarkNotProven):
        desk["play"](scenario=short)


def test_game_that_does_not_close_keeps_the_settings_backup(desk):
    d = FakeDesktop(desk["results"], desk["settings"], stuck=True)
    with pytest.raises(steam.GameDidNotClose):
        desk["play"](d)
    backup = next(desk["run_dir"].glob("settings-before-*"))
    assert backup.read_text() == "the player's own settings"


def test_leftovers_are_not_stopped_while_steam_lists_the_game(desk):
    d = FakeDesktop(desk["results"], desk["settings"], stuck=True)
    with pytest.raises(steam.GameDidNotClose):
        desk["play"](d)
    assert d.leftovers_stopped == []


def test_leftovers_are_the_scopes_of_that_app_only():
    assert steam.leftovers_command(1151640) == ["systemctl", "--user", "kill", "--signal=KILL",
                                                "app-steam-app1151640-*.scope"]


def test_cli_config_with_env_is_refused_until_env_is_applied(desk):
    c = dict(specs.load(paths.CHECKOUT)["config"]["cyberpunk-2077-rt-ultra-dlss-auto-cap60"].data, env={"X": "1"})
    d = FakeDesktop(desk["results"], desk["settings"])
    with pytest.raises(cli.EnvNotApplied):
        desk["play"](d, config=c)
    assert d.launched == []


def test_an_unknown_driver_is_not_ported(tmp_path):
    with pytest.raises(drivers.DriverNotPorted):
        REAL_PLAY(dict(driver="replay"), {}, {}, tmp_path, 0)


def test_config_version_follows_its_preset_file(repo):
    name = "cyberpunk-2077-rt-ultra-dlss-auto-cap60"
    before = specs.load()["config"][name].version
    with open(repo / "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json", "a") as f:
        f.write(" ")
    assert specs.load()["config"][name].version != before


def test_lint_catches_a_missing_preset_file_and_cli_keys(repo):
    (repo / "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json").unlink()
    p = repo / "scenarios/cyberpunk_2077/builtin_benchmark/scenario.yaml"
    p.write_text(p.read_text().replace("results_dir:", "results_folder:"))
    problems = specs.lint(specs.load())
    assert any("rt-ultra-dlss-auto-cap60.json does not exist" in x for x in problems)
    assert any("results_dir" in x for x in problems)
