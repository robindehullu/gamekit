---
name: gamekit
description: Work with gamekit, the game benchmark kit, from a client device (a laptop) - read and compare its results on the desktop, start a stream run (Sunshine/Moonlight) from the laptop, play a run on the laptop's own GPU, or set the laptop up for either. Use when Robin asks about game benchmark results (fps, 1% lows, stutter, stream loss or latency), wants to benchmark Cyberpunk 2077, Horizon Zero Dawn or Assassin's Creed Mirage, compare settings or streamed against not streamed, or mentions gamekit.
---

# gamekit from a client

gamekit benchmarks games on Linux machines with an NVIDIA GPU and keeps every result in the database of the machine
that played. This skill is for a session on another device than the desktop. On the desktop itself, work in
`~/bench/gamekit` and follow its CLAUDE.md.

The source of this file is `skills/gamekit/SKILL.md` in the gamekit repo. Edit it there, then copy it to
`~/.claude/skills/gamekit/`, which Syncthing shares with every device.

**Names used here.** `desktop` is the SSH alias of the machine that streams; gamekit's checkout there is
`~/bench/gamekit`. `GK` stands for gamekit on the desktop. Define it again in every shell call that uses it, since your
shell forgets functions between calls:

```bash
GK() { ssh desktop "cd ~/bench/gamekit && .venv/bin/gamekit $*"; }
```

## Which part applies

| You want to | Where it happens | Needs on this device |
|---|---|---|
| Read results | on the desktop, over SSH | SSH only (a Mac is fine) |
| Measure a game played on the desktop, no stream | on the desktop | SSH only |
| Measure a game streamed to this device | starts here, the desktop plays | gamekit here, `[stream_client]`, a stream profile for this device |
| Measure a game on this device's own GPU | here | Linux, NVIDIA, Steam, gamekit here |

`GK list` shows the suites, configs and stream profiles. Take names from it, never from memory.

## Rules

- **Ask Robin before anything that plays, streams or takes the GPU**: a run, `client run`, `desk on --gaming`, opening
  Moonlight. The desktop is shared with evalkit, and a stream takes over its sound. A yes holds for that run only.
- **`gamekit queue work` is Robin's to start**, never yours. `queue add` and `queue list` are fine when asked.
- Never start, stop or restart llama-server, llama-swap or evalkit's queue worker.
- Never close a game or click in one by hand: a wrong click can overwrite a save.
- Results are append-only. Never edit or delete rows, and never write to `data/gamekit.sqlite` or copy over it.
- Don't copy the desktop's `site.toml` to another device: each machine has its own.
- `gamekit client request` and `client report` are the two sides' own calls. Don't send a `report` by hand.

## Read results

In gamekit mode (`ssh desktop .local/bin/mode` shows the mode) the dashboard already runs on the desktop's port 8002,
which it shares with evalkit's. Open only a tunnel, in the background:

```bash
ssh -N -L 8003:127.0.0.1:8002 desktop
```

In any other mode, start one of your own on port 8003 (read-only). It runs until you stop it, so run it in the
background. `-tt` makes it stop on the desktop too when you stop it here:

```bash
ssh -tt -L 8003:127.0.0.1:8003 desktop 'cd ~/bench/gamekit && .venv/bin/gamekit dashboard --port 8003'
```

Either way Robin opens http://127.0.0.1:8003 on the laptop; you can read the same data as JSON:

| Path | Holds |
|---|---|
| `/api/compare` | one table per scenario, one row per machine, config and stream profile: means over measured passes |
| `/api/runs`, `/api/run?id=N` | the runs; one run with its passes |
| `/api/pass?id=N` | one pass: frame times, hardware, settings readout, stream statistics |
| `/api/set-aside` | invalid and failed passes, with the reason |
| `/api/compute`, `/api/queue` | whether the GPU is free for a game; gamekit's queue |

When you report numbers:

- Compare rows only within one table: same scenario version, same metrics version.
- Give the number of passes (`n`) and the range. Say when a row has `"imported": true`: it comes from the scripts
  before gamekit.
- Say which passes were set aside and why. Never average them in.
- Rows on different `access_points` or `platform_profiles` differ in more than their config. Say so.

## A stream run

The client starts it, the desktop plays and stores it. Every pass opens a fresh hidden Moonlight stream.

1. **Profile.** `GK list` must show a stream profile for this device (`moonlight-<client>-...`). If none does, stop: a new
   one is a change to the repo, and the desktop's `[stream_host] clients` must list this device.
2. **Same code on both sides.** These must print the same commit:

   ```bash
   git -C ~/bench/gamekit rev-parse HEAD; ssh desktop git -C bench/gamekit rev-parse HEAD
   ```

   Both checkouts should also be clean (`git status --short`): a run records only the commit.
