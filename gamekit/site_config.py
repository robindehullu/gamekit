"""The only reader of site.toml: this machine's values (DESIGN.md, "Machine config, and why it is not in git").

site.toml is not in git: each machine keeps its own, made from site.example.toml. It is checked against
specs.SITE when it is read, so a missing or misspelt key is an error, not a default. Its sections are roles, and a
machine has only those it plays: every machine has [machine], [steam] and [dashboard]; [gaming_hold] exactly when
[machine] hold is "desk"; [stream_host] on a machine that streams to clients; [stream_client] on a client; [history]
where the results of the scripts before gamekit are.

A run records the values it used (`snapshot`, in its environment), since git no longer holds them.
"""
import tomllib
from functools import cache
from pathlib import Path

from . import paths

FILE = "site.toml"
EXAMPLE = "site.example.toml"
HOLDS = ("desk", "none")
SNAPSHOT_SECTIONS = ("machine", "steam", "launch_env_files", "gaming_hold", "stream_host")   # what a run depends on


class SiteConfigError(Exception):
    pass


def load(root: Path | None = None) -> dict:
    """site.toml of the repo at root (default: paths.root()), checked against specs.SITE."""
    return _read((root or paths.root()) / FILE)


@cache
def _read(p: Path) -> dict:
    from . import specs     # specs imports the drivers, which read this module: imported here, not on top
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise SiteConfigError(f"no {p}: copy {EXAMPLE} to {FILE} and fill in this machine's values") from None
    except tomllib.TOMLDecodeError as e:
        raise SiteConfigError(f"{p} is not TOML: {e}") from None
    errs = specs.run_schema(specs.SITE, data, FILE)
    if errs:
        raise SiteConfigError("\n".join(errs))
    return data


def value(section: str, key: str, root: Path | None = None):
    try:
        return load(root)[section][key]
    except KeyError as e:
        raise SiteConfigError(f"site.toml has no [{section}] {key}") from e


def has(section: str, key: str | None = None, root: Path | None = None) -> bool:
    """Whether site.toml has [section] (key None) or sets [section] key: for the sections and keys that are optional
    (each says so where it is read)."""
    sec = load(root).get(section)
    return sec is not None and (key is None or key in sec)


def path(section: str, key: str, root: Path | None = None) -> Path:
    return Path(value(section, key, root)).expanduser()


def machine(root: Path | None = None) -> str:
    """This machine's name ([machine] name): every run records it, and its database is this machine's."""
    return value("machine", "name", root)


def hold(root: Path | None = None) -> str:
    """How a run gets the GPU: "desk" (`desk on --gaming` must hold evalkit's queue) or "none" (nothing shares it)."""
    return value("machine", "hold", root)


def stream_clients(root: Path | None = None) -> list[str]:
    """The clients this machine streams to ([stream_host] clients); [] when it hosts no streams."""
    return sorted(load(root).get("stream_host", {}).get("clients", []))


def stream_client(root: Path | None = None) -> dict:
    """This machine as a stream client ([stream_client])."""
    if not has("stream_client", root=root):
        raise SiteConfigError("site.toml has no [stream_client]: this machine is not set up as a stream client")
    return load(root)["stream_client"]


def snapshot(root: Path | None = None) -> dict:
    """The values a run depends on (SNAPSHOT_SECTIONS), paths as written: stored with the run's environment."""
    data = load(root)
    return {s: data[s] for s in SNAPSHOT_SECTIONS if s in data}
