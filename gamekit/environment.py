"""What a run ran on, beyond the code and the specs: one snapshot, stored once per distinct content in `environment`
(by the sha256 of its JSON), and referenced by run.environment_id.

What a snapshot holds:
  machine            [machine] name in site.toml (also in run.machine)
  site               the site.toml values a run depends on (site_config.snapshot): site.toml is not in git, so the
                     run keeps them itself
  gpu                the card and its driver (hardware_readings.readings.gpu_inventory: name, driver, VRAM, power
                     limit, PCIe, VBIOS); None without nvidia drivers
  cpu                the CPU's model name (/proc/cpuinfo)
  ram_total_mib      the RAM the kernel sees
  power              {ac_online, batteries} (readings.power_state); None on a machine with neither (a desktop)
  platform_profile   the ACPI platform profile (balanced, performance, ...); None when the firmware has none
  kernel             the running kernel's release
  mangohud           the installed MangoHud package's version (dpkg); None when it is not installed that way
  wifi_bssid         the access point [machine] wifi_interface is associated with, lowercase; None when it is not,
                     or site.toml names no interface
  hardware_readings  commit, dirty and diff sha of the hardware-readings checkout gamekit imports (its own repo)
  games              per game of the run:
    steam_build_id   Steam's build id of the installed game (steamapps/appmanifest_<app id>.acf in [steam] library)
    proton           the Proton version that last ran the game's prefix (steamapps/compatdata/<app id>/version)
    dlss             {path in the game's folder: file version} of every nvngx_dlss*.dll there (super resolution, ray
                     reconstruction, frame generation); {} when the game ships none
A game Steam does not list in the library is an error (NotInstalled), not an empty value: a run of it cannot start.
"""
import hashlib
import json
import platform
import re
import shutil
import struct
import subprocess
from pathlib import Path

import hardware_readings
from hardware_readings import readings

from . import code_state, site_config

DLSS_DLLS = "nvngx_dlss*.dll"
VS_FIXEDFILEINFO = b"\xbd\x04\xef\xfe"    # the signature that starts a PE file's fixed version block, little-endian
MANGOHUD_PACKAGE = "mangohud"
HARDWARE_READINGS_CODE = ("hardware_readings", "pyproject.toml")


class NotInstalled(RuntimeError):
    """Steam's library has no manifest for the game: it is not installed there."""


def _command(*args) -> str | None:
    """A command's output, stripped; None when the command is missing, fails or prints nothing."""
    if shutil.which(args[0]) is None:
        return None
    r = subprocess.run(args, capture_output=True, text=True, timeout=20)
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def acf_value(text: str, key: str) -> str | None:
    """The first `"key"  "value"` pair of a Steam .acf (KeyValues) file."""
    m = re.search(rf'^\s*"{re.escape(key)}"\s+"([^"]*)"', text, re.MULTILINE | re.IGNORECASE)
    return m.group(1) if m else None


def dll_version(path: Path) -> str | None:
    """The file version (a.b.c.d) in a Windows DLL's version resource; None when it has none."""
    data = path.read_bytes()
    i = data.rfind(VS_FIXEDFILEINFO)
    if i < 0 or i + 16 > len(data):
        return None
    _, _, ms, ls = struct.unpack_from("<4I", data, i)
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


def game_state(library: Path, app_id: int) -> dict:
    """Build id, Proton version and DLSS DLL versions of one installed game (see the module docstring)."""
    manifest = library / "steamapps" / f"appmanifest_{app_id}.acf"
    if not manifest.is_file():
        raise NotInstalled(f"Steam app {app_id} is not installed in {library} (no {manifest.name})")
    text = manifest.read_text(errors="replace")
    installdir = acf_value(text, "installdir")
    if not installdir:
        raise NotInstalled(f"{manifest} names no installdir")
    folder = library / "steamapps" / "common" / installdir
    proton = library / "steamapps" / "compatdata" / str(app_id) / "version"
    return {
        "steam_build_id": acf_value(text, "buildid"),
        "proton": proton.read_text().strip() if proton.is_file() else None,
        "dlss": {p.relative_to(folder).as_posix(): dll_version(p) for p in sorted(folder.rglob(DLSS_DLLS))},
    }


def wifi_bssid(interface: str) -> str | None:
    out = _command("iwgetid", interface, "--ap", "--raw")
    if out is None or set(out) <= set("0:"):
        return None
    return out.lower()


def capture(games: dict[str, dict], root: Path | None = None) -> dict:
    """The snapshot for a run of `games` ({name: game spec data}); reads only."""
    library = site_config.path("steam", "library", root)
    return {
        "machine": site_config.machine(root),
        "site": site_config.snapshot(root),
        "gpu": readings.gpu_inventory(),
        "cpu": readings.cpu_model(),
        "ram_total_mib": readings.meminfo_mib()["MemTotal"],
        "power": readings.power_state(),
        "platform_profile": readings.platform_profile(),
        "kernel": platform.release(),
        "mangohud": _command("dpkg-query", "--show", "--showformat=${Version}", MANGOHUD_PACKAGE),
        "wifi_bssid": (wifi_bssid(site_config.value("machine", "wifi_interface", root))
                       if site_config.has("machine", "wifi_interface", root=root) else None),
        "hardware_readings": code_state.code_state(Path(hardware_readings.__file__).resolve().parent.parent,
                                                   HARDWARE_READINGS_CODE),
        "games": {name: game_state(library, data["steam_app_id"]) for name, data in sorted(games.items())},
    }


def snapshot_hash(snapshot: dict) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def store(con, snapshot: dict) -> int:
    """The id of the environment row holding this snapshot, added when no row has its hash. The caller holds the
    transaction (it is written with the run that uses it)."""
    h = snapshot_hash(snapshot)
    con.execute("INSERT OR IGNORE INTO environment (hash, snapshot_json) VALUES (?, ?)",
                (h, json.dumps(snapshot, sort_keys=True)))
    return con.execute("SELECT id FROM environment WHERE hash = ?", (h,)).fetchone()[0]
