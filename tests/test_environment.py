import json
import struct

import pytest

from gamekit import cli, environment, paths, site_config

from conftest import migrated

ACF = '''"AppState"
{
	"appid"		"1151640"
	"name"		"Horizon Zero Dawn"
	"installdir"		"Horizon Zero Dawn"
	"buildid"		"18736222"
	"InstalledDepots"
	{
		"1151641"
		{
			"manifest"		"123"
		}
	}
}
'''


def fake_dll(version: tuple[int, int, int, int]) -> bytes:
    a, b, c, d = version
    return b"MZ" + b"\0" * 100 + environment.VS_FIXEDFILEINFO + struct.pack("<3I", 0x10000, a << 16 | b, c << 16 | d) + b"\0" * 40


@pytest.fixture
def library(repo, tmp_path, monkeypatch):
    """A fake Steam library with Horizon Zero Dawn installed, where the temporary repo's site.toml names it; nvidia-smi
    and the commands are replaced, so the test reads nothing of this machine."""
    lib = repo / "machine" / "steam_library"
    apps = lib / "steamapps"
    (apps / "common" / "Horizon Zero Dawn").mkdir(parents=True)
    (apps / "appmanifest_1151640.acf").write_text(ACF)
    (apps / "compatdata" / "1151640").mkdir(parents=True)
    (apps / "compatdata" / "1151640" / "version").write_text("11.0-100\n")
    (apps / "common" / "Horizon Zero Dawn" / "nvngx_dlss.dll").write_bytes(fake_dll((310, 9, 1, 0)))
    site_config._read.cache_clear()
    commands = {"iwgetid": "02:00:00:00:00:01", "dpkg-query": "0.6.9.1-2build1"}
    monkeypatch.setattr(environment, "_command", lambda *args: commands[args[0]])
    monkeypatch.setattr(environment.readings, "gpu_inventory",
                        lambda timeout=20: [{"name": "NVIDIA GeForce RTX 3090", "driver": "620.73"}])
    monkeypatch.setattr(environment.readings, "cpu_model", lambda: "Fake CPU 9000")
    monkeypatch.setattr(environment.readings, "meminfo_mib", lambda: {"MemTotal": 64000})
    monkeypatch.setattr(environment.readings, "power_state", lambda: None)          # a desktop: no supplies
    monkeypatch.setattr(environment.readings, "platform_profile", lambda: None)
    yield lib
    site_config._read.cache_clear()


HZD = {"horizon_zero_dawn": {"steam_app_id": 1151640}}


def test_capture(library):
    snap = environment.capture(HZD)
    assert snap["gpu"] == [{"name": "NVIDIA GeForce RTX 3090", "driver": "620.73"}]
    assert snap["wifi_bssid"] == "02:00:00:00:00:01"
    assert snap["mangohud"] == "0.6.9.1-2build1"
    assert snap["kernel"]
    assert snap["hardware_readings"]["commit"] is not None
    assert snap["games"] == {"horizon_zero_dawn": {"steam_build_id": "18736222", "proton": "11.0-100",
                                                   "dlss": {"nvngx_dlss.dll": "310.9.1.0"}}}
    assert snap["machine"] == "desktop" and snap["cpu"] == "Fake CPU 9000" and snap["ram_total_mib"] == 64000
    assert snap["power"] is None and snap["platform_profile"] is None
    assert snap["site"]["machine"]["hold"] == "desk" and snap["site"]["stream_host"]["clients"] == ["legion-5pro"]
    assert "history" not in snap["site"] and "stream_client" not in snap["site"]


def test_capture_on_a_laptop(library, laptop, monkeypatch):
    battery = {"ac_online": True, "batteries": [{"name": "BAT0", "capacity_pct": 90, "status": "Charging"}]}
    monkeypatch.setattr(environment.readings, "power_state", lambda: battery)
    monkeypatch.setattr(environment.readings, "platform_profile", lambda: "performance")
    snap = environment.capture(HZD)
    assert snap["machine"] == "laptop" and snap["power"] == battery and snap["platform_profile"] == "performance"
    assert snap["wifi_bssid"] is None                          # site.toml names no Wi-Fi interface
    assert set(snap["site"]) == {"machine", "steam", "launch_env_files"}


def test_a_game_steam_does_not_list_is_an_error(library):
    with pytest.raises(environment.NotInstalled, match="Steam app 1091500 is not installed"):
        environment.capture({"cyberpunk_2077": {"steam_app_id": 1091500}})


def test_without_association_or_dlss(library, monkeypatch):
    monkeypatch.setattr(environment, "_command", lambda *args: {"iwgetid": "00:00:00:00:00:00"}.get(args[0]))
    (library / "steamapps/common/Horizon Zero Dawn/nvngx_dlss.dll").unlink()
    snap = environment.capture(HZD)
    assert snap["wifi_bssid"] is None and snap["mangohud"] is None
    assert snap["games"]["horizon_zero_dawn"]["dlss"] == {}


def test_store_keeps_one_row_per_snapshot(library):
    con = migrated(paths.db_path())
    snap = environment.capture(HZD)
    with con:
        first = environment.store(con, snap)
        assert environment.store(con, snap) == first
        snap["wifi_bssid"] = "aa:bb:cc:dd:ee:ff"                 # another access point: another environment
        assert environment.store(con, snap) != first
    rows = con.execute("SELECT hash, snapshot_json FROM environment ORDER BY id").fetchall()
    assert len(rows) == 2 and rows[1][0] == environment.snapshot_hash(json.loads(rows[1][1]))


def test_cli_environment_reads_only(library, capsys):
    assert cli.main(["environment", "-g", "horizon_zero_dawn"]) == 0
    out = capsys.readouterr().out
    assert '"steam_build_id": "18736222"' in out and "hash " in out
    assert not paths.db_path().exists()
    assert cli.main(["environment", "-g", "nope"]) == 1


def test_dll_version_of_a_file_without_one(tmp_path):
    p = tmp_path / "x.dll"
    p.write_bytes(b"MZ" + b"\0" * 64)
    assert environment.dll_version(p) is None
