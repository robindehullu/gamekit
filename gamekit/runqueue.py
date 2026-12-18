"""gamekit's queue: runs without a stream waiting their turn, worked off by `gamekit queue work` (DESIGN.md, "The queue").

  gamekit queue add -s SUITE -c CONFIG [-c CONFIG ...] [-t no-stream] [--notes ...]
  gamekit queue list | remove ID
  gamekit queue work          # takes the hold, plays every waiting item in order, releases the hold, exits

The queue is data/queue.json, edited under data/queue.lock. An item is one `gamekit run`: a suite, a config per game
and a stream profile without a client. A stream run starts on its client (`gamekit client run`) and is never queued:
the client has to be in its desktop session to show Moonlight.

`work` holds WORKER_LOCK while it works, so one worker at a time, and a `gamekit run` started by hand refuses while it
holds it (QueueWorking). It takes the gaming hold through `desk` (gamekit/desk.py; nothing on a machine whose
[machine] hold is "none"), then plays the waiting items one by
one, each as `gamekit run ... --sync --queue-item ID` with its output in data/logs/queue-item-<id>.log, and records the
run's id in the item as soon as the run row exists. An item whose run fails ends the work: the rest wait, since a
driver that lost the screen must not be followed by another launch. When nothing waits any more (or the work ends
early, Ctrl-C included) it releases the hold if it took it, and exits. No worker stays behind to take the GPU from
evalkit later.

Item states: waiting, running, done, failed (the run exited non-zero: its log and run say why), stopped (Ctrl-C).
"""
import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import db, desk, runner, specs

QUEUE_FILE = Path("data") / "queue.json"
QUEUE_LOCK = Path("data") / "queue.lock"
WORKER_LOCK = Path("data") / "queue-worker.lock"
LOG_DIR = Path("data") / "logs"
OUTSIDE_RUN_POLL_SECONDS = 20       # how often the worker looks whether a run started by hand has ended


class QueueError(RuntimeError):
    """A queue command that cannot be done as asked (an unknown item, a stream profile with a client)."""


class QueueWorking(RuntimeError):
    """`gamekit queue work` is working: it has the gaming hold and plays its items."""


@contextlib.contextmanager
def edit(root: Path):
    """Read the queue, let the caller change it, write it back; all under QUEUE_LOCK."""
    (root / QUEUE_LOCK).parent.mkdir(parents=True, exist_ok=True)
    with open(root / QUEUE_LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        q = read(root)
        yield q
        tmp = (root / QUEUE_FILE).with_suffix(".tmp")
        tmp.write_text(json.dumps(q, indent=1))
        os.replace(tmp, root / QUEUE_FILE)


def read(root: Path) -> dict:
    """The queue as it is now; reads only (the file is replaced whole, so it is never half written)."""
    f = root / QUEUE_FILE
    q = json.loads(f.read_text()) if f.exists() else {}
    q.setdefault("items", [])
    q.setdefault("next_id", 1)
    q.setdefault("worker", None)
    return q


def working(root: Path) -> bool:
    """Whether a worker holds WORKER_LOCK now. Reads only."""
    try:
        f = open(root / WORKER_LOCK)
    except FileNotFoundError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def require_not_working(root: Path) -> None:
    if working(root):
        raise QueueWorking("`gamekit queue work` is working (it has the gaming hold); add the run to the queue with "
                           "`gamekit queue add`, or wait for the queue to finish")


def add(root: Path, sp: dict, suite: str, configs: list[str], stream: str, notes: str | None = None) -> dict:
    """Queue a run; the new item. The plan is checked now (specs.plan), so a wrong name fails here, not later."""
    specs.plan(sp, suite, configs, stream)
    client = sp["stream"][stream].data["client"]
    if client is not None:
        raise QueueError(f"stream profile {stream} opens a stream on {client}: start it there with "
                         "`gamekit client run`; the queue takes runs without a stream")
    with edit(root) as q:
        item = {"id": q["next_id"], "suite": suite, "configs": list(configs), "stream": stream, "notes": notes,
                "added": db.now(), "state": "waiting", "started": None, "ended": None, "run_id": None,
                "exit_code": None, "log": None}
        q["items"].append(item)
        q["next_id"] += 1
    return item


def remove(root: Path, item_id: int) -> None:
    """Take a waiting item out of the queue. Items that ran stay, with their run."""
    with edit(root) as q:
        item = _item(q, item_id)
        if item["state"] != "waiting":
            raise QueueError(f"item {item_id} is {item['state']}, not waiting: only a waiting item can be removed")
        q["items"].remove(item)


def set_run_id(root: Path, item_id: int, run_id: int) -> None:
    """Record the run an item started (called by `gamekit run --queue-item`)."""
    with edit(root) as q:
        _item(q, item_id)["run_id"] = run_id


def _item(q: dict, item_id: int) -> dict:
    for x in q["items"]:
        if x["id"] == item_id:
            return x
    raise QueueError(f"no queue item {item_id}")


class Runs:
    """Plays one item as its own `gamekit run` process. Tests pass a fake with the same method."""

    def play(self, root: Path, item: dict, out: Path) -> int:
        argv = [sys.executable, "-m", "gamekit.cli", "run", "-s", item["suite"],
                *sum((["-c", c] for c in item["configs"]), []), "-t", item["stream"], "--sync",
                "--queue-item", str(item["id"])]
        with open(out, "a") as f:
            p = subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 env={**os.environ, "GAMEKIT_ROOT": str(root)})
            try:
                return p.wait()
            except KeyboardInterrupt:
                p.wait()        # same process group: it got the Ctrl-C too, and ends its run 'stopped'
                raise


