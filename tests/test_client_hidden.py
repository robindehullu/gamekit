"""The client's hidden stream: how it starts its X server and in which order it stops what it started. conftest makes
the real start and stop refuse; these tests take the real methods and give them harmless processes."""
import subprocess

import pytest

from gamekit import client, moonlight_settings

START, STOP = client.HiddenStream.start, client.HiddenStream.stop      # before conftest's fixture replaces them


def hidden(tmp_path):
    h = client.HiddenStream.__new__(client.HiddenStream)
    h.display, h.moonlight, h.moonlight_pids = ":9", ["moonlight"], []
    h.weston = h.xwayland = h.viewer = h.ping = None
    h.moonlight_settings, h.settings_folder = tmp_path / "Moonlight.conf", None
    h.log_path = tmp_path / "moonlight.log"
    return h


def test_the_display_is_on_an_invisible_screen_and_does_not_reset(tmp_path, monkeypatch):
    """No window in the user's session. Moonlight opens and closes a connection before Qt opens its own; an X server
    that resets then refuses Qt."""
    class Started(Exception):
        pass
    calls = []

    class Running:
        def poll(self):
            return None

    def popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[0] != "weston":
            raise Started
        (tmp_path / client.WESTON_SOCKET).touch()
        return Running()
    h = hidden(tmp_path)
    monkeypatch.setattr(client, "LOG_DIR", tmp_path)
    monkeypatch.setattr(moonlight_settings, "prepare", lambda settings, address: tmp_path)
    monkeypatch.setattr(client, "_pids", lambda name: [])
    monkeypatch.setattr(h, "_socket", lambda: tmp_path / "X9", raising=False)
    monkeypatch.setattr(client.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setattr(client.subprocess, "Popen", popen)
    with pytest.raises(Started):
        START(h, [], "2560x1600", "192.0.2.10", "t")
    (weston, _), (xwayland, xwayland_kwargs) = calls
    assert weston[0] == "weston" and "--backend=headless" in weston
    assert {"--width=2560", "--height=1600"} <= set(weston)
    assert xwayland[0] == "Xwayland" and "-noreset" in xwayland
    assert xwayland_kwargs["env"]["WAYLAND_DISPLAY"] == client.WESTON_SOCKET      # never the user's own session


def test_a_client_without_weston_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(client.shutil, "which", lambda name: None)
    with pytest.raises(client.NoWeston, match="apt install weston"):
        hidden(tmp_path).require_weston()


def test_stop_lets_moonlight_print_its_statistics_before_it_closes_the_display(tmp_path):
    """The viewer (`flatpak run`) ends once the Moonlight inside it has; until then its display has to stay."""
    h = hidden(tmp_path)
    h.weston, h.xwayland = subprocess.Popen(["sleep", "30"]), subprocess.Popen(["sleep", "30"])
    inner = (f"trap 'sleep 0.5; kill -0 {h.xwayland.pid} && echo statistics; exit 0' TERM; echo ready; "
             "while :; do sleep 0.05; done")
    with open(h.log_path, "w") as log:
        h.viewer = subprocess.Popen(["sh", "-c", 'sh -c "$1" & echo $! > "$2"; wait $!', "viewer", inner,
                                     str(tmp_path / "pid")], stdout=log)
    while "ready" not in h.log_path.read_text():
        pass
    h.moonlight_pids = [int((tmp_path / "pid").read_text())]
    started = h.viewer, h.xwayland, h.weston
    h.settings_folder = tmp_path / "settings"
    h.settings_folder.mkdir()
    text, ping = STOP(h)
    assert not (tmp_path / "settings").exists()               # it holds Moonlight's private key
    assert "statistics" in text and ping is None
    assert all(p.poll() is not None for p in started)
