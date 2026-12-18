import pytest
import yaml

from gamekit import specs

HZD_SCENARIO = "scenarios/horizon_zero_dawn/builtin_benchmark/scenario.yaml"
CP_SCENARIO = "scenarios/cyberpunk_2077/builtin_benchmark/scenario.yaml"
HZD_CONFIG = "configs/horizon-zero-dawn-dlaa-cap60.yaml"


def change(repo, rel, **keys):
    p = repo / rel
    d = yaml.safe_load(p.read_text())
    for k, v in keys.items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    p.write_text(yaml.safe_dump(d))


def problems(repo):
    return specs.lint(specs.load(repo), repo)


def test_typos_are_unknown_keys_with_a_hint(repo):
    d = yaml.safe_load((repo / CP_SCENARIO).read_text())
    d["launch_arg"] = d.pop("launch_args")
    (repo / CP_SCENARIO).write_text(yaml.safe_dump(d))
    change(repo, HZD_CONFIG, readouts=[], enviroment={"X": "1"})
    p = problems(repo)
    assert "scenario cyberpunk_2077.builtin_benchmark: unknown key `launch_arg` (did you mean `launch_args`?)" in p
    assert "scenario cyberpunk_2077.builtin_benchmark: driver cli needs `launch_args` (the flag that runs the benchmark)" in p
    assert "config horizon-zero-dawn-dlaa-cap60: unknown key `readouts` (did you mean `readout`?)" in p
    assert any(x.startswith("config horizon-zero-dawn-dlaa-cap60: unknown key `enviroment`") for x in p)


def test_types_are_checked(repo):
    change(repo, HZD_CONFIG, env={"VKD3D_FRAME_RATE": 60, "BAD KEY": "x"})
    change(repo, "games/horizon_zero_dawn.yaml", steam_app_id="1151640")
    change(repo, HZD_SCENARIO, measure_seconds=0, launch_args="-benchmark")
    change(repo, "suites/stream-check.yaml", scenarios=[{"id": "horizon_zero_dawn.builtin_benchmark", "reps": 0}])
    p = problems(repo)
    assert "config horizon-zero-dawn-dlaa-cap60.env.VKD3D_FRAME_RATE: must be text, is a whole number (quote it)" in p
    assert any("key 'BAD KEY'" in x for x in p)
    assert "game horizon_zero_dawn.steam_app_id: must be a whole number, is text" in p
    assert "scenario horizon_zero_dawn.builtin_benchmark.measure_seconds: must be above 0, is 0" in p
    assert "scenario horizon_zero_dawn.builtin_benchmark.launch_args: must be a list, is text" in p
    assert "suite stream-check.scenarios[0].reps: must be at least 1, is 0" in p


def test_readout_is_a_typed_check(repo):
    log = {"what": "DLAA through DLSS 310", "type": "log", "log": "proton", "pattern": r"DLSS.*310\.\d+"}
    change(repo, HZD_CONFIG, readout=[log])
    assert problems(repo) == []
    change(repo, HZD_CONFIG, readout=[
        "DLSS indicator shows version 310",                                   # the old free text
        {"what": "x", "type": "log", "log": "dxvk", "pattern": "("},
        {"what": "x", "type": "screenshot", "region": [0, 0, 10], "pattern": "x"},
        {"what": "x", "type": "ocr"},
    ])
    p = problems(repo)
    where = "config horizon-zero-dawn-dlaa-cap60.readout"
    assert f"{where}[0]: must be a mapping, is text" in p
    assert f"{where}[1].log: must be one of proton, ngx, game; is 'dxvk'" in p
    assert any(x.startswith(f"{where}[1].pattern: not a regular expression") for x in p)
    assert f"{where}[2]: a screenshot check needs `reference`" in p
    assert f"{where}[2]: `pattern` belongs to a log check, this is a screenshot check" in p
    assert f"{where}[2].region: needs at least 4 item(s)" in p
    assert f"{where}[3].type: must be one of log, screenshot; is 'ocr'" in p


