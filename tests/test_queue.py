"""gamekit's queue (gamekit/runqueue.py) and the hold it takes through desk (gamekit/desk.py), against a fake desk, a
fake Steam log and fake runs: no `desk`, no game, no `gamekit run` process."""
import fcntl
import json

import pytest

from gamekit import cli, dashboard, desk, gaming_hold, paths, runner, runqueue, specs, views

from conftest import migrated
from test_dashboard import get
from test_gaming_hold import desk as desk_state  # noqa: F401  (a fixture)
from test_runner import CONFIGS, SUITE
from test_sync import RUN


class FakeDesk:
    """`desk on --gaming` holds evalkit's queue in the test's state files; `desk off --gaming` releases it."""

    def __init__(self, set_state, on_code=0, off_code=0, holds=True):
        self.set_state, self.on_code, self.off_code, self.holds = set_state, on_code, off_code, holds
        self.calls = []

    def call(self, args, out):
        self.calls.append(args)
        if args == ["on", "--gaming"]:
            if self.on_code == 0 and self.holds:
                self.set_state(True, True)
            elif self.on_code != 0:
                self.set_state(False, True)       # failed half way: the queue held, the desk not on
            return self.on_code
        self.set_state(False, False)
        return self.off_code


class FakeRuns:
    """Plays an item: records its run like `gamekit run --queue-item` does, and exits with the next code."""

    def __init__(self, codes=(), interrupt_at=None, during=None):
        self.codes, self.interrupt_at, self.during = list(codes), interrupt_at, during
        self.played = []

    def play(self, root, item, out):
        self.played.append(item["id"])
        if self.during:
            self.during(root, item)
        assert runqueue.read(root)["worker"] is not None and runqueue.working(root)
        if item["id"] == self.interrupt_at:
            raise KeyboardInterrupt
        runqueue.set_run_id(root, item["id"], 100 + item["id"])
        return self.codes.pop(0) if self.codes else 0


@pytest.fixture
def steam_log(repo):
    """Steam's console log in the test's machine folder: no game running unless a test says so."""
    f = repo / "machine" / "steam_console_log"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("Game process removed : AppID 1151640\n")
    return f


@pytest.fixture
def queued(repo, steam_log, desk_state):
    sp = specs.load(repo)
    for i in range(3):
        runqueue.add(repo, sp, SUITE, CONFIGS, "no-stream", notes=f"n{i}")
    return sp


def states(repo):
    return [(x["id"], x["state"]) for x in runqueue.read(repo)["items"]]


def quiet(*a):
    pass


def test_add_checks_the_plan_and_refuses_a_stream_with_a_client(repo):
    sp = specs.load(repo)
    item = runqueue.add(repo, sp, SUITE, CONFIGS, "no-stream")
    assert item["id"] == 1 and item["state"] == "waiting" and item["configs"] == CONFIGS
    with pytest.raises(runqueue.QueueError, match="gamekit client run"):
        runqueue.add(repo, sp, SUITE, CONFIGS, "moonlight-5pro-1600p-35mbit")
    with pytest.raises(specs.SpecError, match="unknown name"):
        runqueue.add(repo, sp, SUITE, ["no-such-config"], "no-stream")
    assert [x["id"] for x in runqueue.read(repo)["items"]] == [1]


def test_only_a_waiting_item_can_be_removed(queued, repo):
    runqueue.remove(repo, 2)
    assert states(repo) == [(1, "waiting"), (3, "waiting")]
    with runqueue.edit(repo) as q:
        q["items"][0]["state"] = "done"
    with pytest.raises(runqueue.QueueError, match="is done"):
        runqueue.remove(repo, 1)
    with pytest.raises(runqueue.QueueError, match="no queue item 9"):
        runqueue.remove(repo, 9)


def test_work_takes_the_hold_plays_every_item_and_releases_it(queued, repo, desk_state):
    desk_state(False, False)
    d, runs = FakeDesk(desk_state), FakeRuns()
    assert runqueue.work(repo, d, runs, log=quiet) == 0
    assert d.calls == [["on", "--gaming"], ["off", "--gaming"]]
    assert runs.played == [1, 2, 3]
    q = runqueue.read(repo)
    assert [(x["state"], x["run_id"], x["exit_code"]) for x in q["items"]] == [("done", 101, 0), ("done", 102, 0),
                                                                                 ("done", 103, 0)]
    assert q["items"][0]["log"] == "data/logs/queue-item-1.log"
    assert q["worker"] is None and not runqueue.working(repo)
    assert gaming_hold.why_not_held() is not None             # released


