"""site.toml (gamekit/site_config.py): checked against specs.SITE when read, sections by role, never the real file."""
import shutil

import pytest

from gamekit import paths, site_config

from conftest import write_site


def test_a_laptop_needs_no_hold_streams_or_history(laptop):
    assert site_config.machine() == "laptop" and site_config.hold() == "none"
    assert site_config.stream_clients() == []
    assert not site_config.has("gaming_hold") and not site_config.has("machine", "wifi_interface")
    with pytest.raises(site_config.SiteConfigError, match="not set up as a stream client"):
        site_config.stream_client()


def test_a_misspelt_key_is_an_error_with_a_guess(repo):
    site = repo / "site.toml"
    site.write_text(site.read_text().replace("cool_to_c =", "cool_to =", 1))
    site_config._read.cache_clear()
    with pytest.raises(site_config.SiteConfigError) as e:
        site_config.machine()
    assert "site.toml.machine: missing `cool_to_c`" in str(e.value)
    assert "unknown key `cool_to` (did you mean `cool_to_c`?)" in str(e.value)


def test_a_laptop_with_a_gaming_hold_section_is_an_error(repo):
    site = repo / "site.toml"
    site.write_text(site.read_text().replace('hold = "desk"', 'hold = "none"', 1))
    site_config._read.cache_clear()
    with pytest.raises(site_config.SiteConfigError, match=r'\[gaming_hold\] is set but \[machine\] hold is "none"'):
        site_config.load()


def test_without_site_toml_it_says_to_copy_the_example(repo):
    (repo / "site.toml").unlink()
    site_config._read.cache_clear()
    with pytest.raises(site_config.SiteConfigError, match="copy site.example.toml to site.toml"):
        site_config.load()


def test_the_example_is_a_valid_site_toml(repo):
    shutil.copy(paths.CHECKOUT / site_config.EXAMPLE, repo / "site.toml")
    site_config._read.cache_clear()
    assert site_config.hold() == "none" and site_config.machine() == "my-laptop"


def test_the_snapshot_holds_what_a_run_depends_on(repo):
    snap = site_config.snapshot()
    assert set(snap) == {"machine", "steam", "launch_env_files", "gaming_hold", "stream_host"}
    write_site(repo, "laptop")
    assert set(site_config.snapshot()) == {"machine", "steam", "launch_env_files"}
