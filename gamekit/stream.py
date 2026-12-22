"""Stream passes on the desktop: the mailbox between a stream run and its client, and what a pass stores about its
stream (DESIGN.md, "Stream runs").

The run writes one request at a time to data/client/<client>/request.json; the client reads it over SSH
(`gamekit client request`) and answers each open and close with a report (`gamekit client report`), kept in the
run's folder (data/runs/<run>/stream/report-<seq>.json). The run never trusts the client's word that a stream is
open: it waits for the session in Sunshine's log, and judges the pass by Sunshine's log over the measured seconds.
"""
import json
import os
from pathlib import Path

from . import site_config
from .collectors import moonlight, sunshine

OPEN_SECONDS = 120          # a stream not in Sunshine's log by then did not open
SETTLE_SECONDS = 5          # between the session starting and the driver's launch
REPORT_SECONDS = 120        # for the client's report after a close (Moonlight prints its statistics as it stops)
POLL_SECONDS = 2
MIN_DECODE_FPS = 25         # Sunshine sends ~30 fps even for a still picture; fewer decoded means frames did not arrive
APP = "Desktop"             # the Sunshine app a stream opens (~/.config/sunshine/apps.json): the desktop as it is
ENCODERS = {"H.264": "h264_nvenc", "HEVC": "hevc_nvenc", "AV1": "av1_nvenc"}   # Sunshine's encoder per codec


class StreamNotSetUp(RuntimeError):
    """A stream profile names a client this machine does not stream to ([stream_host] clients in site.toml)."""


def require_set_up(profile: dict, root: Path | None = None) -> None:
    """StreamNotSetUp unless this machine hosts streams to the profile's client; nothing for a profile without one."""
    who = profile["client"]
    if who is None:
        return
    if not site_config.has("stream_host", root=root):
        raise StreamNotSetUp(f"stream profile streams to {who}, but this machine hosts no streams (no [stream_host] in "
                             "site.toml): run it without a stream (-t no-stream)")
    if who not in site_config.stream_clients(root):
        raise StreamNotSetUp(f"stream profile streams to {who}, which this machine does not serve ([stream_host] "
                             f"clients in site.toml: {', '.join(site_config.stream_clients(root))})")


class StreamDidNotOpen(RuntimeError):
    """No new Sunshine session within OPEN_SECONDS of the request, or the client could not start Moonlight."""


class ClientBusy(RuntimeError):
    """The client's mailbox belongs to a run that is still running: one stream run per client at a time."""


class NoRequest(LookupError):
    """A client's report names no request the mailbox holds (a run that ended, or another run)."""


def moonlight_args(profile: dict, address: str) -> list[str]:
    """Moonlight's arguments for a stream profile (a stream spec's data), after the program itself."""
    return ["stream", address, APP, "--resolution", profile["resolution"], "--fps", str(profile["fps"]),
            "--bitrate", str(profile["bitrate_kbps"]), "--video-codec", profile["codec"], *profile.get("options", [])]


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)               # a reader sees the old file or the new one, never half of one


class Mailbox:
    """A client's mailbox on the desktop: its current request, and the reports of the run that posted it."""

    def __init__(self, root: Path, client: str):
        self.root, self.client = root, client
        self.dir = root / "data" / "client" / client

    @property
    def path(self) -> Path:
        return self.dir / "request.json"

    def request(self) -> dict:
        """The current request; {} when the client never had one."""
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def post(self, request: dict) -> None:
        _write_json(self.path, request)

    def _report_path(self, run_id: int, seq: int) -> Path:
        return self.root / "data" / "runs" / str(run_id) / "stream" / f"report-{seq}.json"

    def report(self, run_id: int, seq: int) -> dict | None:
        p = self._report_path(run_id, seq)
        return json.loads(p.read_text()) if p.exists() else None

    def put_report(self, run_id: int, seq: int, report: dict) -> Path:
        """Store the client's answer to request `seq` of run `run_id`; NoRequest unless that is the current one."""
        cur = self.request()
        if cur.get("run") != run_id or cur.get("seq") != seq:
            raise NoRequest(f"client {self.client}: request {seq} of run {run_id} is not the current one "
                            f"(run {cur.get('run')}, request {cur.get('seq')})")
        p = self._report_path(run_id, seq)
        _write_json(p, report)
        return p

    def require_free(self, run_status) -> None:
        """ClientBusy when the request's run is still running; run_status(run id) is its status in the database."""
        run_id = self.request().get("run")
        if run_id is not None and run_status(run_id) == "running":
            raise ClientBusy(f"client {self.client} serves run {run_id}, which is still running")


