"""Where the repo root and the data are. GAMEKIT_ROOT replaces the root (the tests point it at a temporary copy)."""
import os
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent


def root() -> Path:
    return Path(os.environ.get("GAMEKIT_ROOT", CHECKOUT))


def db_path() -> Path:
    return root() / "data" / "gamekit.sqlite"


def backup_dir() -> Path:
    return root() / "data" / "backups"
