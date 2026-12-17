"""The only reader of site.toml (this machine's values). Strict: a missing or misspelt key is an error, not a default."""
import tomllib
from functools import cache
from pathlib import Path

from . import paths


class SiteConfigError(Exception):
    pass


@cache
def load() -> dict:
    p = paths.root() / "site.toml"
    with open(p, "rb") as f:
        return tomllib.load(f)


def value(section: str, key: str):
    try:
        return load()[section][key]
    except KeyError as e:
        raise SiteConfigError(f"site.toml has no [{section}] {key}") from e


def path(section: str, key: str) -> Path:
    return Path(value(section, key)).expanduser()


def client(name: str) -> dict:
    try:
        return load()["clients"][name]
    except KeyError as e:
        raise SiteConfigError(f"site.toml has no [clients.{name}]") from e
