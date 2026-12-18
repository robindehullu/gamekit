"""`gamekit run`: play a run's passes one by one and write each as it ends (DESIGN.md, porting plan step 4).

A run is one suite x one config per game x one stream profile. `run` writes:
  run     one row, status 'running' before the first pass, then 'done', 'error' (a pass failed, the gaming hold went,
          a bug) or 'stopped' (Ctrl-C), with the environment snapshot and the code state
  pass    one row per pass as it ends, warm-ups included (warmup 1). A pass the driver could not measure
          (drivers.PassFailed, or Steam refusing to start or close the game) is stored with status 'error' and its
          message, and the run stops there: a driver that lost track of the screen must not go on clicking.
  frames  the measured frame times, data/frames/<run id>/<scenario>-rep<rep>.json, with their sha256 in the pass row
  metric  the pass's metrics at this code's metrics version (gamekit/recompute.py)

Before each pass, `run` checks that `desk on --gaming` still holds evalkit's queue (the pass refuses otherwise) and
lets the GPU cool to COOL_TO_C, for at most COOL_MAX_SECONDS (the old Horizon script's rule). During the pass the
hardware sampler runs; the pass keeps its summary and its samples over the measured seconds. The GPU's processes are
read before the launch and after the close, so another program on the GPU shows in the pass (other_load_json).

A pass that played can still be invalid; it is stored with the reason, never left out:
  - a readout check of its config did not run (DESIGN.md, "Prove the setting is active");
  - fewer frames than metrics.MIN_FRAMES (no metric row);
  - no hardware readings for the measured seconds (the sampler stopped, or has no sample there).

A stream profile with a client makes every pass a stream pass (gamekit/stream.py, DESIGN.md "Stream runs"): after
the cool-down the run asks the client to open the stream and waits for the session in Sunshine's log, the driver
plays, and the run asks the client to close it; the pass stores the stream's account in stream_json, and a stream
that did not hold makes it invalid. A stream that does not open is the pass's error and ends the run, like a driver
failure. One stream run per client at a time (stream.ClientBusy, checked before the run row is written).

One run at a time on the desktop, from the queue or not: a run holds RUN_LOCK from its checks to its end (RunBusy).
"""
import contextlib
import fcntl
import json
import subprocess
import time
from pathlib import Path

from hardware_readings import readings
from hardware_readings.sampler import NoSamples, Sampler

from . import code_state, db, drivers, environment, frames, gaming_hold, metrics, recompute, site_config, steam
from .stream import Link, Mailbox, StreamDidNotOpen

COOL_TO_C = 60              # GPU temperature a pass starts at, as the old Horizon script waited for
COOL_MAX_SECONDS = 45       # it waits no longer: the temperature at the start is in the pass's notes
COOL_POLL_SECONDS = 3

PASS_FAILURES = (drivers.PassFailed, steam.GameAlreadyRunning, steam.GameDidNotClose, StreamDidNotOpen)
RUN_LOCK = Path("data") / "run.lock"


class RunBusy(RuntimeError):
    """Another run is playing on this desktop: two runs would share the GPU and the screen."""


@contextlib.contextmanager
def one_run(root: Path):
    """Hold RUN_LOCK while the block runs; RunBusy when another run holds it. The lock goes with the process."""
    path = root / RUN_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunBusy("another `gamekit run` is playing on this desktop; wait for it to end") from None
        yield


def run_busy(root: Path) -> bool:
    """Whether a run holds RUN_LOCK now. Reads only: no lock file means no run ever started here."""
    try:
        f = open(root / RUN_LOCK)
    except FileNotFoundError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def require_no_run(root: Path) -> None:
    if run_busy(root):
        raise RunBusy("another `gamekit run` is playing on this desktop; wait for it to end")


