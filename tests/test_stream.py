"""Stream runs (DESIGN.md, "Stream runs"): the desktop's side (gamekit/stream.py in gamekit/runner.py) against a fake
client and a fake Sunshine log, and the client's side (gamekit/client.py) against a fake desktop and hidden window."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from gamekit import cli, client, paths, runner, site_config, specs, stream, sync

from conftest import migrated
from test_runner import CONFIGS, SUITE, FakeDriver, FakeMachine, start

PROFILE = "moonlight-5pro-1600p-35mbit"
FIX = Path(__file__).parent / "fixtures"
MOONLIGHT_LOG = (FIX / "moonlight.log").read_text()
PING = {"sent": 400, "received": 399, "loss_pct": 0.25, "rtt_avg_ms": 4.1}


def stamp(t: float) -> str:
    return f"[{datetime.fromtimestamp(t):%Y-%m-%d %H:%M:%S}.{int(t % 1 * 1000):03d}]"


class FakeClient:
    """Answers the mailbox as `gamekit client run` would, and writes what Sunshine would log about it. The run's
    clock is the machine's; a pass's seconds pass while the driver plays (StreamDriver)."""

    def __init__(self, root, opens=True, report=True, log=MOONLIGHT_LOG, encoder="hevc_nvenc", drop_at=None,
                 session_after=0):
        self.box = stream.Mailbox(root, "legion-5pro")
        self.opens, self.report, self.log, self.encoder, self.drop_at = opens, report, log, encoder, drop_at
        self.session_after, self.pending = session_after, None     # Sunshine logs the session this much later
        self.sunshine, self.handled, self.requests = [], 0, []

    def _session(self, t: float):
        self.sunshine += [f"{stamp(t)}: Info: New streaming session started [active sessions: 1]",
                          f"{stamp(t)}: Info: Creating encoder [{self.encoder}]",
                          f"{stamp(t)}: Info: Streaming bitrate is 26988000"]
        if self.drop_at is not None:
            self.sunshine.append(f"{stamp(self.drop_at)}: Info: CLIENT DISCONNECTED")

    def step(self, now: float):
        if self.pending is not None and now >= self.pending:
            self._session(self.pending)
            self.pending = None
        req = self.box.request()
        if not req or req.get("want") not in ("open", "close") or req["seq"] <= self.handled:
            return
        self.handled = req["seq"]
        self.requests.append(req)
        if req["want"] == "open":
            if self.opens == "failed":
                self.box.put_report(req["run"], req["seq"], {"state": "failed", "error": "Qt Fatal: no display :9"})
            elif self.opens:
                if self.session_after:
                    self.pending = now + self.session_after
                else:
                    self._session(now)
                self.box.put_report(req["run"], req["seq"], {"state": "open"})
        else:
            if self.opens is True and self.drop_at is None:
                self.sunshine.append(f"{stamp(now)}: Info: CLIENT DISCONNECTED")
            if self.report:
                self.box.put_report(req["run"], req["seq"], {"state": "closed", "log": self.log, "ping": PING,
                                                             "client": {"name": "legion-5pro", "moonlight": "6.2.0"}})


class StreamMachine(FakeMachine):
    def __init__(self, fake_client, **kw):
        super().__init__(**kw)
        self.client, self.now = fake_client, 500.0

    def sleep(self, s):
        super().sleep(s)
        self.client.step(self.now)

    def sunshine_log(self):
        return "\n".join(self.client.sunshine) + "\n"


class StreamDriver(FakeDriver):
    """A pass takes its measured seconds: the clock is past wall_end when it returns."""

    def __init__(self, machine, **kw):
        super().__init__(**kw)
        self.machine = machine

    def __call__(self, *a):
        p = super().__call__(*a)
        self.machine.now = p.wall_end + 1
        return p


def stream_run(repo, passes=1, **client_kw):
    con, sp, _, _ = start(repo)
    machine = StreamMachine(FakeClient(repo, **client_kw))
    driver = StreamDriver(machine)
    todo = specs.plan(sp, SUITE, CONFIGS, PROFILE)[:passes]
    return con, sp, machine, driver, todo


def test_a_stream_run_opens_and_closes_a_stream_per_pass_and_stores_it(repo):
    con, sp, machine, driver, todo = stream_run(repo, passes=2)
    run_id = runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)

    assert [r["want"] for r in machine.client.requests] == ["open", "close", "open", "close"]
    first = machine.client.requests[0]
    assert first["moonlight"] == ["stream", "192.0.2.10", "Desktop", "--resolution", "2560x1600", "--fps", "60",
                                  "--bitrate", "35000", "--video-codec", "HEVC", "--no-vsync", "--no-frame-pacing",
                                  "--no-yuv444", "--no-absolute-mouse"]
    assert first["address"] == "192.0.2.10" and first["resolution"] == "2560x1600"
    assert stream.Mailbox(repo, "legion-5pro").request()["want"] == "end"       # the client stops serving

    rows = con.execute("SELECT * FROM pass ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["ok", "ok"] and all(r["invalid_reason"] is None for r in rows)
    s = json.loads(rows[0]["stream_json"])
    assert s["profile"] == PROFILE and s["client"] == "legion-5pro" and s["address"] == "192.0.2.10"
    assert s["sunshine"]["encoder"] == "hevc_nvenc" and s["sunshine"]["bitrate_kbps"] == 26988
    assert s["moonlight"]["decode_fps"] == 59.97 and s["ping"] == PING
    assert s["client_state"]["moonlight"] == "6.2.0"
    log = repo / "data" / "runs" / str(run_id) / rows[0]["scenario"] / s["moonlight_log"]
    assert log.read_text() == MOONLIGHT_LOG
    assert (repo / "data" / "runs" / str(run_id) / "stream" / "report-2.json").exists()
    assert "session_started" in json.loads(rows[0]["notes_json"])["stream"]


def test_a_stream_that_does_not_open_is_the_passs_error_and_ends_the_run(repo):
    con, sp, machine, driver, todo = stream_run(repo, passes=2, opens=False)
    with pytest.raises(stream.StreamDidNotOpen, match="no Sunshine session started"):
        runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    assert not driver.calls                                   # no game was launched
    assert [r["want"] for r in machine.client.requests] == ["open", "close"]
    p = con.execute("SELECT status, error FROM pass").fetchone()
    assert p["status"] == "error" and p["error"].startswith("StreamDidNotOpen")
    assert con.execute("SELECT status FROM run").fetchone()[0] == "error"
    last = stream.Mailbox(repo, "legion-5pro").request()
    assert (last["want"], last["status"]) == ("end", "error")


def test_moonlight_failing_on_the_client_is_reported_at_once(repo):
    con, sp, machine, driver, todo = stream_run(repo, opens="failed")
    with pytest.raises(stream.StreamDidNotOpen, match="Qt Fatal: no display :9"):
        runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    assert machine.now < 500 + stream.OPEN_SECONDS                # it did not wait for the timeout


def test_the_clients_open_is_not_proof_the_run_waits_for_sunshines_session(repo):
    con, sp, machine, driver, todo = stream_run(repo, session_after=30)
    runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    p = con.execute("SELECT status, invalid_reason FROM pass").fetchone()
    assert p["status"] == "ok" and p["invalid_reason"] is None and len(driver.calls) == 1


DEAD_LOG = MOONLIGHT_LOG.replace("Decoding frame rate: 59.97 FPS", "Decoding frame rate: 0.00 FPS")


@pytest.mark.parametrize("client_kw, says", [
    (dict(drop_at=1012.0), "stream: the Sunshine session ended"),
    (dict(encoder="h264_nvenc"), "Sunshine encoded with h264_nvenc, the profile wants hevc_nvenc"),
    (dict(report=False), "stream: no report from client legion-5pro"),
    (dict(log="00:00:01 - SDL Info (0): Starting video stream...\n"), "no Moonlight statistics block"),
    (dict(log=MOONLIGHT_LOG.replace("rtspenc://192.0.2.10", "rtspenc://198.51.100.7")),
     "Moonlight streamed from 198.51.100.7, the run asked for 192.0.2.10"),
    (dict(log=MOONLIGHT_LOG.replace("sessionUrl0", "x")), "an address its log does not name"),
    (dict(log=DEAD_LOG), "Moonlight decoded 0.0 fps, under 25: frames did not arrive"),
])
def test_a_stream_that_did_not_hold_makes_the_pass_invalid(repo, client_kw, says):
    con, sp, machine, driver, todo = stream_run(repo, **client_kw)
    runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    p = con.execute("SELECT status, invalid_reason, frames_path FROM pass").fetchone()
    assert p["status"] == "ok" and says in p["invalid_reason"] and p["frames_path"]
    assert con.execute("SELECT count(*) FROM metric").fetchone()[0] == 1     # the frames are still measured


def test_one_stream_run_per_client_at_a_time(repo):
    con, sp, machine, driver, todo = stream_run(repo)
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'running')")
    con.commit()
    stream.Mailbox(repo, "legion-5pro").post({"run": 1, "seq": 3, "want": "close"})
    with pytest.raises(stream.ClientBusy, match="serves run 1"):
        runner.run(con, repo, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    assert con.execute("SELECT count(*) FROM run").fetchone()[0] == 1 and not driver.calls


def test_a_report_for_another_request_is_refused(repo):
    box = stream.Mailbox(repo, "legion-5pro")
    box.post({"run": 4, "seq": 2, "want": "close"})
    with pytest.raises(stream.NoRequest):
        box.put_report(4, 1, {"state": "closed"})
    with pytest.raises(stream.NoRequest):
        box.put_report(3, 2, {"state": "closed"})
    assert box.put_report(4, 2, {"state": "closed"}).name == "report-2.json"


def test_cli_dry_run_says_who_must_serve_a_stream_run(repo, capsys):
    sync.run(migrated(paths.db_path()), repo, log=lambda *a: None)
    args = ["run", "-s", SUITE, *sum((["-c", c] for c in CONFIGS), []), "-t", PROFILE, "--dry-run"]
    assert cli.main(args) == 0
    assert "stream: one per pass on legion-5pro, which must serve it" in capsys.readouterr().out


def test_cli_client_request_adds_the_runs_status(repo, capsys):
    con = migrated(paths.db_path())
    assert cli.main(["client", "request", "legion-5pro"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status, error) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'error', 'StreamDidNotOpen: no session')")
    con.commit()
    stream.Mailbox(repo, "legion-5pro").post({"run": 1, "seq": 1, "want": "open"})
    assert cli.main(["client", "request", "legion-5pro"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run_status"] == "error" and out["run_error"].startswith("StreamDidNotOpen")


def test_cli_client_request_shows_a_detached_run_that_died_before_it_started(repo, capsys):
    migrated(paths.db_path())
    box = stream.Mailbox(repo, "legion-5pro")
    (repo / "data" / "detached").mkdir(parents=True)
    (repo / "data" / "detached" / "x.log").write_text("error: a sync is due\n")
    box.post({"want": "start", "log": "data/detached/x.log"})
    (box.dir / "detached.pid").write_text("999999999")          # no such process
    assert cli.main(["client", "request", "legion-5pro"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["alive"] is False and "a sync is due" in out["log_tail"]


# ---------- the client's side ----------

class FakeDesktop:
    """Plays the desktop for client.serve: hands out `requests` in turn and keeps the reports."""

    def __init__(self, requests):
        self.requests, self.reports, self.calls = list(requests), [], []

    def gamekit(self, *args, stdin=None):
        self.calls.append(args)
        if args[:2] == ("client", "request"):
            return json.dumps(self.requests.pop(0) if len(self.requests) > 1 else self.requests[0])
        if args[:2] == ("client", "report"):
            self.reports.append((args[3], args[4], json.loads(stdin)))
            return "data/runs/1/stream/report.json\n"
        if args[0] == "run":
            return '{"client": "legion-5pro", "log": "data/detached/x.log", "pid": 12}\n'
        raise AssertionError(args)


class FakeHidden:
    def __init__(self, fail=None):
        self.fail, self.started, self.stops, self.attempts = fail, [], 0, 0

    def require_none_running(self):
        pass

    def require_weston(self):
        pass

    def start(self, args, resolution, address, tag):
        self.attempts += 1
        if self.fail:
            raise client.MoonlightFailed(self.fail)
        self.started.append((args, resolution, address, tag))

    def stop(self):
        self.stops += 1
        return MOONLIGHT_LOG, PING

    def state(self):
        return {"name": "legion-5pro"}


def req(seq, want, **kw):
    return {"run": 7, "seq": seq, "want": want, "run_status": "running", "moonlight": ["stream", "1.2.3.4"],
            "address": "1.2.3.4", "resolution": "2560x1600", **kw}


def test_serve_answers_each_request_once_and_stops_at_the_end():
    desktop = FakeDesktop([{"want": "start", "alive": True}, req(1, "open"), req(1, "open"), req(2, "close"),
                           req(3, "end", status="done")])
    hidden = FakeHidden()
    assert client.serve(desktop, hidden, "legion-5pro", log=lambda *a: None, sleep=lambda s: None) == 0
    assert hidden.started == [(["stream", "1.2.3.4"], "2560x1600", "1.2.3.4", "run7-1-1")]
    assert [(r[0], r[1], r[2]["state"]) for r in desktop.reports] == [("7", "1", "open"), ("7", "2", "closed")]
    closed = desktop.reports[1][2]
    assert closed["log"] == MOONLIGHT_LOG and closed["ping"] == PING and closed["client"]["name"] == "legion-5pro"


def test_serve_tries_moonlight_twice_then_reports_it_failed_and_ends_with_the_runs_error():
    desktop = FakeDesktop([req(1, "open"), req(1, "open", run_status="error", run_error="StreamDidNotOpen: x")])
    hidden = FakeHidden(fail="Qt Fatal: no display :9")
    assert client.serve(desktop, hidden, "legion-5pro", log=lambda *a: None, sleep=lambda s: None) == 1
    assert desktop.reports == [("7", "1", {"state": "failed", "error": "Qt Fatal: no display :9"})]
    assert hidden.attempts == 2
    assert hidden.stops == 1                                    # whatever was started is stopped


def test_serve_ends_when_the_detached_run_died_before_its_first_request():
    lines = []
    desktop = FakeDesktop([{"want": "start", "alive": False, "log_tail": "error: a sync is due"}])
    assert client.serve(desktop, FakeHidden(), "legion-5pro", log=lines.append, sleep=lambda s: None) == 1
    assert "a sync is due" in lines[0]


def test_client_run_starts_the_run_detached_and_serves_it(repo):
    desktop = FakeDesktop([req(1, "end", status="done")])
    assert client.run(SUITE, CONFIGS, PROFILE, sync=True, desktop=desktop, hidden_for=lambda name, root: FakeHidden(),
                      log=lambda *a: None) == 0
    assert desktop.calls[0] == ("run", "-s", SUITE, "-c", CONFIGS[0], "-c", CONFIGS[1], "-t", PROFILE, "--detach",
                                "--sync")


def test_client_run_refuses_a_profile_without_a_stream(repo):
    with pytest.raises(client.NotAStream):
        client.run(SUITE, CONFIGS, "no-stream", desktop=FakeDesktop([{}]), hidden_for=lambda n, r: FakeHidden())


def test_ping_summary():
    text = ("--- 192.0.2.10 ping statistics ---\n400 packets transmitted, 396 received, 1% packet loss, "
            "time 99830ms\nrtt min/avg/max/mdev = 1.912/4.733/88.120/6.006 ms\n")
    assert client.parse_ping(text) == {"sent": 400, "received": 396, "loss_pct": 1.0, "rtt_min_ms": 1.912,
                                       "rtt_avg_ms": 4.733, "rtt_max_ms": 88.12, "rtt_mdev_ms": 6.006}
    assert client.parse_ping("ping: connect: Network is unreachable\n") is None


def test_the_tests_cannot_reach_a_real_client_or_desktop(repo):
    from conftest import RealDesktopInTest
    with pytest.raises(RealDesktopInTest):
        client.Desktop(repo).gamekit("client", "request", "legion-5pro")
    with pytest.raises(RealDesktopInTest):
        client.HiddenStream("legion-5pro", repo).start([], "2560x1600", "1.2.3.4", "t")


def test_a_machine_that_hosts_no_streams_refuses_a_stream_profile(laptop, capsys):
    con, sp, machine, driver, todo = stream_run(laptop)
    with pytest.raises(stream.StreamNotSetUp, match=r"hosts no streams \(no \[stream_host\] in site.toml\)"):
        runner.run(con, laptop, sp, SUITE, PROFILE, todo, machine=machine, play=driver, log=lambda *a: None)
    assert con.execute("SELECT COUNT(*) FROM run").fetchone()[0] == 0
    sync.run(con, laptop)
    assert cli.main(["run", "-s", SUITE, *sum((["-c", c] for c in CONFIGS), []), "-t", PROFILE, "--dry-run"]) == 0
    assert "  stream: refuses: stream profile moonlight-5pro-1600p-35mbit streams to legion-5pro" in capsys.readouterr().out


def test_a_stream_host_refuses_a_client_it_does_not_serve(repo):
    site = repo / "site.toml"
    site.write_text(site.read_text().replace('clients = ["legion-5pro"]', 'clients = ["y530"]'))
    site_config._read.cache_clear()
    with pytest.raises(stream.StreamNotSetUp, match=r"\[stream_host\] clients in site.toml: y530"):
        stream.require_set_up(specs.load(repo)["stream"][PROFILE].data)
