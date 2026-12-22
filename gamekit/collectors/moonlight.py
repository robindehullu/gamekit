"""Moonlight's statistics block, printed to its log when a stream ends.

The keys are the measured quantities in snake case; values are numbers (ms, % or fps as the line says). A log with
no block raises NoStats: a stream that died early has none, and "0.00% lost" alone never proves a working stream.
"""
import re
from pathlib import Path

LINES = {
    "decode_fps": r"Decoding frame rate: ([\d.]+) FPS",
    "render_fps": r"Rendering frame rate: ([\d.]+) FPS",
    "host_latency_ms": r"Host processing latency min/max/average: ([\d.]+)/([\d.]+)/([\d.]+) ms",
    "lost_network_pct": r"Frames dropped by your network connection: ([\d.]+)%",
    "lost_jitter_pct": r"Frames dropped due to network jitter: ([\d.]+)%",
    "network_latency_ms": r"Average network latency: ([\d.]+) ms \(variance: ([\d.]+) ms\)",
    "decode_ms": r"Average decoding time: ([\d.]+) ms",
    "queue_delay_ms": r"Average frame queue delay: ([\d.]+) ms",
    "render_ms": r"Average rendering time \(including monitor V-sync latency\): ([\d.]+) ms",
}


SESSION_ADDRESS = re.compile(r"<sessionUrl0>rtsp\w*://(\[[^\]]+\]|[^:/<]+)")


class NoStats(ValueError):
    pass


def address(text: str) -> str | None:
    """The desktop's address the stream came from (the session's URL in the log); None when the log names none."""
    found = SESSION_ADDRESS.findall(text)
    return found[-1].strip("[]") if found else None


def parse(text: str) -> dict:
    """The last statistics block in the text."""
    out = {}
    for key, pat in LINES.items():
        found = re.findall(pat, text)
        if not found:
            continue
        last = found[-1]
        if isinstance(last, tuple):
            nums = [float(x) for x in last]
            if key == "host_latency_ms":
                out.update(host_latency_min_ms=nums[0], host_latency_max_ms=nums[1], host_latency_avg_ms=nums[2])
            elif key == "network_latency_ms":
                out.update(network_latency_ms=nums[0], network_latency_var_ms=nums[1])
        else:
            out[key] = float(last)
    if "decode_fps" not in out:
        raise NoStats("no Moonlight statistics block in the log")
    return out


def read(path: Path) -> dict:
    return parse(Path(path).read_text(errors="ignore"))
