"""The Sunshine log reader (gamekit/collectors/sunshine.py): which session was open over a pass's seconds."""
from datetime import datetime
from pathlib import Path

import pytest

from gamekit.collectors import sunshine

FIX = Path(__file__).parent / "fixtures"
TEXT = (FIX / "sunshine.log").read_text()


def t(hms: str) -> float:
    return datetime.strptime(f"2026-12-17 {hms}", "%Y-%m-%d %H:%M:%S").timestamp()


def test_sessions_are_read_with_their_encoder_bitrate_and_end():
    first, second = sunshine.sessions(TEXT)
    assert first.started == pytest.approx(t("19:20:21") + 0.329)
    assert first.ended == pytest.approx(t("19:25:20") + 0.623)
    assert (first.encoder, first.bitrate_kbps) == ("hevc_nvenc", 26988)
    assert second.ended is None and second.encoder == "h264_nvenc" and second.bitrate_kbps == 14000


def test_the_encoder_test_at_startup_is_not_a_session():
    assert len(sunshine.sessions(TEXT)) == 2


def test_during_gives_the_session_open_over_the_whole_window_and_its_send_failures():
    s = sunshine.during(TEXT, t("19:21:00"), t("19:25:00"))
    assert s["encoder"] == "hevc_nvenc" and s["bitrate_kbps"] == 26988
    assert s["send_failures"] == 3
    assert s["seconds_open_before"] == pytest.approx(t("19:21:00") - t("19:20:21") - 0.329, abs=0.05)


def test_during_refuses_a_window_the_stream_did_not_cover():
    with pytest.raises(sunshine.NoSession, match="ended"):
        sunshine.during(TEXT, t("19:24:00"), t("19:26:00"))        # disconnected inside the window
    with pytest.raises(sunshine.NoSession, match="no Sunshine session"):
        sunshine.during(TEXT, t("19:27:00"), t("19:28:00"))        # between sessions
    with pytest.raises(sunshine.NoSession, match="no Sunshine session"):
        sunshine.during(TEXT, t("19:29:00"), t("19:31:00"))        # the session started inside the window


def test_an_open_session_covers_any_window_after_its_start():
    assert sunshine.during(TEXT, t("19:30:00"), t("21:00:00"))["encoder"] == "h264_nvenc"


def test_span_is_the_first_and_last_time_of_a_file():
    assert sunshine.span(TEXT) == (pytest.approx(t("19:20:01")), pytest.approx(t("19:29:45") + 0.914))
    assert sunshine.span("no timed line\n") is None


def test_open_during_finds_any_session_open_at_some_moment_of_the_window():
    assert [s.encoder for s in sunshine.open_during(TEXT, t("19:25:00"), t("19:26:00"))] == ["hevc_nvenc"]
    assert sunshine.open_during(TEXT, t("19:26:00"), t("19:29:00")) == []           # between sessions
    assert [s.encoder for s in sunshine.open_during(TEXT, t("19:29:00"), t("19:29:50"))] == ["h264_nvenc"]
    assert sunshine.open_during(TEXT, t("19:30:00"), t("19:31:00")) == []           # after the file ends


def test_during_gives_the_latest_session_when_an_earlier_one_never_logged_its_end():
    lines = []
    for start, rate in (("19:00:00", 26988000), ("19:10:00", 10988000)):     # the first client vanished unannounced
        lines += [f"[2026-12-17 {start}.000]: Info: New streaming session started [active sessions: 1]",
                  f"[2026-12-17 {start}.050]: Info: Streaming bitrate is {rate}"]
    lines.append("[2026-12-17 19:20:00.000]: Info: CLIENT DISCONNECTED")
    text = "\n".join(lines) + "\n"
    assert sunshine.during(text, t("19:11:00"), t("19:12:00"))["bitrate_kbps"] == 10988
    assert sunshine.during(text, t("19:01:00"), t("19:02:00"))["bitrate_kbps"] == 26988
    with pytest.raises(sunshine.NoSession):
        sunshine.during(text, t("19:09:00"), t("19:11:00"))      # the first one ended when the next one started
