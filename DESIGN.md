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

**The environment** (`gamekit/environment.py`) is one snapshot per run, stored once per distinct content in the
`environment` table by the sha256 of its JSON: the machine and the site.toml values the run depends on (see "Machine
config"), the card and its driver (through `hardware_readings`), the CPU model, the RAM, the power state and platform
profile (a laptop's), the kernel, the MangoHud package version, the BSSID of `[machine] wifi_interface` (when set), the hardware-readings checkout's commit, and per game
of the run Steam's build id (`appmanifest_<app id>.acf`), the Proton version that last ran its prefix
(`compatdata/<app id>/version`) and the version of every `nvngx_dlss*.dll` in its folder (read from the DLL's version
resource, so a swapped DLL shows). `gamekit environment` prints it; `run` stores it with its run row.

**Why the access point is in the environment.** On 2026-12-16 a weak access point turned a stream test into a Wi-Fi
test (up to 86% of frames lost). The BSSID the desktop is associated with is captured per run, and a report must
never compare stream runs across access points without saying so. The BSSIDs stay in the database and in site.toml,
never in git: an access point's BSSID can be located.

## The database and its migrations

`data/gamekit.sqlite` holds every result. Opening it changes nothing (`db.connect`): a database behind this code's
schema is refused by every command that opens it, with "run `gamekit migrate`". `gamekit migrate` is the only code that
changes its shape, in numbered steps (`gamekit/migrations.py`, modelled on evalkit's): each step runs in one
transaction, checks the state it changes (a table or column that is already there is left alone), and stamps its number
in `meta.schema_version` last, so a step that fails leaves the version before. Before it changes an existing file,
`migrate` copies it to `data/backups/`. No step runs while a run is unfinished.

**Sync, and when one is due.** `gamekit sync` checks every spec (a broken one stops it before anything is written)
and records the current versions. It remembers a fingerprint of what it read (`meta.sync_inputs`: a hash per part,
games, scenarios, configs with the files they name, streams, suites and the code that makes the versions), so a sync
with nothing changed writes nothing. `gamekit run` refuses while the fingerprint differs (`SyncDue`), so a run never
records versions the database has not seen; `run --sync` syncs first. As in evalkit's `sync.py`.

**Which code made a run**: `run.git_commit`, `run.git_dirty` and `run.git_diff_sha` (`gamekit/code_state.py`, as in
evalkit). Only the code counts (`gamekit/`, `bin/`, `pyproject.toml`, `uv.lock`); specs have versions of their own, and
site.toml's values are in the environment.
A dirty run keeps the sha of its uncommitted changes, so runs made with the same uncommitted code can be grouped. Why now: the first real pass is not in
the database yet, and every change to the tables after it needs a step that carries the rows along.

## Drivers: how a scenario is played

A scenario names one driver:

- `cli`: the game has a launch flag that runs its benchmark and exits or ends on a results screen (Cyberpunk:
  `--launcher-skip --intro-skip -benchmark`). Preferred whenever one exists.
- `menu`: the game is steered through its menus by injected input (`gamekit/vinput.py`) and only acts after the
  screen matches a reference image (Horizon Zero Dawn, Assassin's Creed Mirage). It must never be able to press Continue or New Game: every
  input is guarded by a screen check. A scenario lists its `screens` (a region of the screenshot and a reference
  image in the scenario's folder, so they are part of its version) and its `start` steps; each step has exactly one
  guard (`shows`: a screen shows; `gone`: the screen the step before waited for is gone) and exactly one action
  (`click` or `keys`), and `lint` refuses a step without them. A screen matches when the bright pixels of the region
  and the reference overlap by more than 60% (`gamekit/screen.py`).

Both drivers play one pass per launch: launched, played, closed. The old Horizon script played a warm-up and its
runs in one launch; a pass per launch makes each pass start alike, and the variation between launches is the larger
one anyway (Horizon README, finding 8). Before a launch a driver backs up the game's settings file and writes the
config's into it (`gamekit/game_settings.py`: the `preset_file`, then the config's `settings`, by the game's
`settings_format`); after the game is closed it puts the player's file back. Horizon's file sits in the Steam Cloud
folder, so the cloud keeps the pass's settings until the player's next session ends.

**Launch env**: gamekit launches through Steam, so it cannot set variables itself. Each game's Steam launch option
runs `<repo>/bin/game-wrap.sh <env file> %command%`; the env file per game is in `site.toml`
(`[launch_env_files]`). The `menu` driver writes the config's `env` into it, plus MangoHud's variables pointing the
frame log into the run folder, and puts the player's file back after the launch (`gamekit/launch_env.py`). MangoHud
only logs when the wrapper exported its variables, so a first screen without a new log means the launch ignored the
file, and the driver stops before any input.

A scenario also says how the end of the route is found (`end`) and how many seconds are measured:

- `results_file` (the `cli` driver): the game writes its results.
- `vram_drop` (Horizon): VRAM falls back to menu level; the teardown frame nearest that drop is the end, and the
  `measure_seconds` before it are measured.
- `results_screen` (Mirage): VRAM stays up and the results screen leaves no mark in the frame log, so the window is
  counted from the start: of the frames over 60 ms within 30 s of the last input, the last one from which the results
  screen took `route_seconds` ends the loading, and the window starts `skip_seconds` after it. A route may measure up
  to 1 s under the shortest time, because the driver looks for the results screen about once a second. Why: a slow
  frame of the route itself can come after the loading's last one (61 and 64 ms on two passes of 2026-12-23, 5 and 8 s
  into the route); it must neither move the window nor fail the pass. A later frame at least as long as the loading's
  fails the pass: on a route cut short it could be the real end of the loading.

**The log's clock.** MangoHud writes its log in blocks of about 64 KB, 19 s of frames at 60 fps, so the last line of a
running game's log is usually old. The `menu` driver waits for the next block after the results screen and sets the
log's clock against the wall clock then.

## Files a config names

A config may name files: its `preset_file` (the game's whole settings file, `presets/`) and the reference images of
its screenshot readouts (`readouts/`). They live in the repo, and their content is hashed into the config's version
(`Spec.files`), so editing a preset makes a new config version instead of changing what an old one meant. A path
outside those folders is a lint error. Why: `cyberpunk-2077-rt-ultra-dlss-auto-cap60` used to point at
`~/projects/bench/presets/cp2077-QhU.json`, and an edit there changed no version.

## Spec schemas

Each kind (game, scenario, config, stream, suite) has a schema in `gamekit/specs.py`, checked by a small validator
ported from evalkit: which keys a file may have, of which type, which are required. An unknown key is an error with a
"did you mean" (`launch_arg` -> `launch_args`), so a typo can no longer pass as a missing optional key. `lint`, `sync`
and `run` all check the schemas; a new key goes into its schema in the change that starts reading it.

## Frame sources and metrics

- `mangohud`: MangoHud CSV log (`gamekit/collectors/mangohud.py`); columns are found from the header.
- `game_csv`: the game's own per-frame file (Cyberpunk's `benchmarkResults/*/frames.csv`).

`gamekit/metrics.py` owns the numbers: average, median, 1% and 0.1% lows, the worst 4 s window, frames over 20 and
33 ms (absolute, what matters on a 60 fps stream), and stutter (relative to the pass's own median). Its version is
the hash of its own source, so changing the formula makes the old metric rows out of date rather than wrong.

Rules that came from mistakes (shared note `setup-game-tuning`), built in rather than remembered:

- **Prove the benchmark ran**: a pass stores a results screenshot or the game's own result file; without one it is
  invalid. Cyberpunk's flag once measured the intro screens.
- **Prove the setting is active**, by readout, not by file. A config's `readout` checks are typed: a log line where
  the game or the translation layer prints one (DXVK-NVAPI, NGX, the game's own log), else a region of a screenshot
  compared with a stored reference image, which is part of the spec's version. The driver runs every check during
  the pass, without a person; a pass whose check fails or cannot run is invalid. Logs come first because a
  screenshot check breaks when an overlay, the HUD scale or the resolution changes. In a config (the pattern and the
  region here only show the shape):

  ```yaml
  readout:
    - what: DLAA through DLSS 310                 # what it proves, for a person
      type: log
      log: proton                                 # proton (PROTON_LOG: DXVK-NVAPI, VKD3D), ngx, or game
      pattern: 'DLSS.*310\.\d+'                   # a regular expression; one matching line passes
    - what: DLSS indicator shows 310 at 2560x1600
      type: screenshot
      region: [0, 0, 600, 40]                     # x, y, width, height in the full screenshot
      reference: readouts/horizon_zero_dawn/dlss-310-2560x1600.png
  ```

  Neither config has a check yet: the old free-text readouts ("DLSS indicator shows preset J at 1485x928") are
  comments in the yaml until a driver is ported and its first run gives a log line or a reference image to check
  against.
- **Never cut "the longest frame"**: only a known hitch, by size, and every frame over 60 ms is listed with its time.
- **Record other load**: the sampler logs whether evalkit (`evalkit run`, pytest, llama-server) ran during the pass.
  Under 5% is noise between launches.
- **Moonlight's "0.00% lost" can mean a dead stream**: stream stats are only valid with received bitrate and ping.

## Machines

gamekit runs on any Linux machine with an NVIDIA GPU and Steam: the desktop, a laptop. Every machine can play runs
without a stream; some also play a role:

- **Stream host** (the desktop today, `[stream_host]` in its site.toml): runs Sunshine, so a stream profile with a
  client can be played there. A machine without `[stream_host]`, or one whose `clients` do not list the profile's
  client, refuses that run before it starts (`stream.StreamNotSetUp`). `lint` does not check stream clients: the
  stream profiles are shared, the roles are per machine.
- **Stream client** (the Legion 5 Pro, `[stream_client]`): runs Moonlight, on an invisible screen for
  benchmarks, and returns Moonlight's statistics. A laptop can be a stream client and a machine that plays its own
  runs at once.
- **Shared GPU** (the desktop, `[machine] hold = "desk"`): evalkit uses the same GPU, so a run needs the gaming hold
  (below). A machine with `hold = "none"` has nothing else on its GPU and needs no hold.

**Who drives a stream run: the client.** The client runs `gamekit client run ...`, which starts `gamekit run` on the
stream host over SSH (`[stream_client] desktop_ssh`) and then serves the run's stream requests until it ends (see
"Stream runs"). A run without a stream starts on the machine that plays it. Why the client: it is the side that can
always reach the other (the laptop has a key and an alias for the desktop), and the scripts before gamekit worked this
way. The stream run's results are in the stream host's database; a client only plays the stream and hands back its
log.

**How a run gets the GPU: `desk --gaming`** (on a machine with `hold = "desk"`). `gamekit run` checks that
`desk on --gaming` holds evalkit's queue (models unloaded) and refuses to start otherwise; it never takes or releases
the hold itself. gamekit's queue (see "The queue") is the one part that takes it, by calling `desk`, never evalkit's
worker or its database, so the two repos are not tied to each other's releases. The check
(`gamekit/gaming_hold.py`) only reads, two things: `desk`'s `on` marker (`[gaming_hold] desk_state_dir`, written as
the last step of `desk on --gaming`, after the queue is held, the suite has ended and the models are unloaded) and
evalkit's queue, through evalkit's own read-only command `evalkit queue list --json` (`[gaming_hold] evalkit`, run as
a program: gamekit never imports evalkit or opens its database). Held means `paused` true, no item `running` and
`gpu` null (no evalkit process holds evalkit's GPU lease, a run started by hand included). The marker missing, the
queue not held, or evalkit not answering (not where site.toml says, hung past 30 s, or refusing, such as a database
`evalkit migrate` has not brought up to date): `GamingNotHeld`. It does not look at the GPU itself: a model loaded
through llama-swap after `desk on --gaming` is not seen. The hold is explicit (`hold`), never inferred from missing keys: a desktop whose
`[gaming_hold]` goes missing is a site.toml error, not a machine without a hold.

**A laptop's own rules.** A run refuses while the machine runs on its battery (`runner.OnBattery`, checked before
the run row and before every pass): a laptop on battery throttles, so the pass would measure the battery. A laptop
idles warmer, so the temperature a pass waits for is the machine's (`[machine] cool_to_c`). On hybrid graphics a game
can render on the integrated GPU, which its frame times do not show: a pass during which the NVIDIA GPU was under
`runner.MIN_GPU_UTIL_PCT` busy over the measured seconds is invalid. The environment records the power state and the
platform profile (balanced, performance), and a comparison says when its rows mix profiles.

## Machine config, and why it is not in git

`site.toml` holds what differs per machine: its name and gaming hold, the Steam library, the launch env files, the
stream roles, the dashboard port. It used to be tracked, so that a run's commit pinned the values it used. The repo is
public, and those values (addresses, host names, home paths, access points) are a machine's own, so `site.toml` is
not in git: each machine makes its own from `site.example.toml`, which explains every key. What git no longer pins, the
run keeps itself: the environment stores `site_config.snapshot()`, the sections a run depends on, so two runs that
used different values have different environments.

It is checked against a schema (`specs.SITE`) when it is read, like the specs: an unknown key is an error with a
"did you mean", a missing one is an error, and a section belongs to a role (`[gaming_hold]` exactly when
`hold = "desk"`). The tests never read the real file: they write one from `tests/fixtures/site-<machine>.toml` with
every path in the test's folder, and a test that reaches the real one fails (`conftest.RealSiteInTest`).

## Which machine a result is from

Each machine keeps its own database: a laptop's runs are in the laptop's `data/gamekit.sqlite`. Every run records its
machine (`run.machine`, `[machine] name`), and the database records whose it is (`meta.machine`, migration step 5;
the runs from before that step were all made or imported on the desktop that holds the database, so the step names
them after it). `db.connect` refuses a database of another machine (`db.MachineMismatch`), so a copied `data/` folder
never mixes machines. A comparison has one row per machine x config x stream profile, so two machines' passes are
never averaged together. Gathering several machines' databases into one dashboard is a later step: `run.machine`
is what it will key on.

## Stream runs

A stream profile with a client (`streams/moonlight-*.yaml`) makes `run` open a fresh stream for every pass, warm-ups
included, and close it after the pass. Why per pass: Moonlight prints its statistics only when a stream ends, so one
stream per pass gives every pass its own loss and latency, and a stream that dies spoils only its own pass.

**The desktop's run never waits on an SSH session.** The old scripts learned this on the weak access point: an SSH
connection over a choked Wi-Fi link drops, and a run tied to it dies (`stream-bitrate.sh` started the desktop's job
detached for that reason). So `gamekit client run` starts the desktop's run detached (`gamekit run --detach`, which
makes every check first and then leaves the run in its own session, its output in `data/detached/`), and the
two sides talk through a mailbox on the desktop (`gamekit/stream.py`): the run writes a request
(`data/client/<client>/request.json`: open, close or end, with the run, a sequence number and Moonlight's arguments,
built on the desktop from the stream profile, so the profile's version on the desktop decides what the client
plays), and the client polls it with short SSH calls (`gamekit client request <client>`) and answers with a report
(`gamekit client report <client> <seq>`). A failed SSH call is tried again; only the client waits on it. One stream
run per client at a time (`ClientBusy`).

**Per pass:**

1. The run posts `open` and waits for a new session in Sunshine's log (`[stream_host] sunshine_log`,
   `gamekit/collectors/sunshine.py`), at most `stream.OPEN_SECONDS`. The desktop checks the stream itself; the
   client's word that it started Moonlight is not proof. No session (or the client reports that Moonlight failed
   to start): `stream.StreamDidNotOpen`, stored as the pass's error, and the run ends, like a driver failure. The
   game has not been launched then, so nothing is left running.
