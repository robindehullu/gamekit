"""The environment a game is launched with for one pass.

gamekit launches through Steam (`steam -applaunch`), so it cannot pass variables itself. The game's Steam launch option
runs `~/bench/bin/game-wrap.sh <env file> %command%`, which sources that file first; the file's path per game is in
site.toml, `[launch_env_files]`. For a pass the driver writes the config's `env` into that file, plus MangoHud's
variables when the scenario's frames come from MangoHud, and puts the file from before the pass back afterwards (or
removes it, when there was none): the player's own launches use it too.

Proof that the file was used: MangoHud writes its log only when the wrapper exported MANGOHUD=1, so a pass without a
new MangoHud log was not launched with this file (see the `menu` driver).
"""
import shlex
import shutil
from pathlib import Path

MANGOHUD_KEYS = ("MANGOHUD", "MANGOHUD_CONFIGFILE")


class EnvConflict(ValueError):
    pass


def mangohud(conf: Path, log_dir: Path) -> dict[str, str]:
    """Write a MangoHud config that logs every frame to log_dir from the first frame on, and shows nothing on screen;
    return the variables that make MangoHud read it."""
    log_dir.mkdir(parents=True, exist_ok=True)
    conf.write_text(f"output_folder={log_dir}\nlog_interval=0\nautostart_log=1\nlog_duration=0\nno_display=1\n"
                    "fps_limit=0\n")
    return {"MANGOHUD": "1", "MANGOHUD_CONFIGFILE": str(conf)}


def text(variables: dict[str, str], what: str) -> str:
    lines = [f"# Written by gamekit for {what}; the file from before the pass is put back when it ends."]
    lines += [f"export {k}={shlex.quote(str(v))}" for k, v in variables.items()]
    return "\n".join(lines) + "\n"


def write(env_file: Path, variables: dict[str, str], backup: Path, what: str) -> None:
    """Keep env_file in backup (when it exists), then write the variables over it."""
    if env_file.exists():
        shutil.copy2(env_file, backup)
    env_file.write_text(text(variables, what))


def restore(env_file: Path, backup: Path) -> None:
    if backup.exists():
        shutil.copyfile(backup, env_file)
    else:
        env_file.unlink(missing_ok=True)


def merge(config_env: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    clash = sorted(set(config_env) & set(extra))
    if clash:
        raise EnvConflict(f"the config sets {clash}, which the driver sets itself")
    return {**extra, **config_env}
