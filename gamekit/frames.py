"""A pass's frame times on disk: `data/frames/<run id>/<scenario>-rep<rep>.json`, a JSON list of milliseconds in the
order they were drawn. The pass row keeps the path, relative to the root (pass.frames_path), and the file's sha256
(pass.frames_sha256).

A file is written once, by `run`, and never replaced. `read` checks the sha before it returns anything, so metrics are
never computed from a file that changed after its pass.
"""
import hashlib
import json
from pathlib import Path


class FramesChanged(RuntimeError):
    """A frames file no longer has the sha256 its pass recorded."""


def write(root: Path, run_id: int, scenario: str, rep: int, frames_ms: list[float]) -> tuple[str, str]:
    """Store a pass's frame times; (path relative to root, sha256). An existing file is an error (FileExistsError)."""
    rel = Path("data") / "frames" / str(run_id) / f"{scenario}-rep{rep}.json"
    data = json.dumps(frames_ms).encode()
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    with open(root / rel, "xb") as f:
        f.write(data)
    return rel.as_posix(), hashlib.sha256(data).hexdigest()


def read(root: Path, rel: str, sha256: str) -> list[float]:
    """The frame times of the file at root/rel, after checking its sha256 against the pass's."""
    data = (root / rel).read_bytes()
    have = hashlib.sha256(data).hexdigest()
    if have != sha256:
        raise FramesChanged(f"{rel} has sha256 {have[:12]}, its pass recorded {sha256[:12]}: the file changed after "
                            "the pass; its metrics are not computed")
    return json.loads(data)
