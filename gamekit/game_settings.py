"""The game's settings file for one pass: the config's `preset_file` (the whole file), then the config's `settings`
written into it, by the game's `settings_format`. Every pass starts from the preset, so no pass inherits another's
changes or the player's.

- `ini`: `Key = value` lines (Horizon Zero Dawn's graphicsconfig.ini). A setting must match exactly one line.
- `cyberpunk_json`: the preset only; a change has to set both `value` and `index`, which is not written yet.
"""
import re
from pathlib import Path


class SettingNotFound(ValueError):
    pass


class SettingsNotSupported(NotImplementedError):
    pass


class NoPreset(ValueError):
    pass


def text(settings_format: str, preset: str, settings: dict) -> str:
    if not settings:
        return preset
    if settings_format != "ini":
        raise SettingsNotSupported(f"writing `settings` into a {settings_format} file is not built; "
                                   "put the change in the preset instead")
    out = preset
    for key, value in settings.items():
        out, n = re.subn(rf"(?m)^({re.escape(key)}[ \t]*=[ \t]*)([^\s;]+)", lambda m: m.group(1) + _ini(value), out)
        if n != 1:
            raise SettingNotFound(f"setting {key}: {n} lines match in the preset, need exactly 1")
    return out


def write(settings_format: str, config: dict, root: Path, dest: Path) -> None:
    """Write the config's settings over dest. A config with `settings` needs a `preset_file` to write them into."""
    if not config.get("preset_file"):
        if config.get("settings"):
            raise NoPreset("a config with `settings` needs a `preset_file` to write them into")
        return
    preset = (root / config["preset_file"]).read_bytes().decode()
    dest.write_bytes(text(settings_format, preset, config.get("settings") or {}).encode())


def _ini(value) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)