2. The stream settles (`stream.SETTLE_SECONDS`), then the driver plays the pass as without a stream.
3. The run posts `close`; the client stops Moonlight (SIGTERM, which makes it print its statistics), and reports its
   log, the `ping` it ran to the desktop during the stream (loss and round trip; Moonlight's block has no received
   bitrate), and its own state: gamekit commit, Moonlight's version and its access point.
4. The pass stores in `stream_json`: Sunshine's session over the measured seconds (encoder, bitrate it streamed,
   failed packet sends inside the window, how long the stream was open before the window), Moonlight's statistics,
   the ping and the client's state; the Moonlight log is kept as `moonlight-rep<rep>.log` in the pass's folder.

A pass that played with a stream that did not hold is stored with its `invalid_reason`, never left out: no Sunshine
session over the whole measured window, an encoder other than the profile's codec, no report from the client, no
Moonlight statistics, a Moonlight decode rate under `stream.MIN_DECODE_FPS` (Sunshine sends at least ~30 fps even
for a still picture, so fewer frames decoded means they did not arrive: the "0.00% lost but dead" case), or a ping
that got no answer. Moonlight's statistics cover the whole stream, launch and close included, not only the measured
seconds; its log counts time from its own start, on the client's clock, so it is not cut to the window. Sunshine's
failed sends are cut to the window, on the desktop's clock.

