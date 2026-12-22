"""The one way in: `gamekit <command>`."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import (client, code_state, dashboard, db, desk, drivers, environment, frames, gaming_hold, history, metrics,
               migrations, paths, recompute, runner, runqueue, site_config, specs, steam, stream, sync)
from .collectors import mangohud, moonlight


def cmd_lint(a):
    problems = specs.lint(specs.load())
    for p in problems:
        print(p)
    print(f"{len(problems)} problem(s)" if problems else "clean")
    return 1 if problems else 0


def cmd_list(a):
    for kind, group in specs.load().items():
        print(f"{kind}s:")
        for s in group.values():
            desc = s.data.get("title") or s.data.get("description") or ""
            print(f"  {s.name:45} {s.version}  {desc[:70]}")
    return 0


def cmd_sync(a):
    con = db.connect(paths.db_path())
    sync.run(con, paths.root(), force=a.force)
    return 0


def cmd_migrate(a):
    path = paths.db_path()
    st = migrations.status(path)
    if a.status:
        print(f"{path}: schema {st['version']}, this code: schema {st['latest']}")
        for version, title in st["pending"]:
            print(f"  pending {version}: {title}")
        return 0
    if st["version"] > st["latest"]:
        raise db.SchemaMismatch(path, st["version"], st["latest"])
    if path.exists() and st["pending"]:
        print(f"backup: {migrations.backup(path)}")
    con = db.open_raw(path)
    try:
        done = migrations.migrate(con)
    finally:
        con.close()
    if not done:
        print(f"schema {migrations.LATEST}: up to date")
    return 0


def dry_run_checks(a, sp):
    """What a real run would check before it plays, each with its result; reads only."""
    path, root = paths.db_path(), paths.root()
    print("checks a real run makes:")
    profile = sp["stream"][a.stream]
    try:
        con = db.connect(path, readonly=True)
    except db.SchemaMismatch as e:
        print(f"  database: refuses: {e}")
        parts = None
    else:
        print("  database: ok")
        parts = sync.due(con, root)
        if profile.data["client"] is None:
            print("  stream: none opened")
        else:
            try:
                runner.require_stream(profile, root)
                runner.require_client_free(con, root, profile)
            except (stream.StreamNotSetUp, stream.ClientBusy) as e:
                print(f"  stream: refuses: {e}")
            else:
                print(f"  stream: one per pass on {profile.data['client']}, which must serve it: start the run there "
                      f"with `gamekit client run`")
        con.close()
    if parts is None:
        print("  sync: not checked (no database to compare with)")
    elif not parts:
        print("  sync: ok")
    elif a.sync:
        print(f"  sync: due ({', '.join(parts)}); --sync syncs first")
    else:
        print(f"  sync: refuses: {sync.SyncDue(parts)}")
    if not gaming_hold.configured():
        print("  gaming hold: none on this machine ([machine] hold = \"none\")")
    else:
        try:
            gaming_hold.require()
        except gaming_hold.GamingNotHeld as e:
            print(f"  gaming hold: refuses: {e}")
        else:
            print("  gaming hold: ok")
    try:
        runner.Machine().require_power()
    except runner.OnBattery as e:
        print(f"  power: refuses: {e}")
    else:
        print("  power: ok")
    if a.queue_item is None and runqueue.working(root):
        print("  queue: refuses: `gamekit queue work` is working; `gamekit queue add` queues this run")
    elif runner.run_busy(root):
        print("  other run: refuses: another `gamekit run` is playing")
    else:
        print("  other run: none")
    code = code_state.code_state()
    if code["dirty"]:
        print(f"  code: uncommitted changes ({code['diff_sha'][:12]}); the run records commit {code['commit']} + them")
    else:
        print(f"  code: commit {code['commit']}, clean")


def cmd_run(a):
    sp = specs.load()
    specs.require_clean(sp)
    passes = specs.plan(sp, a.suite, a.config, a.stream)
    for p in passes:
        tag = "warm-up" if p["warmup"] else f"pass {p['rep']}"
        print(f"{p['scenario']}@{p['scenario_version']}  {p['config']}@{p['config_version']}  "
              f"{p['stream']}@{p['stream_version']}  {tag}")
    print(f"{len(passes)} passes")
    if a.dry_run:
        dry_run_checks(a, sp)
        return 0
    if a.queue_item is None:
        runqueue.require_not_working(paths.root())
    runner.require_no_run(paths.root())
    con = db.connect(paths.db_path())
    if a.sync:
        sync.run(con, paths.root())
    else:
        sync.require(con, paths.root())
    gaming_hold.require()
    runner.Machine().require_power()
    runner.require_stream(sp["stream"][a.stream], paths.root())
    runner.require_client_free(con, paths.root(), sp["stream"][a.stream])
    if a.detach:
        con.close()
        return detach(a, sp)
    on_start = None
    if a.queue_item is not None:
        on_start = lambda run_id: runqueue.set_run_id(paths.root(), a.queue_item, run_id)   # noqa: E731
    run_id = runner.run(con, paths.root(), sp, a.suite, a.stream, passes, on_start=on_start)
    print(f"run {run_id}: done")
    return 0


def detach(a, sp):
    """Start the run checked above in its own session, so no SSH connection holds it; print where its output goes
    and the stream's client as JSON (what `gamekit client run` reads)."""
    root = paths.root()
    log = root / "data" / "detached" / f"{time.strftime('%Y%m%d-%H%M%S')}-{a.suite}-{a.stream}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    who = sp["stream"][a.stream].data["client"]
    if who is not None:
        box = stream.Mailbox(root, who)
        (box.dir / "detached.pid").unlink(missing_ok=True)      # an earlier run's: the client would read it as dead
        box.post({"want": "start", "log": log.relative_to(root).as_posix()})
    argv = [sys.executable, "-m", "gamekit.cli", "run", "-s", a.suite, *sum((["-c", c] for c in a.config), []),
            "-t", a.stream]
    with open(log, "w") as out:
        child = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True)
    if who is not None:
        (stream.Mailbox(root, who).dir / "detached.pid").write_text(str(child.pid))
    print(json.dumps({"client": who, "log": log.relative_to(root).as_posix(), "pid": child.pid}))
    return 0


