"""`gamekit client run`, on a stream client: start a stream run on the desktop and serve its stream requests
(DESIGN.md, "Stream runs"; ported from the 5 Pro's hidden-stream.sh and stream-bitrate.sh).

The client opens and closes Moonlight when the desktop's run asks (stream.Mailbox), and answers each close with
Moonlight's log, the ping it ran to the desktop during the stream and its own state. It judges nothing: the desktop
checks the stream in Sunshine's log and judges the pass. Every call to the desktop is one short SSH command, tried
again while the link is down, so a choked Wi-Fi link stalls the client, never the run.
"""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import code_state, environment, moonlight_settings, site_config, specs

POLL_SECONDS = 2
RETRY_SECONDS = 300          # how long a failing SSH call is tried again before the client gives up
START_SECONDS = 12           # Moonlight is judged started (or not) this long after it was launched (hidden-stream.sh)
DISPLAY_SECONDS = 10         # for Weston's socket, then Xwayland's, to appear
WESTON_SOCKET = "gamekit-hidden"     # the Wayland display of the client's own invisible screen
STOP_SECONDS = 15
LOG_DIR = Path("~/.cache/gamekit-stream").expanduser()   # the client keeps every Moonlight log it made


class DesktopUnreachable(RuntimeError):
    """SSH to the desktop failed for RETRY_SECONDS."""


class DesktopRefused(RuntimeError):
    """gamekit on the desktop ended with an error (its message is this one's)."""


class MoonlightFailed(RuntimeError):
    """Moonlight or its hidden display did not start; the message has the end of Moonlight's log."""


class MoonlightRunning(RuntimeError):
    """A Moonlight the client did not start is running: the client never touches it."""


class NoWeston(RuntimeError):
    """Weston, which draws the stream on an invisible screen, is not installed on this client."""


class NotAStream(RuntimeError):
    """`gamekit client run` was given a stream profile without this client."""


class Desktop:
    """The desktop as a client reaches it: `gamekit` there, one SSH call per command."""

    def __init__(self, root: Path | None = None, sleep=time.sleep, clock=time.monotonic):
        me = site_config.stream_client(root)
        self.host, self.checkout = me["desktop_ssh"], me["desktop_checkout"]
        self.sleep, self.clock = sleep, clock

    def gamekit(self, *args: str, stdin: str | None = None) -> str:
        """The command's output. An SSH failure (exit 255) is tried again for RETRY_SECONDS; gamekit's own error
        raises DesktopRefused at once."""
        remote = f"cd {self.checkout} && .venv/bin/gamekit {shlex.join(args)}"
        t0 = self.clock()
        while True:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", self.host, remote],
                               input=stdin, capture_output=True, text=True)
            if r.returncode == 0:
                return r.stdout
            if r.returncode != 255:
                raise DesktopRefused((r.stderr or r.stdout).strip())
            if self.clock() - t0 > RETRY_SECONDS:
                raise DesktopUnreachable(f"ssh {self.host} failed for {RETRY_SECONDS} s: {r.stderr.strip()}")
            self.sleep(5)


def parse_ping(text: str) -> dict | None:
    """The summary `ping` prints when it is stopped; None when it printed none."""
    m = re.search(r"(\d+) packets transmitted, (\d+) received", text)
    if not m:
        return None
    out = {"sent": int(m[1]), "received": int(m[2])}
    out["loss_pct"] = round(100 * (1 - out["received"] / out["sent"]), 2) if out["sent"] else None
    rtt = re.search(r"rtt min/avg/max/mdev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms", text)
    if rtt:
        out.update(rtt_min_ms=float(rtt[1]), rtt_avg_ms=float(rtt[2]), rtt_max_ms=float(rtt[3]),
                   rtt_mdev_ms=float(rtt[4]))
    return out


def _pids(name: str) -> list[int]:
    r = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