**The invisible screen** (`gamekit/client.py`): a headless Weston (no window, no monitor; it draws at 60 Hz on the
GPU), in it Xwayland on its own display (`[stream_client] xwayland_display`), both sized to the profile's
resolution, and Moonlight in that as an X11 program (`[stream_client] moonlight`). The user can keep working on the
client. Until run 74 Xwayland was a visible window in the user's session (from `hidden-stream.sh`). Four short streams
on 2026-12-22, two each way, gave the same: 60 fps decoded and drawn, 0% lost on the network, 5.1-5.8 ms to draw a
frame with the window and 5.4-6.0 ms without. A pass whose `client_state` has no `screen` used the window. The client refuses to start while a Moonlight it did not start
is running, waits for the display before Moonlight starts (the 2026-12-17 22:26 stream failed with "could not
connect to display :9"), and only stops what it started. It needs no desktop
session on the client: `gamekit client run` works over SSH too.

**One address, checked.** Moonlight streams from whichever saved address of the desktop answers first, not from the
one it is given: on 2026-12-22 streams asked for over the cable went over Wi-Fi. So each stream gets a private copy of
Moonlight's settings with one address in it (`gamekit/moonlight_settings.py`; the user's file, `[stream_client]
moonlight_settings`, is only read), and `stream.judge` makes a pass invalid when Moonlight's log names another address
than `[stream_host] sunshine_address`, which must be an IP address. That address decides the network; the pass stores it
as `address`. Runs 72 and 73 predate the check; their logs name the cable's address in every pass.

