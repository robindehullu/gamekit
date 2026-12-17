"""Frame-time metrics: the one definition every game and every report uses (ported from ~/bench/bin/benchlib.py).

VERSION is the hash of this module's source, so changing a formula makes stored metric rows out of date, and
`recompute` can bring them up to date from the stored frame times.
"""
import hashlib
from pathlib import Path
from statistics import mean, median

VERSION = "metrics@" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:8]

MIN_FRAMES = 100
LATE_MS = 20.0          # a frame that misses a 60 fps stream's budget with some slack
VERY_LATE_MS = 33.4     # two refreshes at 60 Hz
LONG_MS = 60.0          # every frame over this is listed with its time (never cut "the longest frame")


class TooFewFrames(ValueError):
    pass


def compute(ms: list[float]) -> dict:
    """Metrics of one pass from its frame times in ms, in order.

    lows = average fps over the slowest 1% / 0.1% of frames. `stutter` counts frames over twice the pass's own median
    (and over 12 ms), so it works at any frame rate; `over20` and `over33` are absolute, what a 60 fps stream feels.
    `long_frames` lists (seconds into the pass, ms) for every frame over LONG_MS.
    """
    ms = [x for x in ms if x > 0]
    if len(ms) < MIN_FRAMES:
        raise TooFewFrames(f"{len(ms)} frames, need {MIN_FRAMES}")
    s = sorted(ms)
    n = len(s)
    med = median(s)

    def low(frac):
        return 1000 / mean(s[-max(1, int(n * frac)):])

    windows, t, long_frames = {}, 0.0, []
    for x in ms:
        if x > LONG_MS:
            long_frames.append((round(t, 2), round(x, 1)))
        t += x / 1000
        windows.setdefault(int(t // 4), []).append(x)
    full = list(windows.values())[:-1]          # the last window is partial
    win_fps = [1000 * len(q) / sum(q) for q in full] or [1000 * n / sum(ms)]
    return dict(
        frames=n, secs=round(sum(ms) / 1000, 1), avg=round(1000 * n / sum(ms), 1), median=round(1000 / med, 1),
        low1=round(low(.01), 1), low01=round(low(.001), 1), worst4s=round(min(win_fps), 1), max_ms=round(s[-1], 1),
        over20=sum(x > LATE_MS for x in s), over33=sum(x > VERY_LATE_MS for x in s),
        stutter=sum(x > 2 * med and x > 12 for x in s), long_frames=long_frames,
    )