def test_a_hold_taken_by_hand_is_left_held(queued, repo, desk_state):
    desk_state(True, True)
    d = FakeDesk(desk_state)
    assert runqueue.work(repo, d, FakeRuns(), log=quiet) == 0
    assert d.calls == []
    assert gaming_hold.why_not_held() is None


def test_nothing_waiting_calls_no_desk(repo, steam_log, desk_state):
    desk_state(False, False)
    d = FakeDesk(desk_state)
    assert runqueue.work(repo, d, FakeRuns(), log=quiet) == 0
    assert d.calls == []


def test_a_failed_item_ends_the_work_and_the_rest_wait(queued, repo, desk_state):
    desk_state(False, False)
    d, runs = FakeDesk(desk_state), FakeRuns(codes=[0, 1])
    assert runqueue.work(repo, d, runs, log=quiet) == 1
    assert states(repo) == [(1, "done"), (2, "failed"), (3, "waiting")]
    assert runqueue.read(repo)["items"][1]["exit_code"] == 1
    assert d.calls[-1] == ["off", "--gaming"]


def test_desk_failing_is_refused_and_what_it_held_is_released(queued, repo, desk_state):
    desk_state(False, False)
    d = FakeDesk(desk_state, on_code=1)
    with pytest.raises(desk.HoldNotTaken, match="sudo"):
        runqueue.work(repo, d, FakeRuns(), log=quiet)
    assert d.calls == [["on", "--gaming"], ["off", "--gaming"]]
    assert states(repo) == [(1, "waiting"), (2, "waiting"), (3, "waiting")]
    assert runqueue.read(repo)["worker"] is None


def test_desk_that_ran_but_left_no_hold_is_refused(queued, repo, desk_state):
    desk_state(False, False)
    d = FakeDesk(desk_state, holds=False)
    with pytest.raises(desk.HoldNotTaken, match="gaming mode is off"):
        runqueue.work(repo, d, FakeRuns(), log=quiet)


def test_the_hold_stays_while_steam_lists_a_game(queued, repo, desk_state, steam_log):
    desk_state(False, False)
    lines = []

    def game_left_running(root, item):
        steam_log.write_text("Game process added : AppID 1151640\n")
    d = FakeDesk(desk_state)
    assert runqueue.work(repo, d, FakeRuns(during=game_left_running), log=lines.append) == 1
    assert d.calls == [["on", "--gaming"]]                     # no `desk off --gaming`: it would close Steam
    assert any("1151640" in x and "hold stays" in x for x in lines)
    assert gaming_hold.why_not_held() is None


def test_ctrl_c_stops_the_item_and_releases_the_hold(queued, repo, desk_state):
    desk_state(False, False)
    d = FakeDesk(desk_state)
    with pytest.raises(KeyboardInterrupt):
        runqueue.work(repo, d, FakeRuns(interrupt_at=2), log=quiet)
    assert states(repo) == [(1, "done"), (2, "stopped"), (3, "waiting")]
    assert d.calls[-1] == ["off", "--gaming"]
    assert runqueue.read(repo)["worker"] is None


def test_a_run_started_by_hand_is_waited_for(queued, repo, desk_state):
    desk_state(True, True)
    slept = []
    with runner.one_run(repo):
        def sleep(s):
            slept.append(s)
            if len(slept) == 2:
                raise KeyboardInterrupt          # a run is still playing: stop waiting
        with pytest.raises(KeyboardInterrupt):
            runqueue.work(repo, FakeDesk(desk_state), FakeRuns(), log=quiet, sleep=sleep)
    assert slept == [runqueue.OUTSIDE_RUN_POLL_SECONDS] * 2
    assert states(repo)[0] == (1, "waiting")