`stream-bitrate.sh` becomes stream profiles that differ in bitrate, one run each; `hzd-rerun.sh` and
`acm-stream.sh` (wait for a quiet desktop, note other work) are what `run` does per pass already.

## The queue

`gamekit queue add -s SUITE -c CONFIG ...` queues a run; `gamekit queue work` takes the gaming hold, plays every
waiting item in order and releases the hold (`gamekit/runqueue.py`, `gamekit/desk.py`). The queue is
`data/queue.json`, edited under a lock.

- **It takes the hold through `desk`, and only gives back what it took.** `work` runs `desk on --gaming`
  ([gaming_hold] desk; on a machine with `hold = "none"` there is no hold and `work` calls no `desk`), which waits for evalkit's running suite to finish (never `--now`: evalkit keeps its running item), unloads the
  models and starts Steam. It runs desk without a terminal, so when the desktop session is down and desk needs sudo,
  desk fails and the queue says so; it never types a password. A hold that was there before `work` started (someone
  ran `desk on --gaming` by hand) is left held. A hold it took, it releases with `desk off --gaming` when it is done,
  also after a failed item or Ctrl-C; but not while Steam's console log lists a game as running, since `desk off`
  closes Steam and a game that is not in a menu is never closed. Then the hold stays and `work` says why.
