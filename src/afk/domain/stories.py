"""A story: a few features that are built one by one, then judged and merged as a whole.

Its features are not reviewed. Each one joins the story's branch once its checks pass. When all have
joined, the story takes over their criteria and goes the way of any ticket: checks, review,
repairs, merge.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from afk.domain.lifecycle import FINISHED, State
from afk.domain.tickets import Criterion, Detail, Kind, Lane, Ticket

MOST_FEATURES = 4  # in a story that afk makes
GROUPS = {Kind.EPIC, Kind.STORY}  # they hold other tickets
JOINED = {State.VERIFYING, State.DONE}  # a feature in one of these is in its story's branch
_DROPPED = {State.CANCELLED, State.DUPLICATE}
_ID = re.compile(r"\bAC\d+\b")
_HEAD = "Feature "


def story_of(number: int, tickets: Mapping[int, Ticket]) -> int:
    """The story whose branch this feature goes into. 0: it goes into the base branch itself."""
    ticket = tickets[number]
    up = None if ticket.kind in GROUPS else ticket.part_of
    while up is not None and up in tickets:
        story = tickets[up]
        if story.kind is Kind.STORY:
            # Too late for a story that is merged: it is a ticket like any other then.
            late = story.state in JOINED and ticket.state not in JOINED | FINISHED
            return 0 if late else up
        up = story.part_of
    return 0


def features(story: int, tickets: Mapping[int, Ticket]) -> list[Ticket]:
    """All that is built for it, also the parts of a feature that was split. The dropped are not."""
    out, todo, seen = [], [story], set[int]()
    while todo:
        up = todo.pop()
        if up in seen:
            continue
        seen.add(up)
        for n, t in tickets.items():
            if t.part_of == up and t.state not in _DROPPED:
                todo.append(n)
                if t.kind not in GROUPS:
                    out.append(t)
    return sorted(out, key=lambda t: t.number)


def whole(
    story: Ticket, parts: Sequence[Ticket], own: Sequence[str], name: Callable[[int], str]
) -> dict[str, object]:
    """What the story has to hold once its features are in: the fields to change.

    Every feature counts its criteria from 1, so they get new numbers. `own`: the ids of the
    criteria that the owner gave the story itself.
    """
    criteria = [c for c in story.criteria if c.id in own]
    last = max((int(c.id[2:]) for c in criteria if _ID.fullmatch(c.id)), default=0)
    details = [d for d in story.details if not d.title.startswith(_HEAD)]
    for part in parts:
        numbers = {c.id: f"AC{last + i}" for i, c in enumerate(part.criteria, 1)}
        last += len(numbers)
        criteria += [_renumbered(c, numbers) for c in part.criteria]
        lines = [_ids(part.story, numbers)]
        for head, items in (("Tasks", part.tasks), ("Out of scope", part.out_of_scope)):
            if items:
                lines += [f"{head}:", *(f"- {_ids(i, numbers)}" for i in items)]
        lines += [f"{d.title}:\n{_ids(d.text, numbers)}" for d in part.details]
        if numbers:
            lines.append(f"Its criteria are {', '.join(numbers.values())}.")
        details.append(Detail(f"{_HEAD}{name(part.number)}: {part.title}", "\n".join(lines)))
    lanes = [story.lane, *(p.lane for p in parts)]
    return {
        "criteria": tuple(criteria),
        "details": tuple(details),
        "files": tuple(dict.fromkeys(f for p in parts for f in p.files)),
        "level": max((p.level or 1 for p in parts), default=1),
        # Never fast: one look and one repair are too few for several features.
        "lane": Lane.CAREFUL if Lane.CAREFUL in lanes else Lane.STANDARD,
    }


def _renumbered(criterion: Criterion, numbers: Mapping[str, str]) -> Criterion:
    return replace(criterion, id=numbers[criterion.id], text=_ids(criterion.text, numbers))


def _ids(text: str, numbers: Mapping[str, str]) -> str:
    return _ID.sub(lambda m: numbers.get(m[0], m[0]), text)


def grouped(parts: int) -> list[range]:
    """The places of the parts of a split, as stories of 4 at most and as even as that goes."""
    count = -(-parts // MOST_FEATURES)
    size, more = divmod(parts, count)
    at, found = 0, list[range]()
    for i in range(count):
        end = at + size + (i < more)
        found.append(range(at, end))
        at = end
    return found
