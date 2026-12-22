"""Moonlight's settings for one stream: a private copy that knows the desktop by one address only.

Moonlight streams from whichever of a host's saved addresses answers first, not from the one on its command line: on
2026-12-22 `moonlight stream <cable address>` streamed over Wi-Fi. It also saves a new address over the old one, which
breaks the user's own streams. So a stream gets its own folder beside the user's settings, with only the paired desktop
in it, at only the address asked for. Moonlight reads it because it holds portable.dat and is its working folder. The
user's file is read, never written. The copy holds Moonlight's private key: it is the user's alone (0700) and removed
when the stream closes.
"""
import re
import shutil
import urllib.request
from pathlib import Path

FOLDER = "gamekit-stream"
FILE = Path("Moonlight Game Streaming Project") / "Moonlight.ini"     # where a portable Moonlight looks
HTTP_PORT = 47989
HOST_KEY = re.compile(r"(\d+)\\(.+?)=(.*)")


class NotPaired(RuntimeError):
    """The user's Moonlight is not paired with the desktop that answers at the address."""


class DesktopSilent(RuntimeError):
    """No Sunshine answered at the address."""


def desktop_uuid(address: str) -> str:
    """The id of the Sunshine at the address, as Moonlight saves it with a host."""
    try:
        with urllib.request.urlopen(f"http://{address}:{HTTP_PORT}/serverinfo", timeout=5) as r:
            text = r.read().decode(errors="replace")
    except OSError as e:
        raise DesktopSilent(f"no Sunshine answers at {address}: {e}") from None
    m = re.search(r"<uniqueid>([^<]+)</uniqueid>", text)
    if m is None:
        raise DesktopSilent(f"what answers at {address} is not Sunshine")
    return m[1]


def pinned(text: str, uuid: str, address: str) -> str:
    """The settings with one host, the paired one with this uuid, at this address only, and no search for others."""
    sections: dict[str, list[str]] = {}
    current = sections.setdefault("General", [])
    for line in text.splitlines():
        if m := re.fullmatch(r"\[(.+)\]", line):
            current = sections.setdefault(m[1], [])
        elif line:
            current.append(line)
    hosts: dict[str, dict[str, str]] = {}
    for line in sections.pop("hosts", []):
        if m := HOST_KEY.fullmatch(line):
            hosts.setdefault(m[1], {})[m[2]] = m[3]
    host = next((h for h in hosts.values() if h.get("uuid") == uuid), None)
    if host is None or host.get("srvcert", "") in ("", "@ByteArray()"):
        raise NotPaired(f"Moonlight on this client is not paired with the desktop at {address}: `desk setup` pairs it")
    host = host | {"localaddress": address, "localport": str(HTTP_PORT), "manualaddress": address,
                   "manualport": str(HTTP_PORT), "remoteaddress": "", "remoteport": "0", "ipv6address": "",
                   "ipv6port": "0"}
    sections["General"] = [x for x in sections["General"] if not x.startswith("mdns=")] + ["mdns=false"]
    sections["hosts"] = [f"1\\{k}={v}" for k, v in host.items()] + ["size=1"]
    return "\n".join(f"[{name}]\n" + "\n".join(lines) + "\n" for name, lines in sections.items())


def prepare(user_settings: Path, address: str) -> Path:
    """Make the stream's own settings folder; it is Moonlight's working folder."""
    text = pinned(user_settings.read_text(), desktop_uuid(address), address)
    folder = user_settings.parent / FOLDER
    remove(folder)
    folder.mkdir(mode=0o700)
    (folder / "portable.dat").touch()
    (folder / FILE).parent.mkdir()
    (folder / FILE).write_text(text)
    return folder


def remove(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)
