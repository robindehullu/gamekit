"""Drivers play one pass of a scenario: `cli` (drivers/cli.py) and `menu` (drivers/menu.py).

A driver is given the scenario, the game, the config and a run folder, and returns a Pass: the frame times of the
measured window, the proof that the benchmark ran (results screenshot or the game's own result file), and the
wall-clock window, so the hardware sampler and the stream stats can be cut to the same seconds.
"""
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("cli", "menu")


@dataclass
class Pass:
    frames_ms: list[float]
    proof: Path
    wall_start: float
    wall_end: float
    notes: dict = field(default_factory=dict)


class PassFailed(RuntimeError):
    """The pass gave no measurement, for a reason the driver names (a screen not seen, no results, no proof). `run`
    stores the pass as an error with this message and stops: anything else a driver raises is a bug."""


class DriverNotPorted(NotImplementedError):
    pass


def play(scenario: dict, game: dict, config: dict, run_dir: Path, rep: int) -> Pass:
    if scenario["driver"] == "cli":
        from . import cli
        return cli.play(scenario, game, config, run_dir, rep)
    if scenario["driver"] == "menu":
        from . import menu
        return menu.play(scenario, game, config, run_dir, rep)
    raise DriverNotPorted(f"driver '{scenario['driver']}' is not ported yet; use the scripts in ~/bench/bin")
