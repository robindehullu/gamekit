# gamekit design

## Goals

1. A benchmark is hands-off: it starts, runs and ends without a person, so runs can be repeated and queued.
2. Every number can be traced to what produced it: game build, settings, launch environment, driver, Proton,
   swapped DLLs, the stream profile, the Wi-Fi access point, and what else was running.
3. Raw frame times are stored; metrics are computed from them by versioned code and can be recomputed at any time
   (the evalkit `regrade` idea). A metric is never typed in or edited.
4. Results are append-only. A run made under a bug is marked invalid with a reason, not deleted.
5. Lessons that hold across games (DESIGN of the measurement, not of the games) live in code once: one metrics
   function, one hardware sampler, one reader per log format.

## Concepts, and how they map to evalkit

| gamekit | evalkit | Where | Identity |
|---|---|---|---|
| game | (model) | `games/<game>.yaml` | file name |
| scenario | task | `scenarios/<game>/<route>/` | `<game>.<route>`; version = sha256 of every file in the folder |
| config | config | `configs/<name>.yaml` | name + hash of the resolved spec |
| stream profile | (none) | `streams/<name>.yaml` | name + hash of the spec |
| suite | suite | `suites/<name>.yaml` | name + hash |
| environment | environment | captured at run time | hash of the snapshot |
| run | run | one `gamekit run` | id: one suite x one config x one stream profile |
| pass | sample (answer) | one trip along a scenario's route | `(run, scenario version, rep)`; warm-ups are passes marked `warmup` |
| metric | grade | computed from a pass's stored frames | `(pass, metrics version)` |

**Why a separate stream profile.** In evalkit one config fully decides an answer. Here the same game config is
measured with the stream closed and open, at several bitrates, on more than one client; the stream is the thing
being tuned. Folding it into the config would multiply configs (config x bitrate x client). So a run names both, and
`streams/no-stream.yaml` is the explicit "nothing open" case, never a missing value.

**Why the access point is in the environment.** On 2026-12-16 a weak access point turned a stream test into a Wi-Fi
test (up to 86% of frames lost). The BSSID the desktop is associated with is captured per run, and a report must
never compare stream runs across access points without saying so.

## Drivers: how a scenario is played

A scenario names one driver:

- `cli`: the game has a launch flag that runs its benchmark and exits or ends on a results screen (Cyberpunk:
  `--launcher-skip --intro-skip -benchmark`). Preferred whenever one exists.
- `menu`: the game is steered through its menus by injected input (`vinput.py`) and only acts after the screen
  matches a reference image (Horizon Zero Dawn). It must never be able to press Continue or New Game: every click is
  guarded by a screen check.

Each driver also says how the end of the route is found (a results file, a VRAM drop plus the teardown frame) and how
many seconds before that end are measured.

## Frame sources and metrics

- `mangohud`: MangoHud CSV log (`gamekit/collectors/mangohud.py`); columns are found from the header.
- `game_csv`: the game's own per-frame file (Cyberpunk's `benchmarkResults/*/frames.csv`).

`gamekit/metrics.py` owns the numbers: average, median, 1% and 0.1% lows, the worst 4 s window, frames over 20 and
33 ms (absolute, what matters on a 60 fps stream), and stutter (relative to the pass's own median). Its version is
the hash of its own source, so changing the formula makes the old metric rows out of date rather than wrong.

Rules that came from mistakes (shared note `setup-game-tuning`), built in rather than remembered:

- **Prove the benchmark ran**: a pass stores a results screenshot or the game's own result file; without one it is
  invalid. Cyberpunk's flag once measured the intro screens.
- **Prove the setting is active**, by readout, not by file: a config may list `readout` checks (DLSS indicator,
  render size) the driver must confirm.
- **Never cut "the longest frame"**: only a known hitch, by size, and every frame over 60 ms is listed with its time.
- **Record other load**: the sampler logs whether evalkit (`evalkit run`, pytest, llama-server) ran during the pass.
  Under 5% is noise between launches.
- **Moonlight's "0.00% lost" can mean a dead stream**: stream stats are only valid with received bitrate and ping.

## Machines

- **Host** (desktop): runs the game, the drivers, the sampler and the database.
- **Client** (Legion 5 Pro today; Y530 and MacBook later): runs Moonlight, in a hidden Xwayland window for
  benchmarks (`~/legion-perf-setup/hidden-stream.sh` today), and returns Moonlight's statistics.
- The desktop's evalkit queue has priority. A run needs `desk --gaming` (queue held, models unloaded) and refuses to
  start otherwise.

**Open decision: who drives a stream run.** Today the 5 Pro drives (it opens the stream, then calls the desktop over
SSH), because the desktop cannot reach the 5 Pro (checked 2026-12-17: `legion-5pro` does not resolve from the
desktop, and the desktop has no key for it). Options: (a) the client runs `gamekit client run ...`, which opens the
stream and calls `gamekit run` on the desktop, then uploads the Moonlight log; (b) give the desktop a key for the
clients and drive everything from the desktop. (a) needs nothing new and matches today's scripts.

## Porting plan

1. `benchlib.Sampler` -> `gamekit/hw.py` (the only caller of `nvidia-smi` and reader of `/proc` and hwmon, as in
   evalkit).
2. Cyberpunk `cli` driver from `cp2077-bench.py` + `cp2077-stream-run.py` (game on `/mnt/nvme`, wait for Steam's
   "Game process removed" before relaunching).
3. Horizon `menu` driver from `hzd-bench.py` (screen references, VRAM-drop end marker, 175 s window).
4. `run` writes passes and frames; `recompute` refreshes metrics for a new metrics version.
5. Client side and the stream profile (from `hidden-stream.sh`, `stream-bitrate.sh`).
6. Import the existing JSON results (`~/bench/hzd/runs`, `~/bench/cp2077/runs`, `~/bench/stream-tuning`) as
   `provenance: imported:<source>`, never rerunnable.
7. Later: a queue shared with evalkit's GPU, or at least one that waits for it, and a dashboard tab.
