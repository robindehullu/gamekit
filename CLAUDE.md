# gamekit: instructions for agents

gamekit benchmarks games on Linux machines (the desktop, laptops), played locally or streamed through
Sunshine/Moonlight. Read README.md (how
to use it), DESIGN.md (concepts and why) and NAMING.md before changing behaviour. It is modelled on evalkit
(`~/projects/evalkit`): when in doubt, do what evalkit's CLAUDE.md says.

## Commands

```bash
.venv/bin/gamekit lint
.venv/bin/gamekit list
.venv/bin/gamekit migrate [--status]
.venv/bin/gamekit sync
.venv/bin/gamekit run -s <suite> -c <config> -t <stream> --dry-run
.venv/bin/gamekit client run -s <suite> -c <config> -t <stream>   # on a stream client, in its desktop session
.venv/bin/gamekit queue add -s <suite> -c <config> | list | remove <id>
.venv/bin/gamekit queue work                                      # calls `desk on/off --gaming`: see Safety
.venv/bin/gamekit import-history [source ...] --dry-run
.venv/bin/gamekit dashboard                                       # read-only, on 127.0.0.1 (site.toml [dashboard] port)
.venv/bin/python -m pytest -q tests
```

## Safety: the desktop is shared

These rules are for the desktop, which shares its GPU with evalkit (`[machine] hold = "desk"`). On a laptop
(`hold = "none"`) the rules about saves, results and `git status` hold as well.

- evalkit's queue may be running a model. Never start, stop or restart llama-server, llama-swap or the queue worker.
  A game run needs `desk --gaming` (the queue is held and the models unloaded); a run refuses to start otherwise.
- `gamekit queue work` calls `desk on --gaming` (it holds evalkit's queue and unloads the models) and `desk off
  --gaming` (it closes Steam). Only the user starts it; never run it to try something. Tests use a fake desk.
- A stream run opens Moonlight on a client: Sunshine then switches the desktop's sound to its own sink and uses NVENC.
  Don't open a stream to try something while someone uses the desktop or evalkit's queue runs.
- Never close a game that is not in a menu, and never let a driver click anything without a screen check first:
  a wrong click can overwrite a save. Back up saves and settings files before changing them; Horizon's settings file
  sits in the Steam Cloud folder and travels to other PCs.
- Results are append-only. Never edit or delete rows; mark a bad pass invalid with a reason.
- A change to the tables is a new numbered step in `gamekit/migrations.py`, never an edit of a step that shipped.
  `gamekit migrate` backs the database up to `data/backups/` before it applies a step.
- Before a real run, `git status`: runs record only the commit, so uncommitted code is attributed wrongly.

## One owner per rule

| Rule | Owner |
|---|---|
| Frame-time metrics and their version | `gamekit/metrics.py` |
| Playing a run's passes and writing the run, pass and metric rows | `gamekit/runner.py` |
| A pass's frames file and its sha256 | `gamekit/frames.py` |
| Metric rows, and adding those a new metrics version is missing | `gamekit/recompute.py` |
| Reading a MangoHud log | `gamekit/collectors/mangohud.py` |
| Reading Moonlight's statistics | `gamekit/collectors/moonlight.py` |
| Reading Cyberpunk's own benchmark results | `gamekit/collectors/cyberpunk.py` |
| Reading Sunshine's log: its sessions, and the one open over a pass | `gamekit/collectors/sunshine.py` |
| A stream pass on the desktop: the client's mailbox, Moonlight's arguments from a profile, judging the stream | `gamekit/stream.py` |
| The client's side of a stream run: SSH calls to the desktop, the hidden Moonlight window, the ping | `gamekit/client.py` |
| The private Moonlight settings of one stream: the paired desktop at one address | `gamekit/moonlight_settings.py` |
| Launching and closing a game through Steam, reading Steam's console log | `gamekit/steam.py` |
| Writing a game's settings file for a pass (preset, then the config's settings) | `gamekit/game_settings.py` |
| The env file a Steam launch sources, and MangoHud's logging for a pass | `gamekit/launch_env.py` |
| Screenshots of a game window and whether one shows a known screen | `gamekit/screen.py` |
| Injected keyboard and mouse input (/dev/uinput) | `gamekit/vinput.py` |
| Spec loading, schemas (one per kind), checks and version hashes | `gamekit/specs.py` |
| Importing the results of the scripts before gamekit, and where each old label goes | `gamekit/history.py`, `imports/<source>.yaml` |
| What a sync reads (its fingerprint) and when one is due | `gamekit/sync.py` |
| What the dashboard shows: which passes a comparison counts, its metrics version, access points, a pass's page, the queue | `gamekit/views.py` |
| Serving the dashboard (routes, local host names only, read-only, errors as status codes) | `gamekit/dashboard.py`; the page is `dashboard/` |
| Names | NAMING.md, checked by `gamekit/specs.py` (`lint`) |
| Hardware readings (`nvidia-smi`, `/proc`, hwmon, cpufreq) and the sampler | the `hardware-readings` package (`~/projects/hardware-readings`) |
| Which code produced a run (commit, dirty, sha of the uncommitted diff) | `gamekit/code_state.py` |
| What a run ran on (driver, Proton, game builds, DLSS DLLs, MangoHud, kernel, access point) | `gamekit/environment.py` |
| Whether `desk on --gaming` holds evalkit's queue (read only); none on a machine with `hold = "none"` | `gamekit/gaming_hold.py` |
| Taking and releasing the gaming hold by calling `desk` (only for the queue) | `gamekit/desk.py` |
| The queue: its file, its items, the worker and its lock | `gamekit/runqueue.py` |
| One run at a time on a machine (`data/run.lock`); refusing on battery | `gamekit/runner.py` |
| Which machine a run and a database are from (`run.machine`, `meta.machine`) | `gamekit/migrations.py` (step 5), checked by `gamekit/db.py` |
| Where the repo root is | `gamekit/paths.py` |
| This machine's values (its name and gaming hold, Steam library, launch env files, stream roles, dashboard port, the old results folder and access points) | `site.toml`: not in git, one per machine, made from `site.example.toml`; schema `specs.SITE`; read only by `gamekit/site_config.py` |
| The Steam launch wrapper (sources a game's env file) | `bin/game-wrap.sh` |
| How an agent on a client device works with gamekit (the `gamekit` skill) | `skills/gamekit/SKILL.md` |
| Opening the database (`connect` only opens) | `gamekit/db.py` |
| Tables and every change to their shape: numbered steps | `gamekit/migrations.py` (`gamekit migrate`) |

## Code rules

- Don't branch on text; raise a named exception. Catch narrowly; a bug should crash with a traceback.
- Read-only commands and `--dry-run` change nothing.
- Comments describe the code as it is. Incident notes go in the commit message.
- New commands go under `gamekit` (`gamekit/cli.py`).
- Every fix starts with a failing check. Tests never open `data/gamekit.sqlite` or read the real `site.toml`, and
  never reach a real driver, Steam or input device: `tests/conftest.py` makes those refuse, and a test passes fakes
  (a site.toml from `tests/fixtures/site-desktop.toml` or `site-laptop.toml`).
- The repo is public: no addresses, host names, home paths, access points or other machine values in tracked files.
  They go in `site.toml`.
- `skills/gamekit/SKILL.md` is the source of the `gamekit` skill. Copy it to `~/.claude/skills/gamekit/` after you edit
  it (Syncthing shares that folder with the clients), and update it in the same change as a command or check it describes.
- Say what you ran and what you only read when you report.