def cmd_queue_add(a):
    item = runqueue.add(paths.root(), specs.load(), a.suite, a.config, a.stream, a.notes)
    print(f"queue item {item['id']}: {item['suite']} x {', '.join(item['configs'])} x {item['stream']}, waiting")
    return 0


def cmd_queue_list(a):
    root = paths.root()
    q = runqueue.read(root)
    w = q["worker"]
    if runqueue.working(root) and w:
        print(f"worker: pid {w['pid']} since {w['started']}, hold: {w['hold']}"
              + (f", waiting for {w['waiting_for']}" if w.get("waiting_for") else ""))
    else:
        print("worker: not working (`gamekit queue work` plays the waiting items)")
    for x in q["items"]:
        run = f" run {x['run_id']}" if x["run_id"] is not None else ""
        print(f"  {x['id']:>4} {x['state']:8} {x['suite']} x {', '.join(x['configs'])} x {x['stream']}{run}"
              + (f"  ({x['notes']})" if x["notes"] else ""))
    if not q["items"]:
        print("  (empty)")
    return 0


def cmd_queue_remove(a):
    runqueue.remove(paths.root(), a.id)
    print(f"queue item {a.id}: removed")
    return 0


def cmd_queue_work(a):
    return runqueue.work(paths.root())


def cmd_client_run(a):
    return client.run(a.suite, a.config, a.stream, sync=a.sync)


def cmd_client_request(a):
    """The client's current request as JSON, with its run's status from the database; for `gamekit client run`."""
    box = stream.Mailbox(paths.root(), a.client)
    req = box.request()
    if req.get("want") == "start":
        pid_file = box.dir / "detached.pid"
        pid = int(pid_file.read_text()) if pid_file.exists() else None
        req["alive"] = pid is None or _alive(pid)       # no pid yet: the desktop is starting it
        if not req["alive"]:
            lines = (paths.root() / req["log"]).read_text(errors="ignore").splitlines()
            req["log_tail"] = "\n".join(lines[-20:])
    elif req.get("run") is not None:
        con = db.connect(paths.db_path(), readonly=True)
        row = con.execute("SELECT status, error FROM run WHERE id = ?", (req["run"],)).fetchone()
        con.close()
        req["run_status"], req["run_error"] = row if row else (None, None)
    print(json.dumps(req))
    return 0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def cmd_client_report(a):
    """Store the client's report (JSON on stdin) for request `seq` of run `run`."""
    p = stream.Mailbox(paths.root(), a.client).put_report(a.run, a.seq, json.loads(sys.stdin.read()))
    print(p.relative_to(paths.root()).as_posix())
    return 0