- **It runs until the queue is empty, then exits.** No worker stays up to take the GPU from evalkit whenever someone
  adds an item: `work` is started on purpose (in tmux, say), and the hold lasts as long as its items.
- **Each item is its own `gamekit run`**, with `--sync` (a spec edited while the item waited is synced first) and its
  output in `data/logs/queue-item-<id>.log`. The run records its id in the item as soon as its run row exists. An
  item whose run fails ends the work and the rest wait, as a failed pass ends a run: a driver that lost the screen
  must not be followed by the next launch.
- **One run at a time.** A run holds `data/run.lock` from its checks to its end (`runner.RunBusy`), from the queue or
  not, so two runs never share the GPU or the screen. While `work` holds `data/queue-worker.lock`, a `gamekit run`
  started by hand refuses (`runqueue.QueueWorking`); a run that was already playing when `work` started is waited
  for.
- **No stream runs.** A stream run is driven by its client, in the client's desktop session (see "Stream runs"), so
  it starts there with `gamekit client run`; `queue add` refuses a stream profile with a client.
- **Its page is read-only.** The dashboard's Queue page shows the items, the worker and its hold, and says when a
  worker ended without cleaning up (killed: a record left, an item still running). Items are added and removed only
  with `gamekit queue`, so the dashboard stays GET-only.

The queue is not results: an item is removed (`queue remove`) only while waiting, and items that ran stay with their
run's id. The run, its passes and metrics are in the database, append-only as ever.

