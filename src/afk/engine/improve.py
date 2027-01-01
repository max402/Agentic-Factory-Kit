"""afk works on itself: the analyst reads how all projects of this machine ran, and files tickets.

It runs only on afk's own board. Each look is a group of tickets there: it holds what was found,
what was decided about it and why, and the tickets that came of it, which go the way of any other.
"""

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afk.board.store import Board, Link
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.tickets import Kind, Ticket
from afk.engine import answers, prompts
from afk.engine.cost import RAN, used
from afk.engine.crew import Done, Task
from afk.engine.health import Beside, Starter
from afk.machine.processes import end_left_over
from afk.providers.tool import Outcome

WHO = "afk"
LOOK = "improvement"  # notes the group that a look has made, and when it has ended
FOUND = "found"  # notes one finding there
LAST = "improved_at"
FIRST = 300.0  # seconds after the start
AGAIN = 1800.0  # seconds, after a look that came to nothing
TRIES = 3  # then the next one is waited for
MOST_TICKETS = 3  # of one look
MOST_FINDINGS = 12
DECISIONS = {"ticket", "watch", "ignore"}
CAUSES = {"afk", "agent", "project", "outside", "owner"}
EARLIER = 4  # looks that the analyst is told about


@dataclass(frozen=True)
class Finding:
    project: str
    what: str
    evidence: str
    cause: str
    decision: str
    why: str
    title: str = ""
    story: str = ""


@dataclass
class Improvement:
    board: Board
    crew: Starter
    folder: Path  # afk's code
    logs: Path
    key: str
    clock: Callable[[], float]
    running: Path | None = None  # the logs of the analyst who is asked now
    _next: float | None = None
    _asked: tuple[int, Future[Done]] | None = None
    _begun: int = 0  # what happens during a look belongs to the next one
    _failed: int = field(default=0)

    def look(self, hours: float, beside: Beside) -> list[str]:
        """Asked in every round. Returns what is new for the log."""
        if self._asked:
            return self._take_in(hours) if self._asked[1].done() else []
        if not hours:
            return []
        last = self.board.mark(LAST)
        if self._next is None:
            self._next = max(self.clock() + FIRST, last + hours * 3600 if last else 0)
        if self.clock() < self._next:
            return []
        self._next = self.clock() + hours * 3600
        projects = self._projects(last)
        number = self._open()
        if not projects and not number:
            self.board.set_mark(LAST, int(self.clock()))
            return []
        if not number:
            when = time.strftime("%d %b %Y, %H:%M", time.localtime(self.clock()))
            number = self.board.add(Ticket(0, f"How afk ran until {when}"), WHO, "a regular look")
            self.board.make_epic(number, WHO, "it holds what comes of the look")
            self.board.note(number, WHO, LOOK, "", {"ended": False})
        since = time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else ""
        listed = [t for t in self.board.tickets().values() if t.number != number]
        prompt = prompts.improve(projects, since, self._earlier(number), self._listed(listed))
        logs = self.logs / f"{number}-improve-{uuid.uuid4().hex[:8]}"
        task = Task(Role.ANALYST, prompt, self.folder, 1, (), logs)
        self._begun = int(self.clock())
        self._asked = number, beside(lambda: self.crew.start(task))
        self.running = logs
        return [f"{self.key}-{number}: the analyst looks at how afk ran"]

    def end(self) -> None:
        """The analyst is asked again later. Nothing is lost."""
        if self.running and self._asked and not self._asked[1].done():
            with suppress(OSError):
                end_left_over(self.running)

    def _projects(self, since: float) -> list[tuple[str, str]]:
        """Key and folder of those in which an agent has worked since then."""
        found = []
        for state in sorted(self.logs.parent.parent.glob("*/")):
            runs = state / "runs"
            # Its own looks are no reason for another one.
            new = (p for p in runs.glob("*/") if "-improve-" not in p.name)
            if runs.is_dir() and any(p.stat().st_mtime > since for p in new):
                found.append((state.name, str(state)))
        return found

    def _open(self) -> int:
        """The look that has begun and not ended, 0 if there is none."""
        ended: dict[int, bool] = {}
        for e in self.board.noted(LOOK):
            ended[e.ticket] = bool(e.detail["ended"])
        tickets = self.board.tickets()
        return next(
            (n for n, over in ended.items() if not over and tickets[n].state not in FINISHED), 0
        )

    def _earlier(self, now: int) -> str:
        looks = list(dict.fromkeys(e.ticket for e in self.board.noted(LOOK) if e.ticket != now))
        recent = set(looks[-EARLIER:])
        return "\n".join(
            f"- {e.at[:16]} {e.detail['decision']}: {e.detail['what']} ({e.why})"
            for e in self.board.noted(FOUND)
            if e.ticket in recent
        )

    def _listed(self, tickets: Sequence[Ticket]) -> str:
        return "\n".join(
            f"- {self.key}-{t.number} ({t.state}): {t.title}"
            for t in tickets
            if t.kind is not Kind.EPIC and t.state is not State.CANCELLED
        )

    def _take_in(self, hours: float) -> list[str]:
        assert self._asked  # noqa: S101
        number, future = self._asked
        self._asked = self.running = None
        try:
            done = future.result()
            if done.reply.outcome is not Outcome.OK:
                raise answers.BadAnswerError(done.reply.error or done.reply.outcome)  # noqa: TRY301
            summary, found = read_findings(done.reply.text)
        except Exception as error:  # noqa: BLE001  the look is repeated, the tickets go on
            self._failed += 1
            wait = AGAIN if self._failed % TRIES else hours * 3600
            self._next = self.clock() + wait
            self.board.note(number, WHO, "failed", f"the look came to nothing: {error}")
            return [f"{self.key}-{number}: the look came to nothing: {error}"]
        self._failed = 0
        who, said = done.agent.name, list[str]()
        with self.board.write():
            self.board.note(number, who, RAN, "", used(Role.ANALYST, done))
            self.board.edit(number, {"story": summary}, who, "what the look has shown")
            for f in found:
                made = self._file(number, f, who) if f.decision == "ticket" else 0
                self.board.note(number, who, FOUND, f.why, vars(f) | {"made": made})
                said.append(f"{f.decision}{f' {self.key}-{made}' if made else ''}: {f.what}")
            self.board.note(number, WHO, LOOK, summary, {"ended": True, "run": done.logs.name})
            self.board.set_mark(LAST, self._begun)
            if all(
                t.state in FINISHED for t in self.board.tickets().values() if t.part_of == number
            ):
                self.board.finish_epic(number, WHO, "nothing has to be built")
        return [f"{self.key}-{number}: {words}" for words in said or [summary]]

    def _file(self, look: int, finding: Finding, who: str) -> int:
        same = [
            n
            for n, t in self.board.tickets().items()
            if t.title == finding.title and t.state not in FINISHED
        ]
        if same:
            return same[0]
        new = Ticket(0, finding.title, story=f"{finding.story}\n\nEvidence: {finding.evidence}")
        number = self.board.add(new, who, finding.why)
        self.board.link(number, Link.PART_OF, look, who)
        self.board.move(number, State.SHAPING, WHO, "the look at afk has found it")
        return number