class Machine:
    """The desktop as `run` sees it: the gaming hold, the environment, the hardware sampler, the GPU's temperature
    and processes, and the clock. Tests pass a fake with the same methods."""

    def require_hold(self) -> None:
        gaming_hold.require()

    def environment(self, games: dict[str, dict]) -> dict:
        return environment.capture(games)

    def sampler(self) -> Sampler:
        return Sampler(cpu_chip=site_config.value("host", "cpu_chip"))

    def gpu_temp_c(self) -> float:
        return readings.gpu_load_sample()["temp_c"]

    def gpu_processes(self) -> dict:
        used, procs = readings.gpu_processes()
        return {"vram_used_mib": used, "processes": [{"pid": pid, "type": typ, "name": name, "mib": mib}
                                                     for pid, typ, name, mib in procs]}

    def sunshine_log(self) -> str:
        return site_config.path("host", "sunshine_log").read_text(errors="ignore")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.time()


def run_status(con, run_id: int) -> str | None:
    row = con.execute("SELECT status FROM run WHERE id = ?", (run_id,)).fetchone()
    return row[0] if row else None


def require_client_free(con, root: Path, profile) -> None:
    """stream.ClientBusy when the stream profile's client serves a run that is still running."""
    if profile.data["client"] is not None:
        Mailbox(root, profile.data["client"]).require_free(lambda r: run_status(con, r))


def cool_down(machine) -> dict:
    """Wait until the GPU is at COOL_TO_C or COOL_MAX_SECONDS have passed; what it waited and the temperature."""
    t0 = machine.clock()
    temp = machine.gpu_temp_c()
    while temp > COOL_TO_C and machine.clock() - t0 < COOL_MAX_SECONDS:
        machine.sleep(COOL_POLL_SECONDS)
        temp = machine.gpu_temp_c()
    return {"waited_seconds": round(machine.clock() - t0, 1), "gpu_temp_c": temp, "cool": temp <= COOL_TO_C}


def run(con, root: Path, sp: dict, suite: str, stream: str, passes: list[dict], machine=None, play=None,
        log=print, on_start=None) -> int:
    """Play `passes` (specs.plan of the same suite and stream) and write them; the run's id. The caller has checked
    the specs, the sync and the gaming hold. A pass failure, a lost hold or a bug ends the run with status 'error' and
    is raised; Ctrl-C ends it 'stopped'. on_start(run_id) is called once the run row exists (the queue records it).
    RunBusy when another run plays."""
    with one_run(root):
        return _run(con, root, sp, suite, stream, passes, machine, play, log, on_start)


def _run(con, root, sp, suite, stream, passes, machine, play, log, on_start) -> int:
    machine = machine or Machine()
    play = play or drivers.play
    profile = sp["stream"][stream]
    require_client_free(con, root, profile)
    games = sorted({sp["scenario"][p["scenario"]].data["game"] for p in passes})
    snapshot = machine.environment({g: sp["game"][g].data for g in games})
    code = code_state.code_state()
    if code["dirty"]:
        log(f"warning: gamekit's code has uncommitted changes; this run records commit {code['commit']}"
            f" + changes {code['diff_sha'][:12]}")
    env_id = environment.store(con, snapshot)
    run_id = con.execute(
        "INSERT INTO run (suite, suite_version, stream, stream_version, environment_id, git_commit, git_dirty,"
        " git_diff_sha, started, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running')",
        (suite, sp["suite"][suite].version, stream, sp["stream"][stream].version, env_id, code["commit"],
         code["dirty"], code["diff_sha"], db.now())).lastrowid
    con.commit()
    if on_start is not None:
        on_start(run_id)
    link = Link(root, run_id, profile, machine, log) if profile.data["client"] is not None else None
    log(f"run {run_id}: {len(passes)} passes; files in data/runs/{run_id}/"
        + (f"; a stream per pass on {link.client}" if link else ""))
    status, error = "error", None
    try:
        for i, p in enumerate(passes, 1):
            machine.require_hold()
            _pass(con, root, sp, run_id, p, machine, play, log, f"[{i}/{len(passes)}]", link)
        status = "done"
    except KeyboardInterrupt:
        status, error = "stopped", "stopped by the user (Ctrl-C)"
        raise
    except BaseException as e:
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        con.execute("UPDATE run SET ended = ?, status = ?, error = ? WHERE id = ?", (db.now(), status, error, run_id))
        con.commit()
        if link:
            link.end(status)
    return run_id


