"""MangoHud CSV logs. The first lines are system info; the column names come from the first line that has both
`elapsed` and `frametime`. `elapsed` is in nanoseconds, `frametime` in ms. MangoHud writes a log in blocks of about
64 KB while the game runs, so the log of a running game can end in the middle of a line: that line is not read."""
from pathlib import Path


class NoFrameHeader(ValueError):
    pass


def rows(path: Path) -> list[tuple[float, float]]:
    """[(elapsed seconds, frame time ms)]."""
    out, idx = [], None
    with open(path, errors="ignore") as f:
        for line in f:
            if not line.endswith("\n"):
                break
            cols = line.rstrip("\n").split(",")
            if idx is None:
                if "frametime" in cols and "elapsed" in cols:
                    idx = (cols.index("elapsed"), cols.index("frametime"))
                continue
            try:
                e, ft = float(cols[idx[0]]), float(cols[idx[1]])
            except (ValueError, IndexError):
                continue
            out.append((e / 1e9, ft))
    if idx is None:
        raise NoFrameHeader(f"{path}: no line with both 'elapsed' and 'frametime'")
    return out


def frames(path: Path, start: float = 0, end: float = float("inf")) -> list[float]:
    return [ft for e, ft in rows(path) if start <= e <= end]
