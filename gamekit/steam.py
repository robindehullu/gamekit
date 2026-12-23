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


def leftovers_command(app_id: int) -> list[str]:
    """Ends the Wine helpers that outlive a closed game (explorer, tabtip, services, ...). Steam starts every launch in a
    systemd scope of its own, app-steam-app<app id>-<pid>.scope, so this reaches that game's launches and nothing else.
    The helpers keep their X connections: about 15 per Horizon launch, of the 256 an X server allows. A full server
    lets no game open a window."""
    return ["systemctl", "--user", "kill", "--signal=KILL", f"app-steam-app{app_id}-*.scope"]


class Desktop:
    """The real desktop: Steam, its log, the processes and the clock. Tests pass a fake with the same methods."""

    def launch(self, app_id: int, args: list[str]) -> None:
        subprocess.Popen(["steam", "-applaunch", str(app_id), *args], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def kill(self, patterns: list[str]) -> None:
        for p in patterns:
            subprocess.run(["pkill", "-KILL", "-f", p], check=False)     # exit 1 = nothing matched

    def stop_leftovers(self, app_id: int) -> None:
        subprocess.run(leftovers_command(app_id), check=False, capture_output=True)   # it fails when none is left

    def steam_log(self) -> str:
        return site_config.path("steam", "console_log").read_text(errors="ignore")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.time()


CLOSE_SECONDS = 150.0       # how long Steam may take to log the game removed
CLOSE_RETRY_SECONDS = 3.0


class GameAlreadyRunning(RuntimeError):
    pass


class GameDidNotClose(RuntimeError):
    pass


def refuse_if_running(desktop, app_id: int) -> None:
    """A game that already runs may be someone's game in progress: a driver never touches it."""
    if game_running(desktop.steam_log(), app_id):
        raise GameAlreadyRunning(f"Steam says app {app_id} is running; close it from its menu first")


def close(desktop, app_id: int, processes: list[str]) -> None:
    """Kill the game and what its launch left, until Steam logs it removed (a launch before that is dropped); then
    the helpers that outlive it."""
    patterns = close_patterns(app_id, processes)
    t0 = desktop.clock()
    while True:
        desktop.kill(patterns)
        if not game_running(desktop.steam_log(), app_id):
            desktop.stop_leftovers(app_id)
            return
        if desktop.clock() - t0 > CLOSE_SECONDS:
            raise GameDidNotClose(f"Steam still lists app {app_id} after {CLOSE_SECONDS:.0f} s; the player's files "
                                  "are left in the run folder's *-before-* backups")
        desktop.sleep(CLOSE_RETRY_SECONDS)