def read_findings(text: str) -> tuple[str, list[Finding]]:
    data = answers.last_object(text)
    if data.get("read") is not True:
        raise answers.BadAnswerError(f"it could not read the logs: {data.get('summary')}")
    summary, listed = data.get("summary"), data.get("findings")
    if not isinstance(summary, str) or not summary.strip() or not isinstance(listed, list):
        raise answers.BadAnswerError("`summary` or `findings` is missing")
    found = [_finding(f) for f in listed]
    if len(found) > MOST_FINDINGS:
        raise answers.BadAnswerError(f"more than {MOST_FINDINGS} findings")
    if sum(f.decision == "ticket" for f in found) > MOST_TICKETS:
        raise answers.BadAnswerError(f"at most {MOST_TICKETS} tickets, the most useful ones")
    return summary.strip(), found


def _finding(data: Mapping[str, Any]) -> Finding:
    if not isinstance(data, dict):
        raise answers.BadAnswerError("a finding is an object")
    names = Finding.__dataclass_fields__
    f = Finding(**{n: str(data.get(n) or "").strip() for n in names})
    if f.decision not in DECISIONS or f.cause not in CAUSES:
        raise answers.BadAnswerError("a finding has an unknown `cause` or `decision`")
    if not (f.what and f.evidence and f.why):
        raise answers.BadAnswerError("a finding needs `what`, `evidence` and `why`")
    if f.decision == "ticket" and not (f.title and f.story):
        raise answers.BadAnswerError("a ticket needs a `title` and a `story`")
    return f
