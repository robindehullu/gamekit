"""Sunshine's log on the desktop: the streaming sessions, so a stream pass can show its stream was open throughout.

Moonlight's statistics come from the client; this is the desktop's own account of the same stream. A session starts
at "New streaming session started" and ends at "CLIENT DISCONNECTED"; between them Sunshine names the encoder it
created and the bitrate it streams (the client's request less Sunshine's error-correction share), and logs a warning
for every packet send that failed. Timestamps are the desktop's local time. The encoder test Sunshine runs when it
starts creates encoders outside any session; those are not a session.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\]: \w+: (.*)$")
START = "New streaming session started"
END = "CLIENT DISCONNECTED"
ENCODER = re.compile(r"Creating encoder \[(\w+)\]")
BITRATE = re.compile(r"Streaming bitrate is (\d+)")
SEND_FAILED = re.compile(r"sendm?msg\(\) failed")


class NoSession(ValueError):
    """No Sunshine session was open over the whole window."""


@dataclass
class Session:
    started: float
    ended: float | None = None                  # None: still open when the log was read
    encoder: str | None = None
    bitrate_kbps: int | None = None
    send_failures: list[float] = field(default_factory=list)


def _time(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S.%f").timestamp()


def sessions(text: str) -> list[Session]:
    out: list[Session] = []
    cur = None
    for line in text.splitlines():
        m = LINE.match(line)
        if not m:
            continue
        t, msg = _time(m[1]), m[2]
        if msg.startswith(START):
            cur = Session(started=t)
            out.append(cur)
        elif cur is None:
            continue
        elif msg.startswith(END):
            cur.ended, cur = t, None
        elif e := ENCODER.search(msg):
            cur.encoder = e[1]
        elif b := BITRATE.search(msg):
            cur.bitrate_kbps = int(b[1]) // 1000
        elif SEND_FAILED.search(msg):
            cur.send_failures.append(t)
    return out


def during(text: str, t0: float, t1: float) -> dict:
    """The session open from t0 to t1, as stored with a pass; NoSession when none was open over the whole window. A
    session the log never ends (the client vanished) ends when the next one starts, and is open still if none does."""
    found = sessions(text)
    for i, s in enumerate(found):
        end = s.ended if s.ended is not None or i + 1 == len(found) else found[i + 1].started
        if s.started > t0 or (end is not None and end < t0):
            continue
        if end is not None and end < t1:
            raise NoSession(f"the Sunshine session ended {t1 - end:.0f} s before the measured window did")
        return {"encoder": s.encoder, "bitrate_kbps": s.bitrate_kbps, "seconds_open_before": round(t0 - s.started, 1),
                "send_failures": sum(t0 <= f <= t1 for f in s.send_failures)}
    raise NoSession("no Sunshine session was open when the measured window started")


def span(text: str) -> tuple[float, float] | None:
    """The first and the last time of one log file; None when it has no timed line."""
    times = [_time(m[1]) for line in text.splitlines() if (m := LINE.match(line))]
    return (times[0], times[-1]) if times else None


def open_during(text: str, t0: float, t1: float) -> list[Session]:
    """The sessions of one log file that were open at any moment from t0 to t1. A session the file never ends (the
    client vanished, Sunshine stopped, or the file ends) counts as open until the next session starts or the file
    ends."""
    out = []
    found = sessions(text)
    last = span(text)
    for i, s in enumerate(found):
        end = s.ended
        if end is None:
            end = found[i + 1].started if i + 1 < len(found) else last[1]
        if s.started <= t1 and end >= t0:
            out.append(s)
    return out


def read(path: Path, t0: float, t1: float) -> dict:
    return during(Path(path).read_text(errors="ignore"), t0, t1)
