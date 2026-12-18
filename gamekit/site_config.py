"""The only reader of site.toml (this machine's values). Strict: a missing or misspelt key is an error, not a default."""
import tomllib
from functools import cache
from pathlib import Path

from . import paths


class SiteConfigError(Exception):
    pass


def load(root: Path | None = None) -> dict:
    """site.toml of the repo at root (default: paths.root())."""
    return _read((root or paths.root()) / "site.toml")


@cache
def _read(p: Path) -> dict:
    with open(p, "rb") as f:
        return tomllib.load(f)


def value(section: str, key: str, root: Path | None = None):
    try:
        return load(root)[section][key]
    except KeyError as e:
        raise SiteConfigError(f"site.toml has no [{section}] {key}") from e


def has(section: str, key: str, root: Path | None = None) -> bool:
    """Whether site.toml sets [section] key: for the few values that are optional (each says so where it is read)."""
    return key in load(root).get(section, {})


def path(section: str, key: str, root: Path | None = None) -> Path:
    return Path(value(section, key, root)).expanduser()


def clients(root: Path | None = None) -> list[str]:
    """The names of the clients in site.toml, [clients.<name>]."""
    return sorted(load(root).get("clients", {}))


def client(name: str, root: Path | None = None) -> dict:
    try:
        return load(root)["clients"][name]
    except KeyError as e:
        raise SiteConfigError(f"site.toml has no [clients.{name}]") from e
