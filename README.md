# gamekit

Game benchmarks for the desktop (RTX 3090, i5-14400F), played locally or streamed to a laptop through
Sunshine/Moonlight: versioned scenarios, game configs, stream profiles and suites, with every result in one SQLite
database (`data/gamekit.sqlite`). It is the sibling of evalkit (`~/bench/evalkit`, local LLMs) and follows the same
rules: results are append-only, everything that can change a number is versioned, and metrics are recomputed from
the stored frame times, never typed in.

Design and concepts: [DESIGN.md](DESIGN.md). Names: [NAMING.md](NAMING.md). Rules for agents: [CLAUDE.md](CLAUDE.md).

## Status (2026-12-18)

Scaffold. What works now: the spec files, their schemas and checks (`lint`), version hashes (a config's include its
preset and reference images), the database and its numbered migrations (`migrate`), recording the spec versions
(`sync`, skipped when nothing changed), the checks `run` makes before it plays (database, sync, `desk --gaming` hold),
the code state and the environment snapshot a run records (`environment`), the frame-time metrics (ported from
`~/bench/bin/benchlib.py`), the MangoHud, Moonlight and Cyberpunk results readers, and the `cli` driver that plays one
Cyberpunk benchmark pass, and the `menu` driver that plays one Horizon Zero Dawn benchmark pass through its menus,
and `run`, which plays a suite's passes and writes the run, its passes, their frame times and
metrics, and `recompute`, which adds the metrics a new metrics version is missing, and stream runs: `gamekit client run` on
the 5 Pro starts the run on the desktop and opens a fresh hidden Moonlight stream for every pass, which the desktop
checks in Sunshine's log (all tested against fakes; no real run is in the database yet, and gamekit is not installed
on the 5 Pro yet), and `import-history`, which imports the results of the scripts before gamekit from the tables in
`imports/` (dry-run against the real sources), and `dashboard`, gamekit's own pages (runs, comparisons at one metrics
version, set-aside passes, one pass's frames and hardware), served read-only on 127.0.0.1 (tested against a temporary
database; served on the real one, whose file it left unchanged), with a compute notice on top: whether `desk on
--gaming` holds evalkit's queue and which processes use the GPU, and gamekit's queue: `gamekit queue add` queues runs
without a stream, `gamekit queue work` takes the gaming hold through `desk` (waiting for evalkit's running suite),
plays them one by one and gives the hold back, with a read-only Queue page in the dashboard (tested against a fake
desk; not yet run for real). See DESIGN.md, "Porting plan", "Stream runs" and "The queue".

## Quick start

```bash
cd ~/bench/gamekit
uv sync                                   # once; needs ~/bench/hardware-readings next to this repo
.venv/bin/gamekit migrate                 # create data/gamekit.sqlite, or bring it to this code's schema (backs it up first)
.venv/bin/gamekit migrate --status        # its schema and the steps a migrate would apply; changes nothing
.venv/bin/gamekit lint                    # check games, scenarios, configs, streams and suites against their schemas
.venv/bin/gamekit list                    # what the repo holds, with version hashes
.venv/bin/gamekit sync                    # record the current spec versions; does nothing when no spec changed
.venv/bin/gamekit run -s stream-check -c horizon-zero-dawn-dlaa-cap60 -c cyberpunk-2077-rt-ultra-dlss-auto-cap60 -t no-stream --dry-run
                                          # the passes, and what a real run would check: a real run refuses while a
                                          # sync is due (`run --sync` syncs first), `desk on --gaming` holds no queue,
                                          # or the stream profile opens a stream (that run starts on the client)
.venv/bin/gamekit run -s stream-check -c horizon-zero-dawn-dlaa-cap60 -c cyberpunk-2077-rt-ultra-dlss-auto-cap60 -t no-stream
                                          # play and store them; `git status` first: a run records the commit
# a stream run starts on the client, in a terminal of its desktop session (gamekit checked out there too):
#   .venv/bin/gamekit client run -s stream-check -c horizon-zero-dawn-dlaa-cap60 -c cyberpunk-2077-rt-ultra-dlss-auto-cap60 -t moonlight-5pro-1600p-35mbit
.venv/bin/gamekit client request legion-5pro          # what the client's run asks of it now; reads only
.venv/bin/gamekit queue add -s stream-check -c horizon-zero-dawn-dlaa-cap60 -c cyberpunk-2077-rt-ultra-dlss-auto-cap60
                                          # queue a run without a stream (checked now); `queue list`, `queue remove ID`
.venv/bin/gamekit queue work              # `desk on --gaming` (waits for evalkit's running suite), play every waiting
                                          # item, `desk off --gaming` if it took the hold, exit
.venv/bin/gamekit recompute [--dry-run]   # add the metric rows a new metrics version is missing, from the stored frames
.venv/bin/gamekit import-history --dry-run  # what importing the old results (imports/<source>.yaml) would write; reads only
.venv/bin/gamekit import-history [source]  # import them, once: a second import skips what is there
.venv/bin/gamekit environment                         # the environment snapshot a run records; reads only
.venv/bin/gamekit dashboard               # gamekit's pages on http://127.0.0.1:8003 (site.toml [dashboard] port); reads only
                                          # from the laptop: ssh -L 8003:127.0.0.1:8003 desktop
.venv/bin/gamekit metrics path/to/mangohud.csv          # frame-time metrics of a MangoHud log (or a frames .json)
.venv/bin/gamekit moonlight-stats path/to/moonlight.log  # the statistics block Moonlight prints when a stream ends
.venv/bin/python -m pytest -q tests
```

## Layout

| Folder | Holds | Identity |
|---|---|---|
| `games/<game>.yaml` | one game: Steam app id, process name, settings file and its format | file name |
| `scenarios/<game>/<route>/scenario.yaml` | one repeatable route: how to start it, how its end is found, where frames come from | `<game>.<route>`; version = hash of the folder |
| `configs/<name>.yaml` | one way to run a game: settings changes, launch environment, frame cap, readout checks | name + hash of the spec and of the files it names |
| `presets/<game>/<what>.json` | a game's whole settings file, as a config's `preset_file` | part of the config that names it |
| `readouts/<game>/<what>.png` | reference images of screenshot readout checks | part of the config that names it |
| `streams/<name>.yaml` | how the picture reaches a player: no stream, or a Moonlight profile on a client | name + hash of the spec |
| `suites/<name>.yaml` | scenarios with reps and warm-ups | name + hash |
| `imports/<source>.yaml` | how the results of the old scripts map to configs and stream profiles; `desktop.yaml`: what they did not record | file name |
| `gamekit/` | the code | git commit, recorded per run |
| `data/` | the database, stored frame times (`frames/<run>/`) and each run's files: proofs, logs, the player's settings backed up before a pass (`runs/<run>/<scenario>/`); not in git | |

`site.toml` holds this machine's values (Steam library, Sunshine address, clients); only `gamekit/site_config.py`
reads it.
