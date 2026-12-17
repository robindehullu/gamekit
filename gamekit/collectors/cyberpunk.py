"""Reading Cyberpunk 2077's own benchmark results: one folder `benchmarkResults/benchmark_<time>/` per benchmark,
holding `frames.csv` (one row per frame) and `summary.json` (the game's averages and the settings it ran with)."""
import json
from pathlib import Path

FRAME_COLUMN = "Frame time (ms)"


class NoFrameColumn(ValueError):
    pass


def frames(folder: Path) -> list[float]:
    """Frame times in ms, in order. The column is found from the header (data rows have one value fewer than it)."""
    lines = (folder / "frames.csv").read_text().splitlines()
    header = [c.strip() for c in lines[0].split(",")]
    if FRAME_COLUMN not in header:
        raise NoFrameColumn(f"{folder / 'frames.csv'}: no column '{FRAME_COLUMN}'")
    i = header.index(FRAME_COLUMN)
    return [float(line.split(",")[i]) for line in lines[1:] if line.strip()]


def summary(folder: Path) -> dict:
    """The `Data` block of summary.json: averageFps, time, frameNumber, presetName, renderWidth, DLSS fields..."""
    return json.loads((folder / "summary.json").read_text())["Data"]
