"""What an agent did in one run, readable, from the log that its tool has left. Only reads."""

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from afk.machine.processes import AGENT

EVENTS = "events.jsonl"
NAME = re.compile(r"(\d{1,9})-([a-z_]+)-[0-9a-f]{8}")
MOST = 400  # entries; the last ones are shown
LONGEST = 4000  # characters of one entry


@dataclass(frozen=True)
class Run:
    name: str  # of its folder
    ticket: int
    action: str
    agent: str
    begun: float


@dataclass(frozen=True)
class Said:
    what: str  # "thinks", "says", "does" or "sees"
    text: str


@dataclass(frozen=True)
class Transcript:
    run: Run
    said: list[Said]
    left_out: int  # earlier entries


def runs_of(folder: Path, ticket: int) -> list[Run]:
    """The newest first."""
    found = [r for p in folder.glob(f"{ticket}-*") if (r := _run(p))]
    return sorted(found, key=lambda r: -r.begun)


def transcript(folder: Path, name: str) -> Transcript | None:
    """None: there is no such run. The name comes from a browser."""
    if not NAME.fullmatch(name) or not (run := _run(folder / name)):
        return None
    with (folder / name / EVENTS).open(encoding="utf-8", errors="replace") as lines:
        said = [s for line in lines for s in _said(line)]
    return Transcript(run, said[-MOST:], max(0, len(said) - MOST))


def commands(logs: Path) -> list[str]:
    """What the agent of this run started in a shell, in order, whether it worked or not."""
    try:
        lines = (logs / EVENTS).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [c for line in lines for c in _commands(line)]


def _commands(line: str) -> Iterator[str]:
    try:
        event = json.loads(line)
    except ValueError:
        return
    if not isinstance(event, dict):
        return
    item, message, call = (event.get(n) for n in ("item", "message", "tool_call"))
    given: list[object] = []
    if event.get("type") == "item.completed" and isinstance(item, dict):
        given = [item.get("command")]
    elif event.get("subtype") == "started" and isinstance(call, dict):
        given = [v["args"].get("command") for v in call.values()
                 if isinstance(v, dict) and isinstance(v.get("args"), dict)]  # fmt: skip
    elif event.get("type") == "assistant" and isinstance(message, dict):
        parts = message.get("content")
        given = [
            p["input"].get("command")
            for p in (parts if isinstance(parts, list) else [])
            if isinstance(p, dict) and isinstance(p.get("input"), dict)
        ]
    yield from (c for c in given if isinstance(c, str))


def _run(path: Path) -> Run | None:
    found = NAME.fullmatch(path.name)
    if not found or not (path / EVENTS).is_file():
        return None
    try:
        about = json.loads((path / AGENT).read_text(encoding="utf-8"))
        agent, begun = str(about["agent"]["name"]), float(about["begun"])
    except (OSError, ValueError, KeyError, TypeError):
        agent, begun = "", (path / EVENTS).stat().st_mtime
    return Run(path.name, int(found[1]), found[2], agent, begun)


def _said(line: str) -> Iterator[Said]:
    """The tools write in two forms: messages with parts, or one item for each thing done."""
    try:
        event = json.loads(line)
    except ValueError:
        return
    if not isinstance(event, dict):
        return
    item, message = event.get("item"), event.get("message")
    if event.get("type") == "item.completed" and isinstance(item, dict):
        yield from _item(item)
    elif event.get("type") == "tool_call" and isinstance(call := event.get("tool_call"), dict):
        yield from _call(call, began=event.get("subtype") == "started")
    elif event.get("type") in {"assistant", "user"} and isinstance(message, dict):
        parts = message.get("content")
        for part in parts if isinstance(parts, list) else []:
            if isinstance(part, dict):
                yield from _part(part)


def _item(item: Mapping[str, Any]) -> Iterator[Said]:
    if item.get("type") == "reasoning":
        yield from _one("thinks", item.get("text"))
    elif item.get("type") == "agent_message":
        yield from _one("says", item.get("text"))
    elif item.get("type") == "command_execution":
        yield from _one("does", item.get("command"))
        yield from _one("sees", item.get("aggregated_output"))
    elif item.get("type") == "file_change":
        changes = item.get("changes")
        named = [str(c.get("path")) for c in changes or () if isinstance(c, dict)]
        yield from _one("does", "changes " + ", ".join(named))


def _call(call: Mapping[str, Any], *, began: bool) -> Iterator[Said]:
    """One that is told twice: when it begins and, with its result, when it ends."""
    name, about = next(((k, v) for k, v in call.items() if isinstance(v, dict)), ("", {}))
    if began:
        given = about.get("args") or about.get("arguments") or {}
        told = given.get("command") if isinstance(given, dict) else given
        name = str(about.get("name") or name.removesuffix("ToolCall"))
        yield from _one("does", f"{name}: {told or json.dumps(given, ensure_ascii=False)}")
        return
    result = about.get("result")
    good = result.get("success") if isinstance(result, dict) else None
    yield from _one("sees", good.get("stdout") if isinstance(good, dict) else json.dumps(result))


def _part(part: Mapping[str, Any]) -> Iterator[Said]:
    if part.get("type") == "thinking":
        yield from _one("thinks", part.get("thinking"))
    elif part.get("type") == "text":
        yield from _one("says", part.get("text"))
    elif part.get("type") == "tool_use":
        given = part.get("input")
        given = given if isinstance(given, dict) else {}
        first = given.get("command") or given.get("file_path") or given.get("pattern") or ""
        rest = {k: v for k, v in given.items() if v != first}
        more = "\n" + json.dumps(rest, indent=1, ensure_ascii=False) if rest else ""
        yield from _one("does", f"{part.get('name')}: {first}{more}")
    elif part.get("type") == "tool_result":
        inside = part.get("content")
        if isinstance(inside, list):
            inside = "\n".join(str(p.get("text") or "") for p in inside if isinstance(p, dict))
        yield from _one("sees", inside)


def _one(what: str, text: object) -> Iterator[Said]:
    if isinstance(text, str) and (text := text.strip()):
        cut = f"\n[{len(text) - LONGEST} more characters]" if len(text) > LONGEST else ""
        yield Said(what, text[:LONGEST] + cut)
