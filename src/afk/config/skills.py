"""A skill is a folder with a `SKILL.md`, whose front matter says its name and what it is for.

The project's own are committed in `skills/`, the owner's private ones are in `.afk/skills/`. A
private one wins over a committed one of the same name. Nothing is ever cut to fit.
"""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PAGE = "SKILL.md"
COMMITTED = "skills"  # in the repository
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
MOST_FILES = 50
MOST_CHARACTERS = 200_000  # of all files of one skill
LONGEST = 24_000  # characters of a skill that is given in full
LONGEST_ALL = 48_000  # of all that one role gets in full


class SkillError(ValueError):
    pass


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str  # of SKILL.md, without its front matter
    files: Mapping[str, str]  # all of them, by their paths in the folder
    private: bool = False

    @property
    def version(self) -> str:
        whole = "".join(f"{name}\0{text}\0" for name, text in sorted(self.files.items()))
        return hashlib.sha256(whole.encode()).hexdigest()[:10]


def skill(name: str, files: Mapping[str, str], *, private: bool = False) -> Skill:
    if len(files) > MOST_FILES or sum(map(len, files.values())) > MOST_CHARACTERS:
        raise SkillError(
            f"skill {name} is too big: at most {MOST_FILES} files and {MOST_CHARACTERS} characters"
        )
    if binary := [f for f, text in files.items() if "\0" in text or "�" in text]:
        raise SkillError(f"skill {name}: {binary[0]} is not a text file")
    if PAGE not in files:
        raise SkillError(f"skill {name} has no {PAGE}")
    head, body = _front_matter(name, files[PAGE])
    if not head.get("name") or not head.get("description"):
        raise SkillError(f"skill {name}: its front matter needs a name and a description")
    if not body:
        raise SkillError(f"skill {name}: {PAGE} says nothing after its front matter")
    return Skill(name, head["description"], body, dict(files), private)


def _front_matter(name: str, text: str) -> tuple[dict[str, str], str]:
    """Only what is needed of YAML: `key: value`, also when the value goes on in indented lines."""
    lines = text.lstrip("﻿").splitlines()
    ends = [i for i, line in enumerate(lines[1:], start=1) if line.rstrip() == "---"]
    if not lines or lines[0].rstrip() != "---" or not ends:
        raise SkillError(f"skill {name}: {PAGE} has no front matter between two lines of ---")
    found: dict[str, list[str]] = {}
    key = ""
    for line in lines[1 : ends[0]]:
        if line[:1] in {" ", "\t"} and key:
            found[key].append(line.strip())
        elif ":" in line:
            key, _, value = line.partition(":")
            found[key] = [value.strip()]
    head = {}
    for key, parts in found.items():
        said = parts[1:] if parts[0] in {">", ">-", "|", "|-"} else parts
        head[key] = " ".join(p for p in said if p).strip("\"'")
    return head, "\n".join(lines[ends[0] + 1 :]).strip()


def private_files(folder: Path) -> dict[str, str] | None:
    """The files of a private skill. None: there is no such folder. Links are not followed."""
    if not folder.exists() and not folder.is_symlink():
        return None
    name = folder.name
    files: dict[str, str] = {}
    if folder.is_symlink() or not folder.is_dir():
        raise SkillError(f"skill {name}: {folder} has to be a folder, not a link or a file")
    try:
        for path in sorted(folder.rglob("*")):
            inside = path.relative_to(folder)
            if any(part.startswith(".") for part in inside.parts):
                continue
            if path.is_symlink():
                raise SkillError(f"skill {name}: {inside} is a link; put the file there instead")
            if path.is_file():
                if len(files) >= MOST_FILES or path.stat().st_size > 4 * MOST_CHARACTERS:
                    raise SkillError(f"skill {name} is too big")
                files[inside.as_posix()] = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SkillError(f"skill {name} cannot be read: {error}") from None
    return files
