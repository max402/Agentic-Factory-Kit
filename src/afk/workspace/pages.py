"""Plans and decisions that the owner keeps in git, perhaps in another repository.

Only what is committed counts, so a page that somebody is still writing is left alone.
"""

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

NOT_PLANS = {"index.md", "log.md", "readme.md", "agents.md"}
AROUND = "-U10"  # lines around a change


def versions(places: Sequence[Path]) -> dict[str, str]:
    """Each page and its version. A folder stands for all pages in it."""
    found: dict[str, str] = {}
    for place in places:
        folder = place if place.is_dir() else place.parent
        what = "." if place.is_dir() else place.name
        for entry in _git(folder, "ls-tree", "-r", "-z", "HEAD", "--", what).split("\0"):
            about, _, name = entry.partition("\t")
            path = folder / name
            plan = not place.is_dir() or path.name.lower() not in NOT_PLANS
            link = about.startswith("120000")
            if name.endswith(".md") and plan and not link and " blob " in about:
                found[str(path)] = about.split()[2]
    return found


def what_is_new(page: str, old: str, new: str) -> str:
    """The whole page, or what has changed in it since the version `old`."""
    folder = Path(page).parent
    if old:
        try:
            return _git(folder, "diff", "--no-ext-diff", AROUND, old, new)
        except OSError:
            pass  # the old version is gone, so it is read whole
    return _git(folder, "cat-file", "blob", new)


def _git(folder: Path, *command: str) -> str:
    env: Mapping[str, str] = {"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}
    done = subprocess.run(
        ["git", "-C", str(folder), *command],  # noqa: S607
        check=False, capture_output=True, text=True, errors="replace",
        stdin=subprocess.DEVNULL, env=dict(env),
    )  # fmt: skip
    if done.returncode:
        raise OSError(f"{folder}: git {command[0]}: {done.stderr.strip()[:300]}")
    return done.stdout