## Imported results

The results of the scripts before gamekit (`hzd-bench.py`, `acm-bench.py`, `cp-bench.py`,
`cp2077-stream-run.py`) are imported once by `gamekit import-history [source ...] [--dry-run]`, as runs with `provenance = imported:<source>` and
`imported_from = <source>/<label>` (unique: migration step 4), so a second import skips what is there. Each source
folder has a table, `imports/<source>.yaml` (schema `specs.IMPORT_TABLE`), written by hand from the notes of the
time: which config and stream profile every old label was, and what the notes say (invalid passes with a reason, the
client's own stream statistics, other load). Every file of the folder must be under `runs` or match a `skip` glob,
so nothing is left out unseen. `imports/desktop.yaml` holds what the old files did not record: the driver and Proton.
The access points the desktop was on then (from the kernel journal) are its own and stay out of git: site.toml,
`[history] access_points`.

- **Names, as evalkit does it.** An old setup that a current config reproduces goes under that config's name, with a
  version of its own (`imported-<sha12>` of the spec the table describes), so history sits beside new runs but no
  report mixes versions. Other setups get `<game>-imported-<setup>` names. Imported versions are stored in
  `spec_version` only, never in `spec_current`: `sync` leaves them alone and `run` cannot pick them.
- **Frames, never numbers.** Metrics are computed from the frames by `metrics.py`, never copied. Horizon's and Mirage's
  frames are found in the MangoHud log of the launch (which gives each pass's wall-clock window); Cyberpunk's are the game's own
  `frames.csv` of the one results folder inside the pass's window, and must equal the old file's frames. A pass
  found in no log, or in two folders, stops the import before anything is written.
- **Checked against Sunshine's log.** A stream pass needs a Sunshine session over its measured seconds (or it is
  invalid); a no-stream pass with a session open is invalid. Passes from before the oldest log kept say so and keep
  the table's word.
- **Kept with the run.** The source files are copied to `data/runs/<run>/imported/`; the proof (screenshot, results
  folder), frames and metric rows are written as a real run writes them. One transaction per run: a run that fails
  is rolled back with its files.

What was left out, and why, is in the tables' `skip` (the stream-tuning runs t4 and t5 are not described anywhere;
`invalid/` overlapped).

## Standalone from evalkit

gamekit follows evalkit's rules and layout but does not depend on it: it imports no evalkit code, writes nothing
evalkit owns, and adds nothing to evalkit's dashboard. Why: the two repos then change, release and restart on
their own schedules, and a gamekit change can never take down evalkit's queue or its dashboard. They share
exactly two things, both read-only on gamekit's side:

- the `hardware-readings` package (below), a library of its own that neither repo owns;
- the state of the desktop's compute: `desk`'s `on` marker and evalkit's queue (`evalkit queue list --json`), read by
  `gamekit/gaming_hold.py` (see "How a run gets the GPU"). gamekit changes it only by calling `desk` from
  `gamekit queue work` (see "The queue"), never by writing evalkit's files or database.