def test_one_worker_at_a_time(queued, repo, desk_state):
    desk_state(True, True)
    with open(repo / runqueue.WORKER_LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        assert runqueue.working(repo)
        with pytest.raises(runqueue.QueueWorking):
            runqueue.work(repo, FakeDesk(desk_state), FakeRuns(), log=quiet)
    assert not runqueue.working(repo)


def test_working_reads_only(repo):
    assert not runqueue.working(repo) and not runner.run_busy(repo)
    assert not (repo / runqueue.WORKER_LOCK).exists() and not (repo / runner.RUN_LOCK).exists()


def test_run_refuses_while_the_queue_works_or_another_run_plays(queued, repo, desk_state, capsys):
    desk_state(True, True)
    with open(repo / runqueue.WORKER_LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        assert cli.main(RUN) == 1
        assert "gamekit queue add" in capsys.readouterr().err
        assert cli.main(RUN + ["--dry-run"]) == 0
        assert "queue: refuses" in capsys.readouterr().out
    with runner.one_run(repo):
        assert cli.main(RUN) == 1
        assert "another `gamekit run` is playing" in capsys.readouterr().err
        with pytest.raises(runner.RunBusy):
            with runner.one_run(repo):
                pass


def test_a_queued_run_records_its_run_id_in_the_item(queued, repo, desk_state, monkeypatch):
    desk_state(True, True)
    con = migrated(paths.db_path())
    from gamekit import sync
    sync.run(con, repo, log=quiet)

    def fake_run(con, root, sp, suite, stream, passes, on_start=None):
        on_start(42)
        return 42
    monkeypatch.setattr(runner, "run", fake_run)
    with open(repo / runqueue.WORKER_LOCK, "w") as lk:        # the worker that started this run holds its lock
        fcntl.flock(lk, fcntl.LOCK_EX)
        assert cli.main(RUN + ["--queue-item", "2"]) == 0
    assert runqueue.read(repo)["items"][1]["run_id"] == 42


def test_cli_add_list_remove(repo, capsys):
    assert cli.main(["queue", "add", "-s", SUITE, *sum((["-c", c] for c in CONFIGS), []), "--notes", "first"]) == 0
    assert "queue item 1" in capsys.readouterr().out
    assert cli.main(["queue", "add", "-s", SUITE, *sum((["-c", c] for c in CONFIGS), []),
                     "-t", "moonlight-5pro-1600p-35mbit"]) == 1
    assert "gamekit client run" in capsys.readouterr().err
    assert cli.main(["queue", "list"]) == 0
    out = capsys.readouterr().out
    assert "not working" in out and "waiting" in out and "(first)" in out
    assert cli.main(["queue", "remove", "1"]) == 0
    assert runqueue.read(repo)["items"] == []


def test_the_page_says_when_a_worker_died_without_cleaning_up(queued, repo):
    assert views.queue(repo)["stale"] is None and not views.queue(repo)["working"]
    with runqueue.edit(repo) as q:
        q["worker"] = {"pid": 1, "started": "x", "hold": "took"}
        q["items"][0]["state"] = "running"
    stale = views.queue(repo)["stale"]
    assert "ended without cleaning up" in stale and "item(s) 1" in stale


def test_the_queue_is_served_read_only(queued, repo):
    before = (repo / runqueue.QUEUE_FILE).read_bytes()
    srv = dashboard.make_server(0)
    import threading
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        status, _, body = get(srv, "/api/queue")
        assert status == 200
        n = json.loads(body)
        assert [x["id"] for x in n["items"]] == [1, 2, 3] and n["working"] is False
        status, _, _ = get(srv, "/static/queue.js")
        assert status == 200
        status, _, _ = get(srv, "/api/queue", method="POST")
        assert status == 501
    finally:
        srv.shutdown()
        srv.server_close()
    assert (repo / runqueue.QUEUE_FILE).read_bytes() == before
    assert not (repo / runqueue.WORKER_LOCK).exists()


def test_on_a_machine_without_a_hold_work_never_calls_desk(laptop, steam_log):
    sp = specs.load(laptop)
    for _ in range(2):
        runqueue.add(laptop, sp, SUITE, CONFIGS, "no-stream")
    holds = []
    d = FakeDesk(lambda *a: None)
    runs = FakeRuns(during=lambda root, item: holds.append(runqueue.read(root)["worker"]["hold"]))
    assert runqueue.work(laptop, d, runs, log=quiet) == 0
    assert d.calls == [] and runs.played == [1, 2] and holds == [desk.NOT_NEEDED] * 2