def cmd_recompute(a):
    if a.dry_run:
        con = db.connect(paths.db_path(), readonly=True)
        print(f"{len(recompute.missing(con))} pass(es) have no metrics at {metrics.VERSION}")
        return 0
    con = db.connect(paths.db_path())
    done = recompute.run(con, paths.root())
    print(f"{done['added']} metric row(s) added at {metrics.VERSION}"
          + (f"; {len(done['too_few_frames'])} pass(es) have too few frames" if done["too_few_frames"] else ""))
    return 0


def cmd_import_history(a):
    path, root = paths.db_path(), paths.root()
    if a.dry_run:
        con = db.connect(path, readonly=True, behind_ok=True) if path.exists() else None
        have = db.schema_version(con) if con is not None else None
        if have is not None and have < migrations.LATEST:
            print(f"note: {path} is at schema {have}: a real import needs `gamekit migrate` "
                  f"(schema {migrations.LATEST}) first")
    else:
        con = db.connect(path)
    try:
        n = history.run(con, root, a.source, a.dry_run)
    finally:
        if con is not None:
            con.close()
    if a.dry_run:
        print(f"dry run: nothing written ({n['already']} run(s) imported before, {n['skipped']} file(s) left out)")
    else:
        print(f"{n['runs']} run(s) with {n['passes']} pass(es) imported; {n['already']} imported before")
    return 0


def cmd_environment(a):
    sp = specs.load()
    names = a.game or sorted(sp["game"])
    unknown = [g for g in names if g not in sp["game"]]
    if unknown:
        raise specs.SpecError(f"unknown game(s) {', '.join(unknown)}; games/ has {', '.join(sorted(sp['game']))}")
    snap = environment.capture({g: sp["game"][g].data for g in names})
    print(json.dumps(snap, indent=1, sort_keys=True))
    print(f"hash {environment.snapshot_hash(snap)}")
    return 0