**The compute notice** is the only place gamekit shows anything about evalkit. A line on top of gamekit's
dashboard says whether the GPU is free for a game: the hold (`gaming_hold.py`) and the processes using the GPU with
their memory (`hardware_readings.readings.gpu_processes`, so a llama-server or any other program shows, not only
evalkit's queue; compute processes are marked). On a machine without a hold (`[machine] hold = "none"`) the
hold part is left out and only the GPU processes show. A GPU that cannot be read (no `nvidia-smi`, one that hangs past
5 s) is said in the notice, not an error. The reason the hold is not held is the same text a run refuses with
(`gaming_hold.why_not_held`). It never pauses, stops or queues anything; a run still decides for itself through
`GamingNotHeld`.

## The dashboard

`gamekit dashboard` serves gamekit's own pages, modelled on evalkit's (a small server, ES modules for the front
end), but its own code in this repo: `gamekit/dashboard.py` (standard library only, GET only, a request to a host name
that is not local is refused) and `dashboard/` (`index.html`, one module per page in `static/`). It listens on 127.0.0.1 only (from another device, an SSH tunnel) and opens
the database read-only, so serving it changes nothing. Pages: runs (each run's suite, config, stream profile,
environment and code state), comparisons (a metric per config and stream profile, by scenario version and metrics
version), one pass (its frame times over time, frames over 33 and 60 ms, hardware samples, readout results), and
the queue (read-only, see "The queue"). The rules for which rows a page shows live in one module (`gamekit/views.py`), not in the
server, as in evalkit. A comparison never mixes metrics versions, and says so when its stream runs come from
different access points.

## Hardware readings: one package shared with evalkit

Both repos read the hardware through one package, `hardware-readings` (`~/projects/hardware-readings`, imported as
`hardware_readings`): `readings` is the only caller of `nvidia-smi` and the only reader of `/proc`, hwmon and
cpufreq, and `sampler.Sampler` samples the GPU and the CPU once a second during a pass. Why one package rather than
a copy: a readout that changes (a driver that prints another column) is then fixed once, which is why evalkit gave
`hw.py` one owner in the first place. Why its own repo next to the two: inside either one, the other would depend on
that repo's checkout. The name says what it holds, so an import reads as what it does.

The cost: a change there can break evalkit's queue, so it is tested from every repo that uses it. gamekit depends on
it as a path dependency. evalkit moves to it in a change of its own (its queue worker has to be restarted on the new
code); until then evalkit's `hw.py` is the original of `readings`, which keeps its behaviour. The one difference:
`temperatures` takes the hwmon chip names as arguments, since each repo keeps its machine's names in its own
`site.toml`. For laptops it also reads the CPU model, the power supplies (`power_state`: AC, batteries) and the ACPI
platform profile, each None on a machine that has none. A sampler that dies (no `nvidia-smi`, a hang) raises when it is stopped, so a pass never gets hardware
numbers from a sampler that quietly stopped.

## Porting plan

1. The shared hardware package (above): made, with evalkit's `hw.py` and `benchlib.Sampler`; gamekit depends on it.
   Left: the CPU chip name in `site.toml` when `run` starts the sampler, and evalkit's move, in its own change.
2. Cyberpunk `cli` driver from `cp2077-bench.py` + `cp2077-stream-run.py`: made (`gamekit/drivers/cli.py`, tested
   against a fake desktop, not yet on the real game). It refuses to start while Steam lists the game, plays one pass
   with the config's `preset_file` and puts the player's settings back. Left: a config's `env` (the launch goes
   through Steam, whose launch options run `~/projects/bench/bin/game-wrap.sh` with `~/projects/bench/cp2077/env.sh`, outside this
   repo, so that file's variables are not recorded yet), and the readout checks, which are listed per pass as
   unchecked.
3. Horizon `menu` driver from `hzd-bench.py`: made (`gamekit/drivers/menu.py`, tested against a fake desktop, not
   yet on the real game). The screen references are crops of `~/projects/bench/hzd/ref/*.png` in the scenario's `screens/`;
   each matches its own old screenshot fully and the others at most 7%. The settings come from
   `presets/horizon_zero_dawn/ultra-dlss-balanced.ini` (the old `base.ini`) with the config's `Vsync: False`, and the
   config's `env` goes through the launch env file. The end is the longest frame within 12 s before and 4 s after
   VRAM falls 3000 MiB below its peak; the pass measures the 175 s before it, and the results screen's screenshot is
   its proof. Left: the first real pass; the cool-down to 60 C before a pass (the old script's), which belongs to
   `run`; and moving the cli driver onto the launch env file, so a Cyberpunk config's `env` is applied too.
   Assassin's Creed Mirage from `acm-bench.py`, on the same driver: made (tested against a fake desktop, not yet on the
   real game). Its window finder gives the old script's window on the five passes of 2026-12-17 whose loading was found
   right. Left: the first real pass.
4. `run` writes passes and frames; `recompute` refreshes metrics for a new metrics version: made
   (`gamekit/runner.py`, `gamekit/frames.py`, `gamekit/recompute.py`, tested against a fake desktop and driver, no
   real run yet). A run plays its passes in order and writes each as it ends: frames to
   `data/frames/<run>/<scenario>-rep<rep>.json` with their sha256, the proof, the hardware summary and samples of the
   measured seconds, the GPU's processes before and after (other load), the driver's notes and the cool-down (60 C,
   at most 45 s, from the old Horizon script), and a metric row. It checks the gaming hold before every pass. A pass
   the driver could not measure (`drivers.PassFailed`, or Steam refusing to start or close the game) is stored as an
   error and ends the run: a driver that lost the screen must not go on. A pass that played but proves too little
   (a readout check not run, too few frames, no hardware samples) is stored with its `invalid_reason`. Runs
   with a stream are step 5. The tests cannot reach a real driver, Steam or input device
   (`tests/conftest.py`: their `site.toml` points every machine path into the test's folder, and `drivers.play`,
   `steam.Desktop` and `vinput.Input` refuse). Left: other load from processes off the GPU (pytest, `evalkit run`),
   which needs a process reading in hardware-readings; and a command that marks a pass invalid with a reason.
5. `gamekit client run` on the client, and the stream profile (from `hidden-stream.sh`, `stream-bitrate.sh`): made
   (`gamekit/stream.py`, `gamekit/client.py`, `gamekit/collectors/sunshine.py`; see "Stream runs"), tested against a
   fake client, desktop and Sunshine log; the Sunshine reader also read the desktop's real log. Not yet run on the
   5 Pro. A copy of its scripts as they were is in `~/projects/bench/stream-tuning/laptop/`. Left: gamekit on the 5 Pro
   (a checkout of both repos and `uv sync`), the first real stream run, and Moonlight's per-event drops ("Network
   dropped N frames") cut to the measured seconds, which needs the client's clock against the desktop's.
6. Import the existing JSON results (`~/projects/bench/hzd/runs`, `~/projects/bench/acmirage/runs`, `~/projects/bench/cp2077/runs`,
   `~/projects/bench/stream-tuning`) as
   `provenance: imported:<source>`, never rerunnable: made (`gamekit import-history`, `gamekit/history.py`, tested
   against fake sources; dry-run against the real ones). See "Imported results".
7. gamekit's own dashboard (`gamekit dashboard`, see "The dashboard"): made (`gamekit/views.py`,
   `gamekit/dashboard.py`, `dashboard/`), tested against a temporary database and over HTTP; served on the real
   database, whose file it left unchanged. Pages: Runs, a run, Compare (one metrics version, one table per scenario
   version, one row per config version x stream profile version, means over measured passes only), Set aside
   (invalid and failed passes with their reason) and a pass (frame times, frames over 33.4 and 60 ms, hardware
   samples, readout, proof, metrics at every version). Left: the page has not been looked at in a browser yet
   (none on the desktop for an agent); a run's live progress (the runs page refreshes every 15 s).