class Link:
    """One stream run's side of the mailbox: open a stream before a pass, close it after, judge what it delivered.
    `machine` gives the clock, sleep and Sunshine's log (runner.Machine)."""

    def __init__(self, root: Path, run_id: int, profile, machine, log=print):
        self.run_id, self.profile, self.machine, self.log = run_id, profile, machine, log
        self.client = profile.data["client"]
        self.mailbox = Mailbox(root, self.client)
        self.seq = 0
        self.address = None         # the address the open stream was asked to use

    def _post(self, want: str, **extra) -> int:
        self.seq += 1
        self.mailbox.post(dict(run=self.run_id, seq=self.seq, want=want, posted=self.machine.clock(), **extra))
        return self.seq

    def _wait_report(self, seq: int, seconds: float) -> dict | None:
        t0 = self.machine.clock()
        while True:
            report = self.mailbox.report(self.run_id, seq)
            if report is not None:
                return report
            if self.machine.clock() - t0 >= seconds:
                return None
            self.machine.sleep(POLL_SECONDS)

    def open(self) -> dict:
        """Ask the client to open the stream and wait for its session in Sunshine's log; the session's start.
        StreamDidNotOpen when the client reports Moonlight failed, or no session starts within OPEN_SECONDS."""
        posted = self.machine.clock()
        address = self.address = site_config.value("stream_host", "sunshine_address")
        seq = self._post("open", moonlight=moonlight_args(self.profile.data, address), address=address,
                         resolution=self.profile.data["resolution"])

        while True:             # the client's "open" is not proof: only a session in Sunshine's log is
            s = next((s for s in sunshine.sessions(self.machine.sunshine_log()) if s.started >= posted), None)
            if s is not None:
                break
            report = self.mailbox.report(self.run_id, seq)
            if report is not None and report.get("state") == "failed":
                raise StreamDidNotOpen(f"client {self.client} could not start Moonlight: {report.get('error')}")
            if self.machine.clock() - posted >= OPEN_SECONDS:
                raise StreamDidNotOpen(f"no Sunshine session started within {OPEN_SECONDS} s of asking client "
                                       f"{self.client} to open the stream")
            self.machine.sleep(POLL_SECONDS)
        self.machine.sleep(SETTLE_SECONDS)
        return {"session_started": s.started}

    def close(self) -> dict | None:
        """Ask the client to close the stream; its report (Moonlight's log, ping, its own state), None if none came."""
        return self._wait_report(self._post("close"), REPORT_SECONDS)

    def end(self, status: str) -> None:
        """Tell the client the run is over, so it stops serving."""
        self._post("end", status=status)

    def judge(self, report: dict | None, t0: float, t1: float, pass_dir: Path, rep: int) -> tuple[dict, list[str]]:
        """What the pass stores about its stream (stream_json) and why the stream makes it invalid, if it does.
        Moonlight's log is kept as moonlight-rep<rep>.log in the pass's folder."""
        out = {"profile": self.profile.name, "client": self.client}
        invalid = []
        try:
            out["sunshine"] = sunshine.during(self.machine.sunshine_log(), t0, t1)
        except sunshine.NoSession as e:
            invalid.append(f"stream: {e}")
        else:
            want = ENCODERS[self.profile.data["codec"]]
            if out["sunshine"]["encoder"] != want:
                invalid.append(f"stream: Sunshine encoded with {out['sunshine']['encoder']}, the profile wants {want}")
        if report is None:
            invalid.append(f"stream: no report from client {self.client} within {REPORT_SECONDS} s of the close")
            return out, invalid
        out["client_state"] = report.get("client")
        out["ping"] = ping = report.get("ping")
        log_text = report.get("log") or ""
        log_path = pass_dir / f"moonlight-rep{rep}.log"
        log_path.write_text(log_text)
        out["moonlight_log"] = log_path.name
        out["address"] = used = moonlight.address(log_text)
        if used != self.address:            # another address can be another network: Wi-Fi instead of the cable
            invalid.append(f"stream: Moonlight streamed from {used or 'an address its log does not name'}, "
                           f"the run asked for {self.address}")
        try:
            out["moonlight"] = stats = moonlight.parse(log_text)
        except moonlight.NoStats as e:
            invalid.append(f"stream: {e}")
        else:
            if stats["decode_fps"] < MIN_DECODE_FPS:
                invalid.append(f"stream: Moonlight decoded {stats['decode_fps']} fps, under {MIN_DECODE_FPS}: "
                               "frames did not arrive")
        if not ping or not ping.get("received"):
            invalid.append("stream: the client's ping to the desktop got no answer")
        return out, invalid
