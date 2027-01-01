"""Runs the project's checks."""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from afk.config.machine import Machine, state_folder
from afk.domain.history import Ci
from afk.machine.processes import run_logged
from afk.machine.slots import INSIDE, slot
from afk.providers.tool import KEEP, NO_GIT_LOGIN, own_folder

TAIL = 6000  # characters of the output that agents get to read


@dataclass(frozen=True)
class Checked:
    ci: Ci
    output: str = ""
    between: bool = False  # only the own checks ran, because more tasks follow


def run_checks(
    machine: Machine,
    env: Mapping[str, str],
    commands: Sequence[str],
    minutes: float,
    folder: Path,
    logs: Path,
) -> Checked:
    """One after the other until one fails. Takes a place among the heavy jobs."""
    logs.mkdir(parents=True, exist_ok=True)
    child = {k: env[k] for k in (*KEEP, "PATH") if env.get(k)} | NO_GIT_LOGIN
    child |= {INSIDE: "1", "CI": "1", "GH_CONFIG_DIR": str(own_folder(logs) / "no-login")}
    with slot(state_folder(env) / "slots", "heavy", machine.heavy_jobs, wait=1.0):
        for command in commands:
            with (logs / "output.log").open("a", encoding="utf-8") as out:
                out.write(f"$ {command}\n")
            code = run_logged(["/bin/sh", "-c", command], folder, child, logs, minutes * 60)
            if code != 0:
                why = f"ended with {code}" if code is not None else "took too long"
                return Checked(Ci.FAILED, f"{_tail(logs)}\n[{command}: {why}]")
    return Checked(Ci.GREEN, _tail(logs))


def _tail(logs: Path) -> str:
    text = (logs / "output.log").read_text(encoding="utf-8", errors="replace")
    return text[-TAIL:]


def has_room(path: Path, least: int) -> bool:
    path.mkdir(parents=True, exist_ok=True)
    space = os.statvfs(path)
    return space.f_bavail * space.f_frsize >= least