8. The compute notice in the dashboard: who else is using the GPU, and whether `desk --gaming` holds evalkit's queue:
   made (`views.compute_notice`, `/api/compute`, `dashboard/static/compute.js`; see "Standalone from evalkit"),
   tested against a fake desk state, a fake `evalkit` command and a fake GPU reading; served on this desktop, where it
   read the hold and the GPU. It needs no database, refreshes every 30 s while the page is in view, and each refresh
   runs `nvidia-smi` once (and, while gaming mode is on, `evalkit queue list --json` once), so a dashboard left open during a pass is one more reader beside the sampler. Left: the page has
   not been looked at in a browser yet.
9. gamekit's queue, which takes the gaming hold itself, with its page in gamekit's dashboard: made
   (`gamekit/runqueue.py`, `gamekit/desk.py`, `gamekit queue add|list|remove|work`, `views.queue`, `/api/queue`,
   `dashboard/static/queue.js`; see "The queue"), tested against a fake desk, a fake Steam log and fake runs; the
   dashboard served `/api/queue` on this desktop. Runs without a stream only; one run at a time (`data/run.lock`).
   Left: the first real `gamekit queue work` (it calls the real `desk`), and the page has not been looked at in a
   browser yet.
10. More than one machine (see "Machines", "Machine config" and "Which machine a result is from"): made, tested
   against a desktop's and a laptop's site.toml and fake machines. `site.toml` per machine, untracked, checked against
   `specs.SITE`; `[machine] hold = "none"` for a machine without evalkit (the queue then calls no `desk`); stream runs
   only where `[stream_host]` serves the client; `run.machine` and `meta.machine` (migration step 5); refusing on
   battery; the machine's own cool-down temperature; a pass the NVIDIA GPU sat out is invalid; the menu driver stops
   before any input on a window of another size than its scenario's; Compare has a row per machine. Left: the first
   laptop run, gathering the machines' databases into one dashboard, and scenario screens for other resolutions.
