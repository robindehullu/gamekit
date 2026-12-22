"""The private settings a stream's Moonlight gets: one host, one address, the user's own file untouched."""
import configparser

import pytest

from gamekit import moonlight_settings as ms

USER = r"""[General]
certificate="@ByteArray(cert\n)"
key="@ByteArray(key\n)"
vsync=false

[gcmapping]
size=0

[hosts]
1\hostname=desktop
1\ipv6address=2001:db8::1
1\localaddress=198.51.100.7
1\manualaddress=
1\manualport=0
1\remoteaddress=203.0.113.9
1\srvcert="@ByteArray(paired\n)"
1\uuid=AAAA
1\apps\1\name=Desktop
1\apps\size=1
2\hostname=desktop
2\localaddress=198.51.100.7
2\srvcert=@ByteArray()
2\uuid=STALE
size=2
"""


def read(text):
    c = configparser.RawConfigParser(delimiters="=")
    c.optionxform = str
    c.read_string(text)
    return c


def test_only_the_paired_desktop_at_only_the_address_asked_for():
    c = read(ms.pinned(USER, "AAAA", "192.0.2.10"))
    h = c["hosts"]
    assert h["size"] == "1" and h[r"1\uuid"] == "AAAA" and h[r"1\apps\1\name"] == "Desktop"
    assert h[r"1\srvcert"] == r'"@ByteArray(paired\n)"' and c["General"]["key"] == r'"@ByteArray(key\n)"'
    assert (h[r"1\localaddress"], h[r"1\manualaddress"]) == ("192.0.2.10", "192.0.2.10")
    assert h[r"1\remoteaddress"] == h[r"1\ipv6address"] == ""
    assert not any(k.startswith("2\\") for k in h) and "198.51.100.7" not in "".join(h.values())
    assert c["General"]["mdns"] == "false"              # or it finds the desktop's other address by itself


@pytest.mark.parametrize("uuid", ["STALE", "UNKNOWN"])
def test_a_desktop_the_client_is_not_paired_with_is_refused(uuid):
    with pytest.raises(ms.NotPaired, match="not paired with the desktop at 192.0.2.10"):
        ms.pinned(USER, uuid, "192.0.2.10")


def test_the_users_settings_are_only_read(tmp_path, monkeypatch):
    user = tmp_path / "Moonlight.conf"
    user.write_text(USER)
    monkeypatch.setattr(ms, "desktop_uuid", lambda address: "AAAA")
    folder = ms.prepare(user, "192.0.2.10")
    assert user.read_text() == USER
    assert folder.stat().st_mode & 0o777 == 0o700 and (folder / "portable.dat").exists()
    assert "192.0.2.10" in (folder / ms.FILE).read_text()
    ms.remove(folder)
    assert not folder.exists() and user.exists()