def test_a_reference_image_is_part_of_the_config_version(repo):
    ref = "readouts/horizon_zero_dawn/dlss-310-2560x1600.png"
    shot = {"what": "DLSS indicator: 310, 2560x1600", "type": "screenshot", "region": [0, 0, 600, 40], "reference": ref}
    change(repo, HZD_CONFIG, readout=[shot])
    assert problems(repo) == [f"config horizon-zero-dawn-dlaa-cap60: {ref} does not exist"]
    (repo / ref).parent.mkdir(parents=True)
    (repo / ref).write_bytes(b"one")
    assert problems(repo) == []
    v1 = specs.load(repo)["config"]["horizon-zero-dawn-dlaa-cap60"].version
    (repo / ref).write_bytes(b"two")
    assert specs.load(repo)["config"]["horizon-zero-dawn-dlaa-cap60"].version != v1
    change(repo, HZD_CONFIG, readout=[dict(shot, reference="../outside.png")])
    assert problems(repo) == ["config horizon-zero-dawn-dlaa-cap60: ../outside.png must be a path inside the repo's "
                              "readouts/ folder"]


def test_streams(repo):
    change(repo, "streams/no-stream.yaml", fps=60)
    change(repo, "streams/moonlight-5pro-1600p-35mbit.yaml", client="legion-5", codec="h265", bitrate_kbps=None)
    p = problems(repo)
    assert "stream no-stream: `fps` needs a client (client is empty: no stream)" in p
    assert "stream moonlight-5pro-1600p-35mbit: missing `bitrate_kbps`" in p
    assert "stream moonlight-5pro-1600p-35mbit.codec: must be one of H.264, HEVC, AV1; is 'h265'" in p
    change(repo, "streams/no-stream.yaml", fps=None)
    change(repo, "streams/moonlight-5pro-1600p-35mbit.yaml", codec="HEVC", bitrate_kbps=35000)
    assert problems(repo) == []          # whether this machine serves the client is the run's check, not lint's
    change(repo, "streams/moonlight-5pro-1600p-35mbit.yaml", client="Legion_5")
    assert problems(repo) == ["stream moonlight-5pro-1600p-35mbit: client 'Legion_5' must be kebab-case"]


def test_suite_lists_a_scenario_once(repo):
    item = {"id": "horizon_zero_dawn.builtin_benchmark", "reps": 1}
    change(repo, "suites/stream-check.yaml", scenarios=[item, item, {"id": "cyberpunk_2077.builtin_benchmark", "reps": 1}])
    assert problems(repo) == ["suite stream-check: lists horizon_zero_dawn.builtin_benchmark more than once"]


def test_broken_yaml_is_a_spec_error(repo):
    (repo / "games/horizon_zero_dawn.yaml").write_text("description: [unclosed\n")
    with pytest.raises(specs.SpecError, match="not valid yaml"):
        specs.load(repo)


CP_CONFIG = "configs/cyberpunk-2077-rt-ultra-dlss-auto-cap60.yaml"
PRESET = "presets/cyberpunk_2077/rt-ultra-dlss-auto-cap60.json"


def test_the_preset_is_in_the_repo_and_in_the_config_version(repo):
    c = specs.load(repo)["config"]["cyberpunk-2077-rt-ultra-dlss-auto-cap60"]
    assert list(c.files) == [PRESET] and c.files[PRESET]
    p = repo / PRESET
    p.write_text(p.read_text().replace('"value": "Ultra"', '"value": "Psycho"', 1))
    after = specs.load(repo)["config"]["cyberpunk-2077-rt-ultra-dlss-auto-cap60"]
    assert after.version != c.version and after.data == c.data
    p.write_text("{not json")
    assert problems(repo) == [f"config cyberpunk-2077-rt-ultra-dlss-auto-cap60: {PRESET} is not JSON "
                              "(Expecting property name enclosed in double quotes: line 1 column 2 (char 1))"]


def test_a_preset_outside_the_repo_is_refused(repo):
    change(repo, CP_CONFIG, preset_file="~/bench/presets/cp2077-QhU.json")
    assert problems(repo) == ["config cyberpunk-2077-rt-ultra-dlss-auto-cap60: ~/bench/presets/cp2077-QhU.json must be "
                              "a path inside the repo's presets/ folder"]
