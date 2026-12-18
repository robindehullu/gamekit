"""Which code produced a result: the git commit, and whether that code had uncommitted changes (run.git_commit,
run.git_dirty, run.git_diff_sha).

Only the code that can change a measurement counts (CODE_PATHS). site.toml is not in it: it is not in git (each
machine keeps its own), so a run stores the values it used with its environment (site_config.snapshot). Games,
scenarios, configs, streams and suites are not in it either: they have versions of their own.
The hardware-readings package lives in its own repo; environment.py records its state with the same function.
"""
import hashlib
import subprocess
from pathlib import Path

from .paths import CHECKOUT   # the code that runs, wherever GAMEKIT_ROOT puts the data

CODE_PATHS = ("gamekit", "bin", "pyproject.toml", "uv.lock")


def _git(root: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True)


def code_state(root: Path = CHECKOUT, code_paths: tuple[str, ...] = CODE_PATHS) -> dict:
    """{commit, dirty, diff_sha} of the checkout at `root` (default: the gamekit this module runs from).

    commit: short HEAD, or None outside git. dirty: 1 when `code_paths` differ from HEAD (tracked changes or untracked
    files), 0 when they don't, None outside git. diff_sha: sha256 of those changes (the diff and the untracked files'
    names and contents), so two runs made with the same uncommitted code can be told apart from others; None when
    clean.
    """
    head = _git(root, "rev-parse", "--short", "HEAD")
    if head.returncode != 0:
        return {"commit": None, "dirty": None, "diff_sha": None}
    diff = _git(root, "diff", "--binary", "HEAD", "--", *code_paths).stdout
    untracked = _git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *code_paths).stdout
    if not diff and not untracked:
        return {"commit": head.stdout.decode().strip(), "dirty": 0, "diff_sha": None}
    h = hashlib.sha256(diff)
    for name in sorted(n for n in untracked.split(b"\0") if n):
        h.update(b"\0untracked\0" + name + b"\0")
        p = root / name.decode()
        if p.is_file():
            h.update(p.read_bytes())
    return {"commit": head.stdout.decode().strip(), "dirty": 1, "diff_sha": h.hexdigest()}
