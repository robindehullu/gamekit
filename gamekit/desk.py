"""Taking and releasing the gaming hold for gamekit's queue by calling `desk` (DESIGN.md, "The queue"). Only
`gamekit queue work` calls this; `gamekit run` never takes or releases the hold, it checks it (gamekit/gaming_hold.py).

`desk on --gaming` ([gaming_hold] desk in site.toml) holds evalkit's queue, waits for its running suite to finish (never
--now), unloads the models and starts Steam. When the desktop session is not up it needs sudo; the call has no
terminal (its own session, stdin closed), so sudo cannot ask and desk fails instead: the queue never types a password.
`desk off --gaming` closes Steam and resumes only what desk itself held.

The queue releases only a hold it took itself: a hold that was there before it started (someone ran
`desk on --gaming` by hand) stays. And it never releases while Steam lists a game as running: `desk off --gaming`
closes Steam, and a game that is not in a menu must not be closed (CLAUDE.md).
"""
import subprocess
from pathlib import Path

from . import gaming_hold, site_config, steam

TOOK, WAS_HELD, NOT_NEEDED = "took", "was held", "not needed"


class HoldNotTaken(RuntimeError):
    """`desk on --gaming` failed, or ran and the hold still does not hold."""


class HoldKept(RuntimeError):
    """The queue took the hold but did not release it (a game runs, or `desk off --gaming` failed)."""


class Desk:
    """The real `desk`. Tests pass a fake with the same method."""

    def call(self, args: list[str], out: Path) -> int:
        """Run `desk <args>` with no terminal, its output appended to out; its exit code. Ctrl-C stops it too."""
        with open(out, "a") as f:
            p = subprocess.Popen([str(site_config.path("gaming_hold", "desk")), *args], stdin=subprocess.DEVNULL, stdout=f,
                                 stderr=subprocess.STDOUT, start_new_session=True)
            try:
                return p.wait()
            except KeyboardInterrupt:
                p.terminate()       # its own session: Ctrl-C did not reach it
                p.wait()
                raise


def take(desk, out: Path, log=print) -> str:
    """Make sure the hold holds: TOOK when this call took it with `desk on --gaming`, WAS_HELD when it held already.
    NOT_NEEDED on a machine without a hold ([machine] hold = "none"): desk is not called.
    HoldNotTaken when desk fails or the hold still does not hold after it; what desk held is released again then."""
    if not gaming_hold.configured():
        log("gaming hold: none on this machine ([machine] hold = \"none\")")
        return NOT_NEEDED
    if gaming_hold.why_not_held() is None:
        log("gaming hold: held already (by hand); the queue leaves it held when it is done")
        return WAS_HELD
    log(f"gaming hold: `desk on --gaming` (it waits for evalkit's running suite; output in {out})")
    try:
        code = desk.call(["on", "--gaming"], out)
    except KeyboardInterrupt:
        _undo(desk, out, log)
        raise
    why = gaming_hold.why_not_held()
    if code == 0 and why is None:
        log("gaming hold: taken")
        return TOOK
    _undo(desk, out, log)
    raise HoldNotTaken(
        (f"`desk on --gaming` failed (exit {code}; see {out}). With the desktop session down it needs sudo, which "
         "the queue never types: run `desk on --gaming` by hand, then `gamekit queue work` again")
        if code != 0 else f"`desk on --gaming` ran but the hold does not hold: {why}")


def _undo(desk, out: Path, log) -> None:
    """Release what a failed or interrupted `desk on --gaming` held; a failure here is said, not raised, so the
    reason the hold was not taken is the error the caller sees."""
    try:
        release(desk, out, log)
    except HoldKept as e:
        log(f"gaming hold: {e}")


def running_games() -> list[int]:
    """The app ids Steam's console log lists as running (steam.game_running)."""
    log = site_config.path("steam", "console_log").read_text(errors="ignore")
    return sorted({int(app) for _, app in steam.EVENT.findall(log) if steam.game_running(log, int(app))})


def release(desk, out: Path, log=print) -> None:
    """`desk off --gaming`, unless Steam lists a game as running (HoldKept, nothing called) or desk fails (HoldKept)."""
    games = running_games()
    if games:
        raise HoldKept(f"Steam lists app(s) {', '.join(map(str, games))} as running, so the hold stays (`desk off "
                       "--gaming` would close Steam): close the game from its menu, then run `desk off --gaming`")
    log("gaming hold: `desk off --gaming`")
    code = desk.call(["off", "--gaming"], out)
    if code != 0:
        raise HoldKept(f"`desk off --gaming` failed (exit {code}; see {out}): evalkit's queue may still be held")
    log("gaming hold: released")
