"""The one way in: `gamekit <command>`."""
import argparse
import json
import sys
from pathlib import Path

from . import db, drivers, environment, gaming_hold, metrics, migrations, paths, site_config, specs, sync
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


def dry_run_checks(a):
    """What a real run would check before it plays, each with its result; reads only."""
    path, root = paths.db_path(), paths.root()
    print("checks a real run makes:")
    try:
        con = db.connect(path, readonly=True)
    except db.SchemaMismatch as e:
        print(f"  database: refuses: {e}")
        parts = None
    else:
        print("  database: ok")
        parts = sync.due(con, root)
        con.close()
    if parts is None:
        print("  sync: not checked (no database to compare with)")
    elif not parts:
        print("  sync: ok")
    elif a.sync:
        print(f"  sync: due ({', '.join(parts)}); --sync syncs first")
    else:
        print(f"  sync: refuses: {sync.SyncDue(parts)}")
    try:
        gaming_hold.require()
    except gaming_hold.GamingNotHeld as e:
        print(f"  gaming hold: refuses: {e}")
    else:
        print("  gaming hold: ok")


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
        dry_run_checks(a)
        return 0
    con = db.connect(paths.db_path())
    if a.sync:
        sync.run(con, paths.root())
    else:
        sync.require(con, paths.root())
    gaming_hold.require()
    try:
        sc = sp["scenario"][passes[0]["scenario"]]
        drivers.play(sc.data, {}, {}, Path("."), 0)
    except drivers.DriverNotPorted as e:
        print(e, file=sys.stderr)
        return 2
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
    r = sub.add_parser("run", help="run a suite (drivers not ported yet: use --dry-run)")
    r.add_argument("-s", "--suite", required=True)
    r.add_argument("-c", "--config", required=True, action="append", help="one per game in the suite")
    r.add_argument("-t", "--stream", required=True, help="stream profile, e.g. no-stream")
    r.add_argument("--sync", action="store_true", help="sync first when a sync is due (otherwise the run refuses)")
    r.add_argument("--dry-run", action="store_true", help="show the passes and the checks; change nothing")
    r.set_defaults(f=cmd_run)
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
            gaming_hold.GamingNotHeld, site_config.SiteConfigError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
