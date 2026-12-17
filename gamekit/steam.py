"""What Steam's console log says about a game, and the one place gamekit launches and closes games through Steam.

Steam logs `Game process added`, `updated` and `removed` per app id. A game counts as running from its last `added`
or `updated` until a `removed`; a launch made before Steam has logged the removal is dropped by Steam.
"""
import re
import subprocess
import time

from . import site_config

EVENT = re.compile(r"Game process (added|updated|removed) ?: AppID (\d+)")


def game_running(log: str, app_id: int) -> bool:
    events = [kind for kind, app in EVENT.findall(log) if int(app) == app_id]
    return bool(events) and events[-1] != "removed"


def close_patterns(app_id: int, processes: list[str]) -> list[str]:
    """`pkill -f` patterns for everything a Proton launch of this app leaves: the game's own processes, Steam's
    reaper, the runtime container for this app id, and Proton's wineserver (any wineserver: one game runs at a
    time)."""
    return [*processes, f"AppId={app_id}", f"SteamLinuxRuntime.*{app_id}", f"pressure-vessel.*{app_id}", "wineserver"]


class Desktop:
    """The real desktop: Steam, its log, the processes and the clock. Tests pass a fake with the same methods."""

    def launch(self, app_id: int, args: list[str]) -> None:
        subprocess.Popen(["steam", "-applaunch", str(app_id), *args], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def kill(self, patterns: list[str]) -> None:
        for p in patterns:
            subprocess.run(["pkill", "-KILL", "-f", p], check=False)     # exit 1 = nothing matched

    def steam_log(self) -> str:
        return site_config.path("host", "steam_console_log").read_text(errors="ignore")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.time()
