# gamekit: instructions for agents

gamekit benchmarks games on the desktop, played locally or streamed through Sunshine/Moonlight. Read README.md (how
to use it), DESIGN.md (concepts and why) and NAMING.md before changing behaviour. It is modelled on evalkit
(`~/bench/evalkit`): when in doubt, do what evalkit's CLAUDE.md says.

## Commands

```bash
.venv/bin/gamekit lint
.venv/bin/gamekit list
.venv/bin/gamekit sync
.venv/bin/gamekit run -s <suite> -c <config> -t <stream> --dry-run
.venv/bin/python -m pytest -q tests
```

## Safety: the desktop is shared

- evalkit's queue may be running a model. Never start, stop or restart llama-server, llama-swap or the queue worker.
  A game run needs `desk --gaming` (the queue is held and the models unloaded); a run refuses to start otherwise.
- Never close a game that is not in a menu, and never let a driver click anything without a screen check first:
  a wrong click can overwrite a save. Back up saves and settings files before changing them; Horizon's settings file
  sits in the Steam Cloud folder and travels to other PCs.
- Results are append-only. Never edit or delete rows; mark a bad pass invalid with a reason.
- Before a real run, `git status`: runs record only the commit, so uncommitted code is attributed wrongly.

## One owner per rule

| Rule | Owner |
|---|---|
| Frame-time metrics and their version | `gamekit/metrics.py` |
| Reading a MangoHud log | `gamekit/collectors/mangohud.py` |
| Reading Moonlight's statistics | `gamekit/collectors/moonlight.py` |
| Reading Cyberpunk's own benchmark results | `gamekit/collectors/cyberpunk.py` |
| Launching and closing a game through Steam, reading Steam's console log | `gamekit/steam.py` |
| Spec loading, checks and version hashes | `gamekit/specs.py` |
| Names | NAMING.md, checked by `gamekit/specs.py` (`lint`) |
| Hardware readings (`nvidia-smi`, `/proc`, hwmon, cpufreq) and the sampler | the `hardware-readings` package (`~/bench/hardware-readings`) |
| Where the repo root is | `gamekit/paths.py` |
| This machine's values (Steam library, Sunshine address, clients) | `site.toml`, read only by `gamekit/site_config.py` |
| Tables | `gamekit/db.py` |

## Code rules

- Don't branch on text; raise a named exception. Catch narrowly; a bug should crash with a traceback.
- Read-only commands and `--dry-run` change nothing.
- Comments describe the code as it is. Incident notes go in the commit message.
- New commands go under `gamekit` (`gamekit/cli.py`).
- Every fix starts with a failing check. Tests never open `data/gamekit.sqlite`.
- Say what you ran and what you only read when you report.