3. **The gaming hold.** Look with `ssh desktop .local/bin/desk status`. The mode must say `gaming`, **and** GNOME and
   Sunshine must both be `active`. After a reboot the mode can still say `gaming` while nothing runs; gamekit's own check
   does not see that. When it is not ready, Robin runs this in a terminal (it can ask for the sudo password, and it
   waits for evalkit's running suite):

   ```bash
   ssh -t desktop .local/bin/desk on --gaming
   ```

   Not `desk --gaming` on this device: that also opens a Moonlight stream, and `client run` refuses while one is open.
   **Which network.** The stream uses `[stream_host] sunshine_address` in the desktop's `site.toml`: the desktop's address
   on the cable or on Wi-Fi. Ask Robin which one to measure, and before changing it. A pass that streamed from another
   address is set aside. Each pass stores its `address`: never compare cable and Wi-Fi passes as if they were the same.
   The dashboard puts both in one row, so compare them by run.
4. **Check, playing nothing.** `GK run -s <suite> -c <config> -t <stream> --dry-run` (one `-c` per game in the suite)
   lists the passes and every check. No check may say `refuses`, except `sync`: then add `--sync` to the next step.
5. **Run it** as the user who is logged in on this device; a shell over SSH into it works too.
   It takes several minutes per game, so run it in the background:

   ```bash
   cd ~/bench/gamekit && .venv/bin/gamekit client run -s <suite> -c <config> -t <stream>
   ```

   The stream opens no window: Moonlight plays on an invisible screen (a headless Weston), so Robin can keep working on
   this device. Heavy work or downloads here can still cost the stream frames, most of all on Wi-Fi. Keep the laptop
   awake and on its charger, and don't open Moonlight or `desk` until the run ends.
6. **Afterwards**, read the run in `/api/run?id=N` (the command prints the run's number), then the stream's statistics
   in each pass. Ask Robin whether to release the hold: `ssh -t desktop .local/bin/desk off --gaming` resumes evalkit's
   queue and closes Steam.

Stopping `client run` closes the stream, not the run on the desktop. That run ends by itself with an error, at the
latest when its next pass finds no stream, and the pass that was playing is stored as invalid.

## A run on the desktop without a stream

Same hold and dry run as above, with `-t no-stream`. Close any open Moonlight stream first: it costs frames.
`--detach` keeps the run alive when SSH drops, and prints the log to follow:

```bash
ssh desktop 'cd ~/bench/gamekit && .venv/bin/gamekit run -s <suite> -c <config> -t no-stream --detach'
```

Or queue it for Robin to start later: `GK queue add -s <suite> -c <config>`.

## A run on this device's own GPU

Here, in `~/bench/gamekit`: `git status`, then `.venv/bin/gamekit run -s <suite> -c <config> -t no-stream --dry-run`, then
the same without `--dry-run`. No hold is needed (`[machine] hold = "none"`). The result is in this device's own
database, so read it with `.venv/bin/gamekit dashboard` here, not on the desktop.

- It refuses on battery: plug in the charger.
- Some scenarios fit one screen size only (`screen_size` in `scenarios/<game>/<route>/scenario.yaml`). On another size
  the game is started once more, then the pass stops before any input.
- A pass during which the NVIDIA GPU sat idle is invalid: the game ran on the integrated GPU.

## Set this device up

Skip what is already there. `.venv/bin/gamekit lint` and `.venv/bin/gamekit environment` in `~/bench/gamekit` tell you
whether a checkout works.

1. `ssh desktop hostname` must work without a password.
2. Clone `gamekit` and `hardware-readings` (github.com/robindehullu) side by side in `~/bench`, then `uv sync` in
   gamekit. Compare **both** repos with the desktop's as in step 2 of a stream run. If the desktop is ahead of GitHub or
   has uncommitted changes, tell Robin: they must be committed and pushed there first. Don't copy files across.
3. Follow "Setting up a machine" in gamekit's README. `site.example.toml` explains every key of `site.toml`.
4. For stream runs, fill in `[stream_client]` as well. It needs `Xwayland`, `weston`
   (`sudo apt install weston`, which Robin runs), and Moonlight paired with the desktop
   (`desk setup` pairs it). `.venv/bin/gamekit migrate`, the Steam launch options and `/dev/uinput` are only for runs on
   this device's own GPU.

A Mac cannot be a stream client or play a run: gamekit's invisible screen needs Weston and Xwayland. Use it to read results.

## When it refuses

gamekit's `error:` line says what is wrong and usually what to do. Report it as it is; don't work around a check.

| Message | Do |
|---|---|
| a sync is due | add `--sync` |
| gaming mode is off, or evalkit's queue is not held | step 3 of a stream run |
| weston is not installed on this client | Robin runs `sudo apt install weston` here |
| a Moonlight stream is already open on this client | Robin closes it (Ctrl+Alt+Shift+Q) |
| `the checkouts differ` | step 2 of a stream run |
| Moonlight streamed from ..., the run asked for ... | the stream took another network: check that `sunshine_address` answers from here |
| Moonlight on this client is not paired | Robin runs `desk setup` here |
| no Sunshine session started | `desk status`: is Sunshine active? Then Moonlight's log in `~/.cache/gamekit-stream/` here |
| another run is playing, or the client serves a run | wait for it; `GK client request <client>` shows it |
| a stream loses frames | check the desktop's Wi-Fi access point first, before any setting |
