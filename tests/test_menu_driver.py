"""The menu driver (the benchmarks of Horizon Zero Dawn and Assassin's Creed Mirage, started from their menus), played against a fake desktop: no game,
Steam, screen, input device or GPU is touched."""
import re
import struct
from pathlib import Path

import pytest
from PIL import Image

from gamekit import game_settings, launch_env, paths, screen, specs, steam
from gamekit.collectors import mangohud
from gamekit.drivers import menu

APP = 1151640
SCENARIO = "horizon_zero_dawn.builtin_benchmark"
CONFIG = "horizon-zero-dawn-dlaa-cap60"
SCREENS = paths.CHECKOUT / "scenarios/horizon_zero_dawn/builtin_benchmark/screens"
PLAYER_SETTINGS = "Vsync = True ; the player's own file\n"
PLAYER_ENV = "# the player's launch env\nexport VKD3D_FRAME_RATE=60\n"
SETTINGS_CLICK, GRAPHICS_CLICK = (249, 1232), (1722, 296)


class FakeHorizon:
    """Steam, the game, its screens, the GPU's memory and the clock.

    The game shows its main menu `main_after` seconds after launch, Settings after a click on Settings in the main
    menu, the graphics menu after a click on the Graphics tab, and starts the route on X in the graphics menu. The
    route loads for 14 s and lasts 178 s; VRAM drops when it ends and the results screen shows a second later.
    Launching reads the env file the way game-wrap.sh does: with MANGOHUD set, the game logs its frames there.
    MangoHud writes its log in blocks: what the file holds ends at the last block, up to BLOCK seconds ago."""

    APP, SCREENS = APP, SCREENS
    LOAD, ROUTE = 14.0, 178.0
    BLOCK = 19.0            # 64 KB of lines at 60 fps

    def __init__(self, scenario, settings: Path, env_file: Path, wrapper=True, main_screen=True, vram_drops=True,
                 results=True, dies=False, stuck=False, size=(2560, 1600)):
        self.sc, self.settings, self.env_file = scenario, settings, env_file
        self.wrapper, self.main_screen, self.vram_drops, self.results = wrapper, main_screen, vram_drops, results
        self.dies, self.stuck, self.size = dies, stuck, size
        self.now, self.log, self.state = 1000.0, "", None
        self.launched, self.killed, self.inputs = [], [], []
        self.leftovers_stopped = []
        self.settings_at_launch = self.env_at_launch = None
        self.launch_t = self.route_t = None
        self.log_dir = None
        self.images = {}

    # Steam
    def launch(self, app_id, args):
        self.launched.append((app_id, list(args)))
        self.settings_at_launch = self.settings.read_text()
        self.env_at_launch = self.env_file.read_text()
        self.log += f'Game process added : AppID {app_id} "x"\n'
        self.launch_t, self.state = self.now, "launching"
        conf = re.search(r"^export MANGOHUD_CONFIGFILE=(\S+)$", self.env_at_launch, re.M)
        if self.wrapper and conf:
            out = re.search(r"^output_folder=(.+)$", Path(conf.group(1)).read_text(), re.M).group(1)
            self.log_dir = Path(out)
            self._write_log()

    def kill(self, patterns):
        self.killed.append(list(patterns))
        if not self.stuck:
            self.log += f'Game process removed: AppID {self.APP} "x"\n'
            self.state = "closed"

    def stop_leftovers(self, app_id):
        self.leftovers_stopped.append((app_id, steam.game_running(self.log, app_id)))

    def steam_log(self):
        self._advance()
        return self.log

    def sleep(self, s):
        block = self._blocks()
        self.now += s
        if self.state == "results" and self._blocks() != block:
            self._write_log()

    def clock(self):
        return self.now

    # the screen, input and the GPU
    def screenshot(self):
        self._advance()
        if self.state in (None, "launching", "closed"):
            return None
        shown = {"main": "main" if self.main_screen else None, "graphics": "graphics", "results": "results"}
        return self._image(shown.get(self.state))

    def click(self, x, y):
        self._advance()
        self.inputs.append(("click", (x, y), self.state))
        if self.state == "main" and (x, y) == SETTINGS_CLICK:
            self.state = "settings"
        elif self.state == "settings" and (x, y) == GRAPHICS_CLICK:
            self.state = "graphics"

    def keys(self, names):
        self._advance()
        self.inputs.append(("keys", list(names), self.state))
        if self.state == "graphics" and names == ["x"]:
            self.state, self.route_t = "route", self.now

    def close_input(self):
        self.inputs.append(("close_input", None, self.state))

    def vram_mib(self):
        self._advance()
        return 11000 if self.state == "route" else 4000

    def route_end(self):
        return self.route_t + self.LOAD + self.ROUTE

    def _advance(self):
        if self.state == "launching" and self.now >= self.launch_t + 20:
            self.state = "main"
        if self.state == "route" and self.dies and self.now >= self.route_t + 60:
            self.log += f'Game process removed: AppID {APP} "x"\n'
            self.state = "closed"
        if self.state == "route" and self.vram_drops and self.now >= self.route_end():
            self.state = "after"
        if self.state == "after" and self.results and self.now >= self.route_end() + 1:
            self.state = "results"
            self._write_log()

    def _blocks(self):
        return int((self.now - self.launch_t - 19) // self.BLOCK) if self.launch_t is not None else 0

    def _image(self, name):
        if name not in self.images:
            im = Image.new("RGB", self.size)
            if name and self.size == (2560, 1600):
                x, y, _, _ = self.sc["screens"][name]["region"]
                im.paste(Image.open(self.SCREENS / f"{name}.png"), (x, y))
            self.images[name] = im
        return self.images[name]

    def _write_log(self):
        """MangoHud's log from 1 s before the main menu until the last whole block; at 60 fps, with one 150 ms teardown
        frame that starts 0.4 s before the route's end. The block ends in the middle of a line."""
        if self.log_dir is None:
            return
        start = self.launch_t + 19
        tear = self.route_end() - 0.4 - start if self.route_t is not None else None
        lines = ["os,cpu,gpu", "Ubuntu,i5-14400F,RTX 3090", "fps,frametime,cpu_load,elapsed"]
        e, torn = 0.0, False
        while e < self._blocks() * self.BLOCK - 0.02:
            ft = 16.667
            if tear is not None and not torn and e + ft / 1000 >= tear:
                ft, torn = 150.0, True
            e += ft / 1000
            lines.append(f"60,{ft},40,{int(e * 1e9)}")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        (self.log_dir / "HorizonZeroDawn_2026-12-17_20-00-00.csv").write_text("\n".join(lines) + "\n60,16.667,40,12")


@pytest.fixture
def hzd(tmp_path):
    sp = specs.load(paths.CHECKOUT)
    game = sp["game"]["horizon_zero_dawn"].data
    scen = sp["scenario"][SCENARIO].data
    lib = tmp_path / "library"
    settings = lib / game["settings_file"]
    settings.parent.mkdir(parents=True)
    settings.write_text(PLAYER_SETTINGS)
    env_file = tmp_path / "hzd-env.sh"
    env_file.write_text(PLAYER_ENV)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def fake(**kw):
        return FakeHorizon(scen, settings, env_file, **kw)

    def play(desktop, config=None):
        c = config if config is not None else sp["config"][CONFIG].data
        return menu.play(scen, game, c, run_dir, 0, desktop=desktop, library=lib, root=paths.CHECKOUT,
                         env_file=env_file)

    return dict(fake=fake, play=play, settings=settings, env_file=env_file, run_dir=run_dir, scen=scen, sp=sp)


def players_files_are_back(hzd):
    return hzd["settings"].read_text() == PLAYER_SETTINGS and hzd["env_file"].read_text() == PLAYER_ENV


def test_pass_plays_the_benchmark_through_checked_screens(hzd):
    d = hzd["fake"]()
    p = hzd["play"](d)
    assert d.launched == [(APP, [])]
    assert d.inputs == [("click", SETTINGS_CLICK, "main"), ("click", GRAPHICS_CLICK, "settings"),
                        ("keys", ["x"], "graphics"), ("close_input", None, "results")]
    assert "Vsync                           = False" in d.settings_at_launch          # the config's setting
    assert "UpscaleQuality                  = Balanced" in d.settings_at_launch       # the rest from the preset
    assert "export VKD3D_FRAME_RATE=60" in d.env_at_launch
    assert "export DXVK_NVAPI_DRS_NGX_DLSS_SR_MODE=dlaa" in d.env_at_launch
    assert "export MANGOHUD=1" in d.env_at_launch
    assert players_files_are_back(hzd)
    assert any("HorizonZeroDawn.exe" in k for k in d.killed[0])
    assert d.leftovers_stopped == [(d.APP, False)]      # once, after Steam logged the game removed
    assert abs(len(p.frames_ms) - 175 * 60) <= 2 and max(p.frames_ms) < 20      # the teardown frame is not in it
    assert p.wall_end - p.wall_start == pytest.approx(175)
    # where the teardown frame starts; the log's clock is set by polling its size
    assert p.wall_end == pytest.approx(d.route_end() - 0.4, abs=menu.LOG_POLL_SECONDS + 0.02)
    assert p.notes["end_marker_ms"] == 150.0
    assert p.notes["vram_peak_mib"] == 11000
    assert p.notes["readout_unchecked"] == []
    assert screen.shows(Image.open(p.proof), hzd["scen"]["screens"]["results"]["region"],
                        screen.load_reference(SCREENS / "results.png"))
    assert p.proof.is_relative_to(hzd["run_dir"])


def test_a_launch_env_file_that_was_absent_is_removed_again(hzd):
    hzd["env_file"].unlink()
    hzd["play"](hzd["fake"]())
    assert not hzd["env_file"].exists()


def test_refuses_a_game_that_already_runs(hzd):
    d = hzd["fake"]()
    d.log = f'Game process added : AppID {APP} "x"\n'
    with pytest.raises(steam.GameAlreadyRunning):
        hzd["play"](d)
    assert d.launched == [] and d.inputs == [] and d.killed == []
    assert players_files_are_back(hzd)


def test_no_input_without_the_main_menu(hzd):
    d = hzd["fake"](main_screen=False)          # e.g. a dialog, or another screen than expected
    with pytest.raises(menu.ScreenTimeout):
        hzd["play"](d)
    assert [i for i in d.inputs if i[0] != "close_input"] == []
    assert d.killed and players_files_are_back(hzd)
    assert (hzd["run_dir"] / "screen-not-seen-rep0-main.png").exists()


def test_no_input_on_a_screen_of_another_size(hzd):
    d = hzd["fake"](size=(1920, 1080))          # a laptop at 1080p: the scenario's clicks are 2560x1600 pixels
    with pytest.raises(menu.WrongWindowSize, match="window is 1920x1080, the scenario's screens are for 2560x1600"):
        hzd["play"](d)
    assert [i for i in d.inputs if i[0] != "close_input"] == []
    assert d.killed and players_files_are_back(hzd)
    assert (hzd["run_dir"] / "wrong-size-rep0.png").exists()


def test_no_input_when_the_launch_ignored_the_env_file(hzd):
    d = hzd["fake"](wrapper=False)
    with pytest.raises(menu.EnvNotApplied):
        hzd["play"](d)
    assert [i for i in d.inputs if i[0] != "close_input"] == []
    assert d.killed and players_files_are_back(hzd)


def test_a_route_without_a_vram_drop_times_out(hzd):
    d = hzd["fake"](vram_drops=False)
    with pytest.raises(menu.NoEnd):
        hzd["play"](d)
    assert d.killed and players_files_are_back(hzd)


def test_a_game_that_dies_in_the_route_fails_the_pass(hzd):
    d = hzd["fake"](dies=True)
    with pytest.raises(menu.GameDied):
        hzd["play"](d)
    assert players_files_are_back(hzd)


def test_no_results_screen_no_pass(hzd):
    d = hzd["fake"](results=False)
    with pytest.raises(menu.ScreenTimeout):
        hzd["play"](d)
    assert d.killed and players_files_are_back(hzd)


def test_a_game_that_does_not_close_keeps_the_settings_backup(hzd):
    d = hzd["fake"](stuck=True)
    with pytest.raises(steam.GameDidNotClose):
        hzd["play"](d)
    assert hzd["settings"].read_text() != PLAYER_SETTINGS          # a running game can still write it
    assert (hzd["run_dir"] / "settings-before-rep0.ini").read_text() == PLAYER_SETTINGS
    assert hzd["env_file"].read_text() == PLAYER_ENV               # read only at launch: safe to put back


def test_a_pass_lists_the_configs_readout_checks_as_unchecked(hzd):
    c = dict(hzd["sp"]["config"][CONFIG].data)
    c["readout"] = [dict(what="DLSS 310 at 2560x1600", type="log", log="proton", pattern="310")]
    p = hzd["play"](hzd["fake"](), config=c)
    assert p.notes["readout_unchecked"] == ["DLSS 310 at 2560x1600"]


# ---------- Assassin's Creed Mirage: the route ends at its results screen ----------

MIRAGE = "assassins_creed_mirage.builtin_benchmark"
BENCHMARK_CLICK = (452, 1235)


class FakeMirage(FakeHorizon):
    """Mirage: a splash window of another size, the title screen, the main menu, the question whether to run the
    benchmark, 9 s of loading whose last long frame starts the route, and the results screen 95.5 s later. VRAM never
    drops."""

    APP, SCREENS = 3035570, paths.CHECKOUT / "scenarios/assassins_creed_mirage/builtin_benchmark/screens"
    LOAD, ROUTE, BLOCK = 9.0, 95.5, 11.0

    def __init__(self, *a, slow_frame=None, slow_ms=200.0, loading_frames=True, splash=10.0, small_launches=0, route=ROUTE, **kw):
        super().__init__(*a, **kw)
        self.small_launches, self.ROUTE, self.slow_ms = small_launches, route, slow_ms
        self.slow_frame, self.loading_frames, self.splash = slow_frame, loading_frames, splash
        self.shots = []

    def screenshot(self):
        self._advance()
        self.shots.append(self.now)
        if self.state in (None, "closed"):
            return None
        if self.state == "launching":
            return Image.new("RGB", (800, 450)) if self.now > self.launch_t + 20 - self.splash else None
        if len(self.launched) <= self.small_launches:
            return Image.new("RGB", (1280, 720))
        return self._image(self.state if self.state in self.sc["screens"] else None)

    def click(self, x, y):
        self._advance()
        self.inputs.append(("click", (x, y), self.state))
        if self.state == "main" and (x, y) == BENCHMARK_CLICK:
            self.state = "confirm"

    def keys(self, names):
        self._advance()
        self.inputs.append(("keys", list(names), self.state))
        if names == ["space"] and self.state in ("title", "confirm"):
            self.state, self.route_t = ("main", None) if self.state == "title" else ("route", self.now)

    def vram_mib(self):
        raise AssertionError("this route has no VRAM drop to look for")

    def _advance(self):
        if self.state == "launching" and self.now >= self.launch_t + 20:
            self.state = "title"
        elif self.state == "route" and self.dies and self.now >= self.route_t + 60:
            self.log += f'Game process removed: AppID {self.APP} "x"\n'
            self.state = "closed"
        elif self.state == "route" and self.results and self.now >= self.route_end():
            self.state = "results"
            self._write_log()

    def _write_log(self):
        """100 fps, with 200 ms frames that end 3 s into the loading and at its end, and one of `slow_ms` that ends
        `slow_frame` s later."""
        start = self.launch_t + 19
        marks = []
        if self.route_t is not None:
            loaded = self.route_t + self.LOAD - start
            marks = [(loaded - 6, 200.0), (loaded, 200.0)] if self.loading_frames else []
            marks += [(loaded + self.slow_frame, self.slow_ms)] if self.slow_frame else []
        lines, e = ["os,cpu,gpu", "Ubuntu,i5-14400F,RTX 3090", "fps,frametime,cpu_load,elapsed"], 0.0
        while e < self._blocks() * self.BLOCK - 0.02:
            ft = 10.0
            if marks and e + marks[0][1] / 1000 >= marks[0][0]:
                ft = marks.pop(0)[1]
            e += ft / 1000
            lines.append(f"100,{ft},40,{int(e * 1e9)}")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        (self.log_dir / f"ACMirage_2026-12-17_20-00-0{len(self.launched)}.csv").write_text("\n".join(lines) + "\n100,10.0,40,12")


@pytest.fixture
def mirage(tmp_path):
    sp = specs.load(paths.CHECKOUT)
    game, scen = sp["game"]["assassins_creed_mirage"].data, sp["scenario"][MIRAGE].data
    lib = tmp_path / "library"
    settings = lib / game["settings_file"]
    settings.parent.mkdir(parents=True)
    settings.write_text(PLAYER_SETTINGS)
    env_file = tmp_path / "mirage-env.sh"
    env_file.write_text(PLAYER_ENV)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def play(desktop):
        return menu.play(scen, game, sp["config"]["assassins-creed-mirage-high-cap60"].data, run_dir, 0,
                         desktop=desktop, library=lib, root=paths.CHECKOUT, env_file=env_file)

    return dict(fake=lambda **kw: FakeMirage(scen, settings, env_file, **kw), play=play, settings=settings,
                env_file=env_file, run_dir=run_dir, scen=scen)


def test_mirage_is_measured_from_the_end_of_its_loading(mirage):
    d = mirage["fake"]()
    p = mirage["play"](d)
    assert d.launched == [(3035570, [])]
    assert d.inputs == [("keys", ["space"], "title"), ("click", BENCHMARK_CLICK, "main"),
                        ("keys", ["space"], "confirm"), ("close_input", None, "results")]
    assert "AdaptiveQuality=0" in d.settings_at_launch and "export VKD3D_FRAME_RATE=60" in d.env_at_launch
    assert players_files_are_back(mirage)
    assert {"ACMirage.exe", "upc.exe"} <= set(d.killed[0])         # Ubisoft Connect would keep the game running for Steam
    assert abs(len(p.frames_ms) - 85 * 100) <= 1 and max(p.frames_ms) == 10.0
    assert p.wall_start == pytest.approx(d.route_t + 9 + 5, abs=menu.LOG_POLL_SECONDS + 0.2)
    assert p.wall_end - p.wall_start == pytest.approx(85)
    assert not [t for t in d.shots if d.route_t < t < p.wall_end]  # a screenshot can cost frames
    assert "relaunched" not in p.notes
    assert p.notes["loading_seconds"] == pytest.approx(9, abs=0.3) and 95 < p.notes["route_seconds"] < 98
    assert screen.shows(Image.open(p.proof), mirage["scen"]["screens"]["results"]["region"],
                        screen.load_reference(FakeMirage.SCREENS / "results.png"))


@pytest.mark.parametrize("what, error", [
    (dict(loading_frames=False), menu.BenchmarkNotProven),
    (dict(loading_frames=False, slow_frame=15.0), menu.BenchmarkNotProven),     # a slow frame of the route is no loading
    (dict(slow_frame=15.0), menu.BenchmarkNotProven),           # as long as the loading's own: which one ends it?
    (dict(route=88.0), menu.BenchmarkNotProven),                                # a route cut short
    (dict(results=False), menu.NoEnd),
    (dict(dies=True), menu.GameDied),
    (dict(splash=15.0, main_screen=True, size=(1920, 1080)), menu.WrongWindowSize),
])
def test_a_mirage_pass_that_is_not_as_usual_fails(mirage, what, error):
    d = mirage["fake"](**what)
    with pytest.raises(error):
        mirage["play"](d)
    assert d.killed and players_files_are_back(mirage)


@pytest.mark.parametrize("after", [4.7, 8.0, 15.0])
def test_a_slow_frame_of_the_route_is_not_the_end_of_the_loading(mirage, after):
    d = mirage["fake"](slow_frame=after, slow_ms=64.0)
    p = mirage["play"](d)
    assert p.wall_start == pytest.approx(d.route_t + 9 + 5, abs=menu.LOG_POLL_SECONDS + 0.2)
    assert max(p.frames_ms) == (64.0 if after > 5 else 10.0)       # a stutter in the window is part of the result


def test_the_route_may_measure_a_look_shorter_than_its_shortest_time():
    def rows(route):
        return [(100.0 - route, 200.0)]
    assert menu._loading_end(rows(93.3), 0.0, 100.0, [94, 100]) == (pytest.approx(6.7), pytest.approx(93.3))
    with pytest.raises(menu.BenchmarkNotProven):
        menu._loading_end(rows(92.9), 0.0, 100.0, [94, 100])


def test_a_game_that_opens_in_a_small_window_is_started_once_more(mirage):
    d = mirage["fake"](small_launches=1)
    p = mirage["play"](d)
    assert len(d.launched) == 2 and len(d.killed) == 2
    assert d.inputs == [("keys", ["space"], "title"), ("click", BENCHMARK_CLICK, "main"),
                        ("keys", ["space"], "confirm"), ("close_input", None, "results")]      # none in the small window
    assert "AdaptiveQuality=0" in d.settings_at_launch
    assert p.notes["relaunched"].startswith("the game window is 1280x720")
    assert p.notes["mangohud_log"].endswith("-02.csv")              # the second launch's log is measured
    assert list(mirage["run_dir"].glob("mangohud-rep0-small-window/*-01.csv"))      # the first one's is kept
    assert players_files_are_back(mirage)


def test_a_game_that_stays_in_a_small_window_fails_after_two_launches(mirage):
    d = mirage["fake"](small_launches=9)
    with pytest.raises(menu.WrongWindowSize):
        mirage["play"](d)
    assert len(d.launched) == 2 and [i for i in d.inputs if i[0] != "close_input"] == []
    assert steam.game_running(d.log, d.APP) is False and players_files_are_back(mirage)


def test_mirages_screens_are_told_apart():
    sc = specs.load(paths.CHECKOUT)["scenario"][MIRAGE].data["screens"]
    refs = {n: screen.load_reference(FakeMirage.SCREENS / f"{n}.png") for n in sc}
    for name in sc:
        shot = Image.new("RGB", (2560, 1600))
        shot.paste(refs[name], tuple(sc[name]["region"][:2]))
        assert [n for n in sc if screen.shows(shot, sc[n]["region"], refs[n])] == [name]


# ---------- the parts ----------

def test_screen_check_uses_the_region_and_its_reference():
    sc = specs.load(paths.CHECKOUT)["scenario"][SCENARIO].data["screens"]
    shot = Image.new("RGB", (2560, 1600))
    x, y, _, _ = sc["main"]["region"]
    shot.paste(Image.open(SCREENS / "main.png"), (x, y))
    main, graphics = screen.load_reference(SCREENS / "main.png"), screen.load_reference(SCREENS / "graphics.png")
    assert screen.shows(shot, sc["main"]["region"], main)
    assert not screen.shows(shot, sc["graphics"]["region"], graphics)
    assert not screen.shows(None, sc["main"]["region"], main)
    assert not screen.shows(shot.crop((0, 0, 1280, 800)), sc["main"]["region"], main)   # another resolution


def test_a_packed_24_bit_window_dump_reads_as_rgb():
    w, h, line = 3, 2, 12                              # 3 bytes a pixel, each line padded to 4
    header = [0] * 25
    header[0], header[4], header[5], header[11], header[12] = 100, w, h, 24, line
    pixels = (bytes([30, 20, 10] * w) + bytes(line - 3 * w)) * h
    im = screen.from_xwd(struct.pack(">25I", *header) + pixels)
    assert im.size == (w, h) and im.getpixel((2, 1)) == (10, 20, 30)


def test_a_log_line_cut_off_by_a_block_is_not_read(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("os\nUbuntu\nfps,frametime,elapsed\n60,16.6,16600000\n60,16.6,33")     # 33200000, cut off
    assert mangohud.rows(p) == [(0.0166, 16.6)]


def test_an_x_window_dump_reads_as_rgb():
    w, h = 3, 2
    header = [0] * 25
    header[0], header[4], header[5], header[12], header[19] = 100, w, h, w * 4, 0
    pixels = bytes([30, 20, 10, 0] * (w * h))          # B, G, R, X
    im = screen.from_xwd(struct.pack(">25I", *header) + pixels)
    assert im.size == (w, h) and im.getpixel((2, 1)) == (10, 20, 30)


def test_ini_settings_change_exactly_one_line():
    preset = "[DisplayParams]\nVsync                           = True\t\t; Values: True, False\nFPSLimit = 0\n"
    out = game_settings.text("ini", preset, {"Vsync": "False", "FPSLimit": 60})
    assert "Vsync                           = False\t\t; Values: True, False" in out and "FPSLimit = 60" in out
    with pytest.raises(game_settings.SettingNotFound):
        game_settings.text("ini", preset, {"Vsnyc": "False"})
    with pytest.raises(game_settings.SettingsNotSupported):
        game_settings.text("cyberpunk_json", "{}", {"x": 1})


def test_settings_without_a_preset_are_refused(tmp_path):
    with pytest.raises(game_settings.NoPreset):
        game_settings.write("ini", {"settings": {"Vsync": "False"}}, tmp_path, tmp_path / "out.ini")


def test_launch_env_quotes_values_and_keeps_the_drivers_own_variables():
    text = launch_env.text({"A": "two words", "B": "60"}, "a test")
    assert "export A='two words'\n" in text and "export B=60\n" in text
    with pytest.raises(launch_env.EnvConflict):
        launch_env.merge({"MANGOHUD": "0"}, {"MANGOHUD": "1"})


# ---------- lint of a menu scenario ----------

def _edit_scenario(repo, f):
    import yaml
    p = repo / "scenarios/horizon_zero_dawn/builtin_benchmark/scenario.yaml"
    d = yaml.safe_load(p.read_text())
    f(d)
    p.write_text(yaml.safe_dump(d, sort_keys=False))


def test_lint_refuses_a_step_without_a_guard_or_an_action(repo):
    def f(d):
        d["start"][0].pop("shows")
        d["start"][2]["click"] = [10, 10]
    _edit_scenario(repo, f)
    p = specs.lint(specs.load())
    assert any("start[0]: needs exactly one guard" in x for x in p)
    assert any("start[2]: needs exactly one action" in x for x in p)


def test_lint_checks_screens_steps_and_keys(repo):
    def f(d):
        d["start"][1]["gone"] = "graphics"           # gone must follow a step that waited for that screen
        d["start"][2]["keys"] = ["xx"]
        d["start"][0]["click"] = [3000, 10]
        d["results_screen"] = "result"
        d["screens"]["main"]["region"] = [155, 1330, 200, 50]   # the reference is 210 wide
    _edit_scenario(repo, f)
    p = specs.lint(specs.load())
    assert any("start[1]: `gone: graphics` must follow a step `shows: graphics`" in x for x in p)
    assert any("start[2]: unknown key 'xx'" in x for x in p)
    assert any("start[0]: click [3000, 10] is not inside 2560x1600" in x for x in p)
    assert any("results_screen: no screen 'result'" in x for x in p)
    assert any("screen main: screens/main.png is 210x50, its region 200x50" in x for x in p)


def test_lint_checks_how_a_route_ends(repo):
    def f(d):
        d["end"] = "results_screen"
    _edit_scenario(repo, f)
    p = specs.lint(specs.load())
    assert any("end results_screen needs `skip_seconds`" in x for x in p)
    assert any("end results_screen needs `route_seconds`" in x for x in p)

    def g(d):
        d.update(skip_seconds=5, route_seconds=[94, 100])              # measure_seconds is Horizon's 175
    _edit_scenario(repo, g)
    assert any("skip_seconds + measure_seconds is 180 s, the route can be over after 94 s" in x
               for x in specs.lint(specs.load()))

    def h(d):
        d["end"] = "results_file"
    _edit_scenario(repo, h)
    p = specs.lint(specs.load())
    assert any("driver menu cannot find the end `results_file`" in x for x in p)
    assert any("`skip_seconds` belongs to end results_screen" in x for x in p)


def test_a_menu_scenarios_version_follows_its_screens(repo):
    before = specs.load()["scenario"][SCENARIO].version
    (repo / "scenarios/horizon_zero_dawn/builtin_benchmark/screens/main.png").write_bytes(
        (SCREENS / "graphics.png").read_bytes())
    assert specs.load()["scenario"][SCENARIO].version != before
