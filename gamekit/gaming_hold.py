"""Whether `desk on --gaming` holds evalkit's queue, so a game run has the GPU (DESIGN.md). It only reads: a run never
takes or releases the hold; only `gamekit queue work` does, by calling desk (gamekit/desk.py).

Only a machine whose site.toml says `[machine] hold = "desk"` has a hold; on one with `hold = "none"` nothing shares
the GPU and the hold always holds. The setting is explicit: a desktop whose [gaming_hold] goes missing is a site.toml
error, never a machine without a hold.

`desk` keeps its state in a folder, [gaming_hold] desk_state_dir in site.toml. `desk on --gaming` writes
`on` there as its last step, once the queue is held, the running suite has finished, llama-swap's model is unloaded
and nothing else uses the GPU; `desk off` removes it. The hold itself lives in evalkit's queue file, [gaming_hold]
evalkit_run_queue: `paused` is true while it holds, and no item may be `running` (an item `desk on --gaming --now`
stopped is `paused`). The queue file's format is evalkit's (evalkit/runqueue.py).
"""
import json
from pathlib import Path

from . import site_config

ON = "on"


class GamingNotHeld(RuntimeError):
    """evalkit's queue is not held by `desk on --gaming`: a run would share the GPU with a model."""


def configured(root: Path | None = None) -> bool:
    """Whether this machine has a gaming hold ([machine] hold = "desk"). Without one, a run needs no hold and the
    dashboard's compute notice leaves the hold out."""
    return site_config.hold(root) == "desk"


def why_not_held(root: Path | None = None) -> str | None:
    """Why `desk on --gaming` does not hold evalkit's queue, None when it holds it with nothing running, or when this
    machine has no hold."""
    if not configured(root):
        return None
    state = site_config.path("gaming_hold", "desk_state_dir", root)
    queue_file = site_config.path("gaming_hold", "evalkit_run_queue", root)
    if not (state / ON).is_file():
        return f"gaming mode is off (no {state / ON}): run `desk on --gaming` first"
    if not queue_file.is_file():
        return (f"no evalkit queue at {queue_file}, so nothing shows it is held: check [gaming_hold] evalkit_run_queue in "
                "site.toml")
    queue = json.loads(queue_file.read_text())
    if queue.get("paused") is not True:
        return (f"evalkit's queue is not held ({queue_file}: paused is {queue.get('paused')!r}) although "
                f"{state / ON} exists: run `desk on --gaming` again")
    running = [item["id"] for item in queue.get("items", []) if item.get("state") == "running"]
    if running:
        return f"evalkit queue item(s) {', '.join(map(str, running))} are running: wait for them, or `desk on --gaming --now`"
    return None


def require(root: Path | None = None):
    """GamingNotHeld unless `desk on --gaming` is on and evalkit's queue is held with nothing running."""
    why = why_not_held(root)
    if why is not None:
        raise GamingNotHeld(why)
