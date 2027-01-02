"""Hands the owner's new plans and decisions to the architect, who makes tickets of them.

The pages lie in git, usually outside the project. What the architect answers becomes tickets, which
the analyst then describes in detail. A page is asked about again only when it has changed.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afk.board.store import Board, Link
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.stories import grouped
from afk.domain.tickets import Kind, Ticket
from afk.engine import answers, prompts
from afk.engine.cost import RAN, used
from afk.engine.crew import Done, Task
from afk.engine.health import Beside, Starter
from afk.machine.processes import end_left_over
from afk.providers.tool import Outcome
from afk.workspace.pages import committed_at, editing, versions, what_is_new

WHO = "afk"
SLICED = "sliced"  # the architect has looked at it, so it is not asked again
OF_A_SPLIT = "of_a_split"  # notes a story that afk made
FIRST = 60.0  # seconds after the start
AGAIN = 1800.0  # seconds, after a look that came to nothing
SOON = 60.0  # seconds, while a page waits for its commit
MOST_TEXT = 60_000  # characters for one look; the rest comes in the next one
MOST_FEATURES = 24  # of one look
NOT_BEGUN = {State.IDEA, State.SHAPING, State.READY}


@dataclass(frozen=True)
class Feature:
    title: str
    story: str
    after: tuple[int, ...] = ()  # places in the list of all new features, from 0


@dataclass(frozen=True)
class Planned:
    stories: tuple[tuple[str, str, tuple[int, ...]], ...]  # title, text, its features
    features: tuple[Feature, ...]
    changes: tuple[tuple[int, str], ...]  # a ticket that is there, and what is different now
    why: str


@dataclass
class Plans:
    board: Board
    crew: Starter
    places: Sequence[Path]  # a file is read from the start, a folder from now on
    folder: Path  # where the architect may read the code
    logs: Path
    key: str
    clock: Callable[[], float]
    running: Path | None = None  # the logs of the architect who is asked now
    _next: float | None = None
    _asked: tuple[dict[str, str], Future[Done]] | None = None
    _said: str = field(default="")
    _held: str = field(default="")

    @property
    def file(self) -> Path:
        return self.logs.parent / "plans.json"

    def look(self, hours: float, beside: Beside) -> list[str]:
        """Asked in every round. Returns what is new for the log."""
        if self._asked:
            return self._take_in() if self._asked[1].done() else []
        if self._next is None:
            self._next = self.clock() + FIRST
        if not self.places or not hours or self.clock() < self._next:
            return []
        self._next = self.clock() + hours * 3600
        try:
            new, text, held = self._news()
        except (OSError, ValueError) as error:
            said, self._said = self._said, str(error)
            return [] if said == str(error) else [f"the plans cannot be read: {error}"]
        self._said = ""
        found, names = list[str](), ", ".join(Path(page).name for page in held)
        if held:
            self._next = min(self._next, self.clock() + SOON)
            if names != self._held:
                found = [f"not read before their changes are committed: {names}"]
        self._held = names
        if not new:
            return found
        open_ones = [t for t in self.board.tickets().values() if t.state is not State.CANCELLED]
        prompt = prompts.plans(text, self._listed(open_ones), self.board.brief())
        logs = self.logs / f"plans-{self.clock():.0f}"
        task = Task(Role.ARCHITECT, prompt, self.folder, 1, (), logs)
        self._asked = new, beside(lambda: self.crew.start(task))
        self.running = logs
        return [*found, f"the architect reads {len(new)} new or changed plans"]

    def _listed(self, tickets: Sequence[Ticket]) -> str:
        return "\n".join(
            f"- {self.key}-{t.number} ({t.kind}, {t.state}"
            + (f", part of {self.key}-{t.part_of}" if t.part_of else "")
            + f"): {t.title}"
            for t in tickets
        )

    def _news(self) -> tuple[dict[str, str], str, list[str]]:
        """The pages to ask about with their versions, what is new in them, and those that wait."""
        now, unfinished = versions(self.places), editing(self.places)
        known: dict[str, str] = {}
        begun = self.file.exists()
        if begun:
            known = json.loads(self.file.read_text(encoding="utf-8"))
        named = {str(p) for p in self.places if not p.is_dir()}
        folders = [str(p) for p in self.places if p.is_dir() and f"{p}/" not in known]
        # What a folder held when afk first saw it is how things are, not news.
        old = {
            page: version
            for page, version in now.items()
            if page not in known and page not in named and any(page.startswith(f) for f in folders)
        }
        if old or folders or not begun:
            known |= old | {f"{f}/": "seen" for f in folders}
            self._keep(known)
        new, texts, room = dict[str, str](), list[str](), MOST_TEXT
        held, brief_at = list[str](), self.board.brief_at()
        for page, version in now.items():
            if known.get(page) == version:
                continue
            if page in unfinished:
                held.append(page)
                continue
            text = what_is_new(page, known.get(page, ""), version)
            if new and len(text) > room:
                self._next = self.clock()  # the others come right after these
                break
            if len(text) > MOST_TEXT:
                text = f"{text[:MOST_TEXT]}\n[The rest is left out.]"
            how = "what has changed" if known.get(page) else "new"
            if committed_at(page) < brief_at:
                how += f", {prompts.OLDER}"
            texts.append(f"### {Path(page).name} ({how})\n\n{text}")
            new[page], room = version, room - len(text)
        return new, "\n\n".join(texts), held

    def _keep(self, known: Mapping[str, str]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        half = self.file.with_suffix(".new")
        half.write_text(json.dumps(known, indent=1), encoding="utf-8")
        half.replace(self.file)

    def end(self) -> None:
        """The architect is asked again later. Nothing is lost."""
        if self.running and self._asked and not self._asked[1].done():
            with suppress(OSError):
                end_left_over(self.running)

    def _take_in(self) -> list[str]:
        assert self._asked  # noqa: S101
        new, future = self._asked
        self._asked = self.running = None
        tickets = self.board.tickets()
        try:
            done = future.result()
            if done.reply.outcome is not Outcome.OK:
                raise answers.BadAnswerError(done.reply.error or done.reply.outcome)  # noqa: TRY301
            planned = read_plans(done.reply.text, self.key, tickets)
        except Exception as error:  # noqa: BLE001  the look is repeated, the tickets go on
            self._next = self.clock() + AGAIN
            return [f"the look at the plans came to nothing: {error}"]
        with self.board.write():
            made = self._make(planned, done.agent.name)
            said = [f"{self.key}-{n}: planned, {self.board.ticket(n).title}" for n in made]
            for number, what in planned.changes:
                made.append(self._change(number, what, done.agent.name))
                said.append(f"{self.key}-{made[-1]}: the plans have changed it")
            if made:
                self.board.note(made[0], done.agent.name, RAN, "", used(Role.ARCHITECT, done))
        known = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self._keep(known | new)
        return said or [f"the plans bring no new ticket: {planned.why}"]

    def _make(self, planned: Planned, who: str) -> list[int]:
        """The features, in their stories if they belong to one."""
        homes, made = dict[int, int](), list[int]()
        for title, story, members in planned.stories:
            groups = grouped(len(members))
            left = list(members)
            for i, group in enumerate(groups, start=1):
                name = title if len(groups) == 1 else f"{title} ({i} of {len(groups)})"
                home = self.board.add(Ticket(0, name, Kind.STORY, story=story), who, planned.why)
                for state in (State.SHAPING, State.READY):  # its features are worked out, not it
                    self.board.move(home, state, WHO, "it waits for its features")
                self.board.note(home, who, OF_A_SPLIT)
                for _ in group:
                    homes[left.pop(0)] = home
        for i, feature in enumerate(planned.features):
            n = self.board.add(Ticket(0, feature.title, story=feature.story), who, planned.why)
            made.append(n)
            if i in homes:
                self.board.link(n, Link.PART_OF, homes[i], who)
            for a in feature.after:
                self.board.link(n, Link.BLOCKED_BY, made[a], who)
            self.board.note(n, who, SLICED, "from the plans")
            self.board.move(n, State.SHAPING, WHO, "from the plans")
        return made

    def _change(self, number: int, what: str, who: str) -> int:
        """Work that has begun goes on as it is, and the difference becomes a ticket after it."""
        old = self.board.ticket(number)
        if old.state in NOT_BEGUN and old.kind not in {Kind.EPIC, Kind.STORY}:
            story = f"{old.story}\n\nChanged by the owner's plans, which win: {what}"
            self.board.edit(number, {"story": story}, who, "the plans have changed")
            if old.state is State.READY:
                self.board.move(number, State.SHAPING, WHO, "the plans have changed")
            return number
        text = f"{what}\n\nIt changes what {self.key}-{number} builds."
        n = self.board.add(Ticket(0, f"Change: {old.title}", story=text), who, "changed plans")
        if old.state not in FINISHED:
            self.board.link(n, Link.BLOCKED_BY, number, who)
        self.board.note(n, who, SLICED, "from the plans")
        self.board.move(n, State.SHAPING, WHO, "the plans have changed")
        return n


def read_plans(text: str, key: str, tickets: Mapping[int, Ticket]) -> Planned:
    data = answers.last_object(text)
    features, stories = list[Feature](), list[tuple[str, str, tuple[int, ...]]]()
    try:
        for s in data.get("stories") or ():
            places = list[int]()
            for f in s["features"]:
                after = tuple(int(a) - 1 for a in f.get("after") or ())
                if any(not 0 <= a < len(features) for a in after):
                    raise answers.BadAnswerError("`after` may only name features before it")
                places.append(len(features))
                features.append(Feature(_words(f, "title"), _words(f, "story"), after))
            if len(places) > 1:
                stories.append((_words(s, "title"), _words(s, "story"), tuple(places)))
        changes = tuple((_number(c, key), _words(c, "what")) for c in data.get("changes") or ())
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        if isinstance(error, answers.BadAnswerError):
            raise
        raise answers.BadAnswerError(f"the plan does not have the form: {error!r}") from error
    if len(features) > MOST_FEATURES:
        raise answers.BadAnswerError(f"{len(features)} features are too many at once")
    if lost := [n for n, _ in changes if n not in tickets]:
        raise answers.BadAnswerError(f"there is no ticket {lost[0]}")
    why = str(data.get("why") or "").strip()
    if not why:
        raise answers.BadAnswerError("the plan has no `why`")
    return Planned(tuple(stories), tuple(features), changes, why)


def _words(data: Mapping[str, Any], name: str) -> str:
    if not isinstance(said := data[name], str) or not said.strip():
        raise answers.BadAnswerError(f"`{name}` is empty")
    return said.strip()


def _number(data: Mapping[str, Any], key: str) -> int:
    return int(str(data["ticket"]).removeprefix(f"{key}-"))