def _stop(proc: subprocess.Popen | None, sig=signal.SIGTERM) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.send_signal(sig)
    try:
        proc.wait(STOP_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class HiddenStream:
    """Moonlight on an invisible screen of this client (Xwayland in a headless Weston), and a ping to the desktop while
    it streams. Opens no window in the user's session. Touches only the processes it started."""

    def __init__(self, name: str, root: Path | None = None):
        c = site_config.stream_client(root)
        if c["name"] != name:
            raise NotAStream(f"this machine is stream client {c['name']} ([stream_client] name), not {name}")
        self.name = name
        self.moonlight = shlex.split(c["moonlight"])
        self.moonlight_settings = Path(c["moonlight_settings"]).expanduser()
        self.settings_folder: Path | None = None
        self.version_command = c["moonlight_version"]
        self.display = c["xwayland_display"]
        self.wifi_interface = c["wifi_interface"]
        self.weston = self.xwayland = self.viewer = self.ping = None
        self.moonlight_pids: list[int] = []
        self.log_path: Path | None = None

    def require_none_running(self) -> None:
        if _pids("moonlight"):
            raise MoonlightRunning("a Moonlight stream is already open on this client; close it first")

    def require_weston(self) -> None:
        if shutil.which("weston") is None:
            raise NoWeston("weston is not installed on this client: it draws the stream on an invisible screen "
                           "(`sudo apt install weston`)")

    def _weston_socket(self) -> Path:
        return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / WESTON_SOCKET

    def _wait_socket(self, proc: subprocess.Popen, socket: Path, what: str) -> None:
        t0 = time.monotonic()
        while not socket.exists():
            if proc.poll() is not None or time.monotonic() - t0 > DISPLAY_SECONDS:
                self.stop()
                raise MoonlightFailed(f"{what} did not start")
            time.sleep(0.2)

    def _socket(self) -> Path:
        return Path("/tmp/.X11-unix") / f"X{self.display.lstrip(':')}"

    def start(self, args: list[str], resolution: str, address: str, tag: str) -> None:
        """Open the stream; MoonlightFailed when Weston, Xwayland or Moonlight is not running START_SECONDS later."""
        self.require_none_running()
        self.require_weston()
        if self._socket().exists():
            raise MoonlightFailed(f"display {self.display} is taken ({self._socket()} exists)")
        try:
            self.settings_folder = moonlight_settings.prepare(self.moonlight_settings, address)
        except (moonlight_settings.NotPaired, moonlight_settings.DesktopSilent) as e:
            raise MoonlightFailed(str(e)) from None
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / f"{time.strftime('%F_%H-%M-%S')}-{tag}.log"
        # The headless backend opens no window: it draws at 60 Hz whatever the user's session shows.
        width, height = resolution.split("x")
        self.weston = subprocess.Popen(["weston", "--no-config", "--backend=headless", "--renderer=gl",
                                        f"--width={width}", f"--height={height}", "--idle-time=0",
                                        f"--socket={WESTON_SOCKET}"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self._wait_socket(self.weston, self._weston_socket(), "weston")
        # -noreset: Moonlight opens and closes a connection before Qt opens its own. A server that resets when its last
        # client leaves refuses connections meanwhile, and Moonlight then fails to start.
        self.xwayland = subprocess.Popen(["Xwayland", self.display, "-geometry", resolution, "-decorate", "-noreset"],
                                         env={**os.environ, "WAYLAND_DISPLAY": WESTON_SOCKET},
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self._wait_socket(self.xwayland, self._socket(), f"Xwayland {self.display}")
        with open(self.log_path, "w") as log:
            self.viewer = subprocess.Popen([*self.moonlight, *args, "--display-mode", "windowed"],
                                           cwd=self.settings_folder,
                                           env={**os.environ, "DISPLAY": self.display}, stdout=log,
                                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        self.ping = subprocess.Popen(["ping", "-q", "-i", "0.25", "-W", "2", address], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True)
        time.sleep(START_SECONDS)
        self.moonlight_pids = _pids("moonlight")
        if self.viewer.poll() is not None or not self.moonlight_pids:
            tail = self.log_path.read_text(errors="ignore").strip().splitlines()[-5:]
            self.stop()
            raise MoonlightFailed(" | ".join(tail) or "Moonlight exited without a log")

    def stop(self) -> tuple[str, dict | None]:
        """Close the stream (Moonlight prints its statistics as it stops); Moonlight's log and the ping summary."""
        for pid in self.moonlight_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if self.viewer is not None and self.moonlight_pids:
            try:
                self.viewer.wait(STOP_SECONDS)      # it ends once Moonlight has, after printing its statistics
            except subprocess.TimeoutExpired:
                pass
        _stop(self.viewer)
        _stop(self.xwayland)
        _stop(self.weston)
        if self.settings_folder is not None:
            moonlight_settings.remove(self.settings_folder)
            self.settings_folder = None
        ping = None
        if self.ping is not None:
            _stop(self.ping, signal.SIGINT)         # SIGINT makes ping print its summary
            ping = parse_ping(self.ping.stdout.read())
        self.weston = self.xwayland = self.viewer = self.ping = None
        self.moonlight_pids = []
        text = self.log_path.read_text(errors="ignore") if self.log_path and self.log_path.exists() else ""
        return text, ping

    def state(self) -> dict:
        """What the desktop stores about this client with each pass."""
        r = subprocess.run(["bash", "-c", self.version_command], capture_output=True, text=True)
        weston = subprocess.run(["weston", "--version"], capture_output=True, text=True).stdout.strip()
        return {"name": self.name, "screen": f"{weston} headless", "code": code_state.code_state(),
                "moonlight": r.stdout.strip() or None,
                "wifi_bssid": environment.wifi_bssid(self.wifi_interface)}


def serve(desktop, hidden, client: str, log=print, sleep=time.sleep) -> int:
    """Serve the client's mailbox until its run ends; 0 when the run is done, 1 otherwise."""
    handled, run_id = 0, None
    try:
        while True:
            req = json.loads(desktop.gamekit("client", "request", client))
            if req.get("want") == "start":
                if not req.get("alive"):
                    log(f"the run did not start on the desktop:\n{req.get('log_tail', '')}")
                    return 1
            elif req.get("run") is not None:
                if run_id is None:
                    run_id = req["run"]
                    log(f"serving run {run_id}")
                elif req["run"] != run_id:
                    log(f"run {req['run']} took the mailbox; run {run_id} is over")
                    return 1
                if req.get("want") == "end" or req.get("run_status") != "running":
                    status = req.get("status") or req.get("run_status")
                    log(f"run {run_id}: {status}" + (f": {req['run_error']}" if req.get("run_error") else ""))
                    return 0 if status == "done" else 1
                if req["seq"] > handled:
                    handled = req["seq"]
                    report = _answer(req, hidden, log)
                    desktop.gamekit("client", "report", client, str(run_id), str(handled), stdin=json.dumps(report))
            sleep(POLL_SECONDS)
    finally:
        hidden.stop()


def _answer(req: dict, hidden, log) -> dict:
    if req["want"] == "open":
        for attempt in (1, 2):              # a first start that fails is tried once more (stream-bitrate.sh)
            try:
                hidden.start(req["moonlight"], req["resolution"], req["address"],
                             f"run{req['run']}-{req['seq']}-{attempt}")
            except (MoonlightFailed, MoonlightRunning) as e:
                log(f"request {req['seq']}: Moonlight failed (attempt {attempt}): {e}")
                if attempt == 2 or isinstance(e, MoonlightRunning):
                    return {"state": "failed", "error": str(e)}
            else:
                log(f"request {req['seq']}: stream open")
                return {"state": "open"}
    text, ping = hidden.stop()
    log(f"request {req['seq']}: stream closed" + (f", ping loss {ping['loss_pct']}%" if ping else ", no ping"))
    return {"state": "closed", "log": text, "ping": ping, "client": hidden.state()}


def run(suite: str, configs: list[str], stream_name: str, sync: bool = False, root: Path | None = None,
        desktop=None, hidden_for=HiddenStream, log=print) -> int:
    """`gamekit client run`: start `gamekit run ... --detach` on the desktop and serve its stream until it ends. The
    client's name is the stream profile's `client` in this checkout; the desktop's profile decides the stream."""
    client = specs.load(root)["stream"][stream_name].data["client"]
    if client is None:
        raise NotAStream(f"stream profile {stream_name} opens no stream: start that run on the desktop")
    hidden = hidden_for(client, root)
    hidden.require_none_running()
    hidden.require_weston()
    desktop = desktop or Desktop(root)
    args = ["run", "-s", suite, *sum((["-c", c] for c in configs), []), "-t", stream_name, "--detach"]
    started = json.loads(desktop.gamekit(*args, *(["--sync"] if sync else [])).strip().splitlines()[-1])
    if started["client"] != client:
        raise NotAStream(f"on the desktop, stream profile {stream_name} streams to {started['client']}, here to "
                         f"{client}: the checkouts differ")
    log(f"run started on the desktop (output in {started['log']} there); serving its stream as {client}")
    return serve(desktop, hidden, client, log)
