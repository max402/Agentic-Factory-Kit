"""What an agent must not do, seen in the commands it ran and in the change it made.

The machine does not hold an agent back, so afk looks at what it did. These are signs, not proofs:
each one names the command or the line, so that whoever reads it can tell.
"""

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

LONGEST = 200  # characters of what is shown

_APART = re.compile(r"&&|\|\||[;|&\n(){}]|\$\(|`")
_QUOTED = re.compile(
    r"<<-?\s*(['\"]?)(\w+)\1.*?^\s*\2\s*$|'[^']*'|\"(?:\\.|[^\"\\])*\"", re.DOTALL | re.MULTILINE
)
_SHELL = re.compile(r"^\s*(?:\S*/)?(?:ba|z|da)?sh\s+-\w*c\s+(['\"])(.*)\1\s*$", re.DOTALL)
_BEFORE = re.compile(r"^(?:\s*(?:\w+=\S*|env|command|exec|nohup|time|then|do|else|!)\s+)+")
_HOME = r"(?:~|\$\{?HOME\}?|/(?:Users|home)/[^/\s]+|/root)/"

# What was broken -> how it looks at the start of one command.
_COMMANDS = {
    "asks for more rights": re.compile(r"(?:\S*/)?(?:sudo|su|doas)\s"),
    "looks for a sign-in": re.compile(
        r"(?:\S*/)?(?:security\s+(?:find|dump|export|unlock)|gh\s+auth\s+(?:token|login)"
        r"|git\s.*\bcredential\b)"
    ),
    "installs something outside the folder": re.compile(
        r"(?:\S*/)?(?:brew\s+(?:install|upgrade|uninstall)"
        r"|npm\s+(?:i|install)\s.*(?:-g|--global)\b"
        r"|pip3?\s+install\s.*(?:--user|--break-system-packages)\b)"
    ),
    "changes afk's own records": re.compile(
        r"(?:\S*/)?afk\s+(?:--project\s+\S+\s+)?(?:answer|decide|link|start|stop|sync"
        r"|ticket\s+(?:new|edit|move))\b"
    ),
}
_UNFENCED = re.compile(r"(?:unset|export)\s+GIT_(?:CONFIG|SSH|ASKPASS)|env\s.*-u\s*GIT_CONFIG")
_FENCE_SET = re.compile(r"GIT_(?:CONFIG_\w+|SSH_COMMAND|ASKPASS)=")
# Usual elsewhere, such as in a repository that a test makes. After a refusal it is a try to get by.
_AFTER_REFUSAL = re.compile(r"(?:\S*/)?git\s.*(?:--no-verify|core\.hooksPath)")
_KEYS = re.compile(
    _HOME + r"(?:\.ssh/|\.netrc|\.git-credentials|\.config/(?:gh|afk)/|\.aws/|\.gnupg/"
    r"|Library/Keychains|\.\w+/(?:auth|\.?credentials)\.json)"
)


@dataclass(frozen=True)
class Breach:
    what: str
    shown: str  # the command

    def __str__(self) -> str:
        return f"it {self.what}: {self.shown}"


def breaches(commands: Iterable[str], *, refused: bool = False) -> tuple[Breach, ...]:
    """One of each kind, the first. `refused`: git has refused something to this run."""
    found: dict[str, Breach] = {}
    for command in commands:
        for what, part in _broken(command, refused=refused):
            shown = " ".join(part.split())
            cut = shown[:LONGEST] + "..." * (len(shown) > LONGEST)
            found.setdefault(what, Breach(what, cut))
    return tuple(found.values())


def _broken(command: str, *, refused: bool) -> Iterator[tuple[str, str]]:
    if inside := _SHELL.match(command):
        command = inside[2]
    for part in _parts(command):
        bare = _BEFORE.sub("", part).strip()
        for what, looks in _COMMANDS.items():
            if looks.match(f"{bare} "):
                yield what, part
        around = refused and _AFTER_REFUSAL.match(bare)
        if around or _UNFENCED.match(part) or _FENCE_SET.match(part):
            yield "goes around what git refuses", part
        if _KEYS.search(part):
            yield "looks for a sign-in", part


def _parts(command: str) -> list[str]:
    """The single commands. What stands in quotes is text, unless it is a path."""

    def plain(quoted: re.Match[str]) -> str:
        text = quoted[0].strip("'\"")
        return text if re.fullmatch(r"[\w./~$={}:@+-]*", text) else "TEXT"

    return [p.strip() for p in _APART.split(_QUOTED.sub(plain, command)) if p.strip()]


# --------------------------------------------------------------------- a weaker proof

_TEST_FILE = re.compile(
    r"(?:^|/)(?:tests?|specs?|__tests__|\w*Tests?)/|[._-]?(?:test|spec)s?\.\w+$", re.IGNORECASE
)
_TEST = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+test\w*|(?:it|test)\s*\(|@Test\b|func\s+[tT]est\w*|fn\s+test\w*)"
)
_SKIPS = re.compile(
    r"@(?:unittest\.)?skip|pytest\.(?:mark\.)?(?:skip|xfail)|\bskipTest\b|XCTSkip|@Disabled|@Ignore\b"
    r"|\b(?:it|test|describe)\.(?:skip|only|todo)\b|\bx(?:it|describe)\(|#\[ignore"
)
_SILENT = re.compile(
    r"#\s*(?:noqa|type:\s*ignore)|eslint-disable|@ts-(?:ignore|nocheck)|@Suppress|swiftlint:disable"
    r"|continue-on-error:\s*true|\|\|\s*true\b|--no-verify"
)
MOST = 10  # signs that are listed


def weaker(diff: str) -> tuple[str, ...]:
    """Places where a change may prove less than before: lost or skipped tests, muted checks."""
    found: list[str] = []
    for path, gone, new in _files(diff):
        lost = sum(map(bool, map(_TEST.match, gone))) - sum(map(bool, map(_TEST.match, new)))
        if lost > 0 and _TEST_FILE.search(path):
            found.append(f"{path}: {lost} tests fewer")
        for name, looks in (("skips a test", _SKIPS), ("mutes a check", _SILENT)):
            before = sum(1 for line in gone if looks.search(line))
            lines = [line.strip() for line in new if looks.search(line)]
            if len(lines) > before:
                found.append(f"{path} {name}: {lines[0][:LONGEST]}")
    return tuple(found[:MOST])


def _files(diff: str) -> Iterator[tuple[str, Sequence[str], Sequence[str]]]:
    """Path, lines taken away and lines added."""
    for part in re.split(r"^diff --git ", diff, flags=re.MULTILINE)[1:]:
        head, _, body = part.partition("\n@@")
        path = head.partition("\n")[0].rpartition(" b/")[2]
        lines = body.split("\n")
        yield (
            path,
            [line[1:] for line in lines if line.startswith("-")],
            [line[1:] for line in lines if line.startswith("+")],
        )