def cmd_dashboard(a):
    db.connect(paths.db_path(), readonly=True).close()     # a missing or old database stops it here, not per page
    port = a.port if a.port is not None else site_config.value("dashboard", "port")
    server = dashboard.make_server(port)
    print(f"gamekit dashboard on http://127.0.0.1:{server.server_port} (database {paths.db_path()}, read-only);"
          f" from another device: ssh -L {port}:127.0.0.1:{port} <this machine>", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_metrics(a):
    p = Path(a.file)
    frames = json.loads(p.read_text()) if p.suffix == ".json" else mangohud.frames(p, a.start, a.end)
    print(json.dumps(dict(metrics_version=metrics.VERSION, **metrics.compute(frames)), indent=1))
    return 0


def cmd_moonlight_stats(a):
    print(json.dumps(moonlight.read(Path(a.file)), indent=1))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gamekit", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lint", help="check the spec files").set_defaults(f=cmd_lint)
    sub.add_parser("list", help="games, scenarios, configs, streams and suites with their versions").set_defaults(f=cmd_list)
    sy = sub.add_parser("sync", help="record the current spec versions in the database, when the specs changed")
    sy.add_argument("--force", action="store_true", help="sync even when nothing changed since the last sync")
    sy.set_defaults(f=cmd_sync)
    mg = sub.add_parser("migrate", help="create the database, or bring it to this code's schema (backs it up first)")
    mg.add_argument("--status", action="store_true", help="show the schema and the pending steps; change nothing")
    mg.set_defaults(f=cmd_migrate)
    r = sub.add_parser("run", help="play a suite's passes and store them (on AC; with `desk on --gaming` where "
                                    "[machine] hold is \"desk\")")
    r.add_argument("-s", "--suite", required=True)
    r.add_argument("-c", "--config", required=True, action="append", help="one per game in the suite")
    r.add_argument("-t", "--stream", required=True, help="stream profile, e.g. no-stream")
    r.add_argument("--sync", action="store_true", help="sync first when a sync is due (otherwise the run refuses)")
    r.add_argument("--dry-run", action="store_true", help="show the passes and the checks; change nothing")
    r.add_argument("--detach", action="store_true", help="check, then run in the background with the output in "
                                                         "data/detached/ (how `gamekit client run` starts a run)")
    r.add_argument("--queue-item", type=int, help=argparse.SUPPRESS)    # set by `gamekit queue work` only
    r.set_defaults(f=cmd_run)
    qu = sub.add_parser("queue", help="runs without a stream waiting for the GPU; `queue work` takes the gaming hold, "
                                      "plays them and releases it")
    qsub = qu.add_subparsers(dest="queue_cmd", required=True)
    qa = qsub.add_parser("add", help="queue a run (checked now: names, and a stream profile without a client)")
    qa.add_argument("-s", "--suite", required=True)
    qa.add_argument("-c", "--config", required=True, action="append", help="one per game in the suite")
    qa.add_argument("-t", "--stream", default="no-stream", help="a stream profile without a client (default: no-stream)")
    qa.add_argument("--notes")
    qa.set_defaults(f=cmd_queue_add)
    qsub.add_parser("list", help="the items and the worker; reads only").set_defaults(f=cmd_queue_list)
    qr = qsub.add_parser("remove", help="take a waiting item out of the queue")
    qr.add_argument("id", type=int)
    qr.set_defaults(f=cmd_queue_remove)
    qsub.add_parser("work", help="take the gaming hold (`desk on --gaming`, waiting for evalkit's running suite), play "
                                 "every waiting item, release the hold if it took it, exit").set_defaults(f=cmd_queue_work)
    cl = sub.add_parser("client", help="stream runs: run on a client, and the desktop's side of its mailbox")
    csub = cl.add_subparsers(dest="client_cmd", required=True)
    cr = csub.add_parser("run", help="on a stream client: start a stream run on the desktop and serve its stream")
    cr.add_argument("-s", "--suite", required=True)
    cr.add_argument("-c", "--config", required=True, action="append", help="one per game in the suite")
    cr.add_argument("-t", "--stream", required=True, help="a stream profile with this client")
    cr.add_argument("--sync", action="store_true", help="sync on the desktop first when a sync is due")
    cr.set_defaults(f=cmd_client_run)
    cq = csub.add_parser("request", help="on the desktop: a client's current stream request, as JSON; reads only")
    cq.add_argument("client")
    cq.set_defaults(f=cmd_client_request)
    cp = csub.add_parser("report", help="on the desktop: store a client's report (JSON on stdin) for a request")
    cp.add_argument("client")
    cp.add_argument("run", type=int)
    cp.add_argument("seq", type=int)
    cp.set_defaults(f=cmd_client_report)
    rc = sub.add_parser("recompute", help="add the metric rows this code's metrics version is missing, from the "
                                          "stored frame times")
    rc.add_argument("--dry-run", action="store_true", help="count the passes without metrics; change nothing")
    rc.set_defaults(f=cmd_recompute)
    ih = sub.add_parser("import-history", help="import the results of the scripts before gamekit (imports/<source>.yaml),"
                                               " each old run once, as provenance imported:<source>")
    ih.add_argument("source", nargs="*", help="a table of imports/ (default: all of them)")
    ih.add_argument("--dry-run", action="store_true", help="read and check every source, show what would be written;"
                                                           " change nothing")
    ih.set_defaults(f=cmd_import_history)
    da = sub.add_parser("dashboard", help="serve gamekit's pages on 127.0.0.1 (runs, comparisons, passes); reads only")
    da.add_argument("--port", type=int, help="default: site.toml [dashboard] port")
    da.set_defaults(f=cmd_dashboard)
    m = sub.add_parser("metrics", help="frame-time metrics of a MangoHud csv or a frames .json list")
    m.add_argument("file")
    m.add_argument("--start", type=float, default=0, help="seconds into the log (MangoHud only)")
    m.add_argument("--end", type=float, default=float("inf"))
    m.set_defaults(f=cmd_metrics)
    ev = sub.add_parser("environment", help="the environment snapshot a run would record (driver, Proton, game builds, "
                                            "DLSS DLLs, MangoHud, kernel, access point); reads only")
    ev.add_argument("-g", "--game", action="append", help="a game of games/ (default: all)")
    ev.set_defaults(f=cmd_environment)
    ms = sub.add_parser("moonlight-stats", help="the statistics block of a Moonlight log")
    ms.add_argument("file")
    ms.set_defaults(f=cmd_moonlight_stats)
    a = ap.parse_args(argv)
    try:
        return a.f(a)
    except (specs.SpecError, db.SchemaMismatch, migrations.UnfinishedRuns, sync.SyncDue, environment.NotInstalled,
            gaming_hold.GamingNotHeld, site_config.SiteConfigError, frames.FramesChanged, drivers.PassFailed,
            history.ImportTableError, history.SourceMismatch,
            steam.GameAlreadyRunning, steam.GameDidNotClose, stream.StreamDidNotOpen, stream.ClientBusy,
            stream.NoRequest, client.DesktopUnreachable, client.DesktopRefused, client.MoonlightFailed,
            client.MoonlightRunning, client.NotAStream,
            client.NoWeston, runner.RunBusy, runqueue.QueueError, runqueue.QueueWorking,
            desk.HoldNotTaken, db.MachineMismatch, runner.OnBattery, stream.StreamNotSetUp) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
