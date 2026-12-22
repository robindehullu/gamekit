"""Whether `desk on --gaming` holds evalkit's queue, so a game run has the GPU (DESIGN.md). It only reads: a run never
takes or releases the hold; only `gamekit queue work` does, by calling desk (gamekit/desk.py).

Only a machine whose site.toml says `[machine] hold = "desk"` has a hold; on one with `hold = "none"` nothing shares
the GPU and the hold always holds. The setting is explicit: a desktop whose [gaming_hold] goes missing is a site.toml
error, never a machine without a hold.

`desk` keeps its state in a folder, [gaming_hold] desk_state_dir in site.toml. `desk on --gaming` writes
`on` there as its last step, once the queue is held, the running suite has finished, llama-swap's model is unloaded
and nothing else uses the GPU; `desk off` removes it. The hold itself lives in evalkit's database, read through
evalkit's own read-only command `evalkit queue list --json` ([gaming_hold] evalkit is that `evalkit`), never its
files and never an import of evalkit: `paused` is true while it holds, no item may be `running` (an item
`desk on --gaming --now` stopped is `paused`) and no evalkit process may hold the GPU (`gpu`, evalkit's GPU lease: a
run started by hand outside the queue holds it too). The JSON's shape is evalkit's (`runqueue.status`).
"""
import json
import subprocess
from pathlib import Path

from . import site_config

ON = "on"
EVALKIT_ARGS = ("queue", "list", "--json")
EVALKIT_TIMEOUT_S = 30   # evalkit waits up to 60 s for a locked database; the dashboard's notice should not


class GamingNotHeld(RuntimeError):
    """evalkit's queue is not held by `desk on --gaming`: a run would share the GPU with a model."""


class QueueUnreadable(RuntimeError):
    """`evalkit queue list --json` gave no queue: evalkit is not where site.toml says, it hung, or it refused (for
    example a database `evalkit migrate` has not brought up to date). Nothing then shows that the queue is held."""


def configured(root: Path | None = None) -> bool:
    """Whether this machine has a gaming hold ([machine] hold = "desk"). Without one, a run needs no hold and the
    dashboard's compute notice leaves the hold out."""
    return site_config.hold(root) == "desk"


def evalkit_queue(root: Path | None = None) -> dict:
    """evalkit's queue as `evalkit queue list --json` prints it; QueueUnreadable when evalkit gives none."""
    evalkit = site_config.path("gaming_hold", "evalkit", root)
    cmd = f"{evalkit} {' '.join(EVALKIT_ARGS)}"
    try:
        p = subprocess.run([str(evalkit), *EVALKIT_ARGS], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=EVALKIT_TIMEOUT_S)
    except FileNotFoundError:
        raise QueueUnreadable(f"no evalkit at {evalkit}: check [gaming_hold] evalkit in site.toml") from None
    except subprocess.TimeoutExpired:
        raise QueueUnreadable(f"`{cmd}` gave no answer in {EVALKIT_TIMEOUT_S} s") from None
    if p.returncode != 0:
        said = p.stderr.strip().splitlines()[-1:] or ["no message"]
        raise QueueUnreadable(f"`{cmd}` failed (exit {p.returncode}): {said[0]}")
    return json.loads(p.stdout)


def why_not_held(root: Path | None = None) -> str | None:
    """Why `desk on --gaming` does not hold evalkit's queue, None when it holds it with nothing running, or when this
    machine has no hold."""
    if not configured(root):
        return None
    state = site_config.path("gaming_hold", "desk_state_dir", root)
    if not (state / ON).is_file():
        return f"gaming mode is off (no {state / ON}): run `desk on --gaming` first"
    try:
        queue = evalkit_queue(root)
    except QueueUnreadable as e:
        return f"can't read evalkit's queue, so nothing shows it is held: {e}"
    if queue["paused"] is not True:
        return (f"evalkit's queue is not held (paused is {queue['paused']!r}) although {state / ON} exists: run "
                "`desk on --gaming` again")
    running = [item["id"] for item in queue["items"] if item["state"] == "running"]
    if running:
        return f"evalkit queue item(s) {', '.join(map(str, running))} are running: wait for them, or `desk on --gaming --now`"
    gpu = queue["gpu"]
    if gpu is not None:
        return (f"an evalkit process holds the GPU ({gpu['purpose']}, pid {gpu['holder_pid']}): wait for it to end, "
                "or `desk on --gaming` again, which waits for it")
    return None


def require(root: Path | None = None):
    """GamingNotHeld unless `desk on --gaming` is on and evalkit's queue is held with nothing running."""
    why = why_not_held(root)
    if why is not None:
        raise GamingNotHeld(why)