def _set_worker(root: Path, **fields) -> None:
    with edit(root) as q:
        q["worker"] = None if not fields else {**(q["worker"] or {}), **fields}


def _next_waiting(root: Path) -> dict | None:
    return next((x for x in read(root)["items"] if x["state"] == "waiting"), None)


def _update(root: Path, item_id: int, **fields) -> None:
    with edit(root) as q:
        _item(q, item_id).update(fields)


def work(root: Path, the_desk=None, runs=None, log=print, sleep=time.sleep) -> int:
    """Take the hold, play every waiting item, release the hold; 0 when every item ran and the hold is as it was,
    1 otherwise. QueueWorking when another worker works; desk.HoldNotTaken when the hold could not be taken."""
    the_desk = the_desk or desk.Desk()
    runs = runs or Runs()
    (root / WORKER_LOCK).parent.mkdir(parents=True, exist_ok=True)
    with open(root / WORKER_LOCK, "w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise QueueWorking("another `gamekit queue work` is working") from None
        if _next_waiting(root) is None:
            log("queue: nothing waiting")
            return 0
        (root / LOG_DIR).mkdir(parents=True, exist_ok=True)
        desk_log = root / LOG_DIR / f"queue-desk-{time.strftime('%Y%m%d-%H%M%S')}.log"
        _set_worker(root, pid=os.getpid(), started=db.now(), hold="taking", desk_log=desk_log.relative_to(root).as_posix())
        try:
            return _work(root, the_desk, runs, log, sleep, desk_log)
        finally:
            _set_worker(root)


def _work(root, the_desk, runs, log, sleep, desk_log) -> int:
    hold = desk.take(the_desk, desk_log, log)
    _set_worker(root, hold=hold)
    ok = True
    try:
        while (item := _next_waiting(root)) is not None:
            while runner.run_busy(root):
                _set_worker(root, waiting_for="a run started by hand")
                log(f"queue: a run started by hand is playing; item {item['id']} waits")
                sleep(OUTSIDE_RUN_POLL_SECONDS)
            _set_worker(root, waiting_for=None)
            ok = _play(root, item, runs, log)
            if not ok:
                log("queue: the work ends here; the other items wait")
                break
    finally:
        if hold == desk.TOOK:
            _set_worker(root, hold="releasing")
            try:
                desk.release(the_desk, desk_log, log)
            except desk.HoldKept as e:
                log(f"queue: {e}")
                ok = False
    return 0 if ok else 1


def _play(root: Path, item: dict, runs, log) -> bool:
    out = root / LOG_DIR / f"queue-item-{item['id']}.log"
    _update(root, item["id"], state="running", started=db.now(), log=out.relative_to(root).as_posix())
    log(f"queue: item {item['id']}: {item['suite']} x {', '.join(item['configs'])} x {item['stream']} "
        f"(output in {out.relative_to(root)})")
    try:
        code = runs.play(root, item, out)
    except KeyboardInterrupt:
        _update(root, item["id"], state="stopped", ended=db.now())
        raise
    _update(root, item["id"], state="done" if code == 0 else "failed", ended=db.now(), exit_code=code)
    log(f"queue: item {item['id']}: " + ("done" if code == 0 else f"failed (exit {code}; see {out.relative_to(root)})"))
    return code == 0
