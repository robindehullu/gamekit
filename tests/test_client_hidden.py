"""The client's hidden stream: how it starts its X server and in which order it stops what it started. conftest makes
the real start and stop refuse; these tests take the real methods and give them harmless processes."""
import subprocess

import pytest

from gamekit import client

START, STOP = client.HiddenStream.start, client.HiddenStream.stop      # before conftest's fixture replaces them


def hidden(tmp_path):
    h = client.HiddenStream.__new__(client.HiddenStream)
    h.display, h.moonlight, h.moonlight_pids = ":9", ["moonlight"], []
    h.xwayland = h.viewer = h.ping = None
    h.log_path = tmp_path / "moonlight.log"
    return h


def test_the_hidden_display_does_not_reset_when_its_last_client_leaves(tmp_path, monkeypatch):
    """Moonlight opens and closes a connection before Qt opens its own; an X server that resets then refuses Qt."""
    class Started(Exception):
        pass
    calls = []

    def popen(cmd, **kwargs):
        calls.append(cmd)
        raise Started
    h = hidden(tmp_path)
    monkeypatch.setattr(client, "LOG_DIR", tmp_path)
    monkeypatch.setattr(client, "_pids", lambda name: [])
    monkeypatch.setattr(h, "_socket", lambda: tmp_path / "X9", raising=False)
    monkeypatch.setattr(client.subprocess, "Popen", popen)
    with pytest.raises(Started):
        START(h, [], "2560x1600", "192.0.2.10", "t")
    assert calls[0][0] == "Xwayland" and "-noreset" in calls[0]


def test_stop_lets_moonlight_print_its_statistics_before_it_closes_the_display(tmp_path):
    """The viewer (`flatpak run`) ends once the Moonlight inside it has; until then its display has to stay."""
    h = hidden(tmp_path)
    h.xwayland = subprocess.Popen(["sleep", "30"])
    inner = (f"trap 'sleep 0.5; kill -0 {h.xwayland.pid} && echo statistics; exit 0' TERM; echo ready; "
             "while :; do sleep 0.05; done")
    with open(h.log_path, "w") as log:
        h.viewer = subprocess.Popen(["sh", "-c", 'sh -c "$1" & echo $! > "$2"; wait $!', "viewer", inner,
                                     str(tmp_path / "pid")], stdout=log)
    while "ready" not in h.log_path.read_text():
        pass
    h.moonlight_pids = [int((tmp_path / "pid").read_text())]
    viewer, xwayland = h.viewer, h.xwayland
    text, ping = STOP(h)
    assert "statistics" in text and ping is None
    assert viewer.poll() is not None and xwayland.poll() is not None
