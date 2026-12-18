"""Screenshots of a game window, and the check that a screenshot shows a known screen.

A screen is recognised by a region of static text (a menu label, a button hint): the region of the screenshot and the
stored reference image are both cut to bright pixels (grey above 150), and they match when those pixel sets overlap
by more than 60% (intersection over union). Text on a moving background passes; another menu does not.

Screenshots go through Xwayland (`xwininfo` finds the window by title, `xwd` dumps it), with the desktop session's
variables (DISPLAY, XAUTHORITY) taken from `[machine] session_env` in site.toml when it is set, so a run started over
ssh sees the same screen as the person at the machine; without it, the run's own session variables (a run started in a
terminal of the desktop session).
"""
import os
import re
import struct
import subprocess
from pathlib import Path

from PIL import Image

from . import site_config

BRIGHT = 150
MATCH = 0.6
SESSION_VARS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


class NoWindow(RuntimeError):
    pass


def overlap(region: Image.Image, reference: Image.Image) -> float:
    """Intersection over union of the bright pixels of two images of the same size."""
    if region.size != reference.size:
        raise ValueError(f"region is {region.size}, reference is {reference.size}")
    a = [x > BRIGHT for x in region.convert("L").tobytes()]
    b = [x > BRIGHT for x in reference.convert("L").tobytes()]
    return sum(x and y for x, y in zip(a, b)) / max(1, sum(x or y for x, y in zip(a, b)))


def shows(shot: Image.Image | None, region: list[int], reference: Image.Image) -> bool:
    """Whether the screenshot shows the reference at region [x, y, width, height]. No screenshot shows nothing."""
    if shot is None:
        return False
    x, y, w, h = region
    if x + w > shot.width or y + h > shot.height:
        return False
    return overlap(shot.crop((x, y, x + w, y + h)), reference) > MATCH


def session_env() -> dict[str, str]:
    """The desktop session's variables: from the script named by `[machine] session_env`, else this process's own."""
    if not site_config.has("machine", "session_env"):
        return {k: v for k, v in os.environ.items() if k in SESSION_VARS}
    script = site_config.path("machine", "session_env")
    out = subprocess.run(["bash", "-c", f'. "{script}" >/dev/null; env'], capture_output=True, text=True,
                         check=True).stdout
    env = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k in SESSION_VARS:
            env[k] = v
    return env


def grab(window_title: str, env: dict[str, str]) -> Image.Image:
    """A screenshot of the first window whose title matches window_title (a regular expression)."""
    tree = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True, env=env, check=True).stdout
    ids = [m.group(1) for line in tree.splitlines() if re.search(window_title, line, re.I)
           for m in [re.search(r"(0x[0-9a-f]+)", line)] if m]
    if not ids:
        raise NoWindow(f"no window titled like '{window_title}'")
    dump = subprocess.run(["xwd", "-silent", "-id", ids[0]], capture_output=True, env=env, check=True).stdout
    return from_xwd(dump)


def from_xwd(data: bytes) -> Image.Image:
    """An X window dump as an RGB image: 32-bit BGRX, or packed 24-bit BGR (Assassin's Creed Mirage's window)."""
    h = struct.unpack(">25I", data[:100])
    header_size, width, height, bits_per_pixel, bytes_per_line, ncolors = h[0], h[4], h[5], h[11], h[12], h[19]
    start = header_size + ncolors * 12
    return Image.frombuffer("RGB", (width, height), data[start:start + bytes_per_line * height], "raw",
                            "BGR" if bits_per_pixel == 24 else "BGRX", bytes_per_line, 1)


def load_reference(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGB")