def _pass(con, root: Path, sp: dict, run_id: int, p: dict, machine, play, log, counter: str, link=None) -> None:
    scenario = sp["scenario"][p["scenario"]]
    config = sp["config"][p["config"]]
    game = sp["game"][scenario.data["game"]]
    pass_dir = root / "data" / "runs" / str(run_id) / p["scenario"]
    pass_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{counter} {p['scenario']} {'warm-up' if p['warmup'] else 'pass'} rep {p['rep']}"
    row = dict(run_id=run_id, scenario=p["scenario"], scenario_version=p["scenario_version"], config=p["config"],
               config_version=p["config_version"], rep=p["rep"], warmup=int(p["warmup"]))

    cool = cool_down(machine)
    log(f"{tag}: GPU at {cool['gpu_temp_c']:.0f} C after {cool['waited_seconds']:.0f} s; "
        + ("opening the stream" if link else "playing"))
    notes = {"cooldown": cool}
    sampler = None

    def failed(e):
        if sampler is not None:
            try:
                sampler.stop()
            except (OSError, subprocess.TimeoutExpired):
                pass                # the pass failed already; its own error is the one stored
        if link:
            link.close()            # stop whatever the client started; the report is not judged
        _insert(con, dict(row, status="error", error=f"{type(e).__name__}: {e}", notes_json=json.dumps(notes)))
        con.commit()
        log(f"{tag}: error: {e}")

    if link:
        try:
            notes["stream"] = link.open()
        except StreamDidNotOpen as e:
            failed(e)
            raise
        log(f"{tag}: stream open; playing")
    before = machine.gpu_processes()
    sampler = machine.sampler()
    sampler.start()
    try:
        result = play(scenario.data, game.data, config.data, pass_dir, p["rep"])
    except PASS_FAILURES as e:
        failed(e)
        raise

    invalid = []
    hw = None
    try:
        sampler.stop()
    except (OSError, subprocess.TimeoutExpired) as e:
        invalid.append(f"the hardware sampler stopped: {type(e).__name__}: {e}")
    else:
        hw = _hardware(sampler, result.wall_start, result.wall_end)
        if hw is None:
            invalid.append("no hardware sample in the measured seconds")
    after = machine.gpu_processes()
    stream_json = None
    if link:
        stream_json, stream_invalid = link.judge(link.close(), result.wall_start, result.wall_end, pass_dir, p["rep"])
        invalid += stream_invalid
    unchecked = result.notes.get("readout_unchecked") or []
    if unchecked:
        invalid.append(f"readout checks not run: {'; '.join(unchecked)}")
    try:
        values = metrics.compute(result.frames_ms)
    except metrics.TooFewFrames as e:
        values = None
        invalid.append(f"too few frames: {e}")

    frames_path, sha = frames.write(root, run_id, p["scenario"], p["rep"], result.frames_ms)
    pass_id = _insert(con, dict(
        row, status="ok", wall_start=result.wall_start, wall_end=result.wall_end, frames_path=frames_path,
        frames_sha256=sha, proof_path=result.proof.relative_to(root).as_posix(),
        hw_json=json.dumps(hw) if hw is not None else None,
        other_load_json=json.dumps({"gpu_before": before, "gpu_after": after}),
        stream_json=json.dumps(stream_json) if stream_json is not None else None,
        invalid_reason="; ".join(invalid) or None, notes_json=json.dumps({**result.notes, **notes})))
    if values is not None:
        recompute.store(con, pass_id, values)
    con.commit()
    if values is None:
        log(f"{tag}: invalid: {'; '.join(invalid)}")
    else:
        log(f"{tag}: {values['avg']} fps avg, 1% low {values['low1']}, >33 ms {values['over33']}, "
            f"max {values['max_ms']} ms" + (f"; invalid: {'; '.join(invalid)}" if invalid else ""))


def _hardware(sampler, t0: float, t1: float) -> dict | None:
    """The sampler's summary and its samples over the measured seconds; None when it has none there."""
    try:
        summary = sampler.summary(t0, t1)
    except NoSamples:
        return None
    return {"summary": summary, "samples": [r for r in sampler.rows if t0 <= r["t"] <= t1]}


def _insert(con, row: dict) -> int:
    cols = ", ".join(row)
    return con.execute(f"INSERT INTO pass ({cols}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values())).lastrowid
