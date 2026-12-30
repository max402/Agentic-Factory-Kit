"""Looks every few hours whether something goes wrong again and again, and collects lessons.

The signs come from fixed rules. The analyst is asked only when there is something new, and says for
each sign whether to ignore it, watch it or make a ticket of it. Everything is written on the board
as events of the tickets it is about.
"""

import fnmatch
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from afk.board.store import Board, Entry
from afk.domain.history import add_up
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.review import Disposition
from afk.domain.tickets import Ticket
from afk.engine import answers, prompts
from afk.engine.cost import RAN, used
from afk.engine.crew import Done, Task
from afk.engine.signals import Signal, signals
from afk.machine.processes import end_left_over
from afk.providers.tool import Outcome

MARK = "health"
SIGN = "sign"
HELPED = "helped"
WEEK = 7 * 86400.0
PROPOSED, JUDGED = "lesson", "lesson_judged"
MOST_TICKETS = 3  # a day
MOST_LESSONS, LONGEST = 10, 300  # for one agent; characters of one lesson
FIRST = 600.0  # seconds after the start, so that restarts do not ask each time
AGAIN = 1800.0  # seconds, after a look that came to nothing
CAUSES = {"afk", "agent", "project", "outside"}
VERDICTS = {"ignore", "watch", "ticket"}
# Review notes are what did not block a merge. Once a day the analyst plans or drops the new ones.
NOTES, NOTES_AT, FOLLOWED = "notes", "notes_at", "note_followed"
DAY = 86400.0
DECISIONS = {"planned", "fixed", "dropped"}

# Title and story of a fault of afk itself -> where the ticket went. Empty: nowhere.
type Improve = Callable[[str, str], str]
type Beside = Callable[[Callable[[], Done]], Future[Done]]


class Starter(Protocol):
    def start(self, task: Task, picked: Callable[[], None] = ...) -> Done: ...


@dataclass(frozen=True)
class Note:
    ticket: int
    text: str


def notes_after(board: Board, after: int) -> tuple[list[Note], int]:
    """The open review notes of the tickets that were finished after this event."""
    entries, until = board.news(after)
    done = dict.fromkeys(
        e.ticket
        for e in entries
        if e.what == "moved"
        and isinstance(s := e.detail.get("state"), list)
        and s[-1] == State.DONE
    )
    found = list[Note]()
    closed = {Disposition.RESOLVED, Disposition.WITHDRAWN}
    for n in done:
        texts = dict[str, str]()
        for e in board.events(n):
            if isinstance(said := e.detail.get("findings"), dict):
                texts |= said
        found += [
            Note(n, texts[c.id])
            for c in add_up(board.history(n)).causes
            if not (c.blocking or c.duplicate_of or c.disposition in closed) and c.id in texts
        ]
    return found, until


@dataclass(frozen=True)
class Lesson:
    number: int
    ticket: int
    text: str
    files: tuple[str, ...] = ()
    kept: bool | None = None  # None: nobody has judged it


def all_lessons(board: Board) -> list[Lesson]:
    found = [
        Lesson(i, e.ticket, str(e.detail["text"]))
        for i, e in enumerate(board.noted(PROPOSED), start=1)
    ]
    for e in board.noted(JUDGED):
        i = int(str(e.detail["number"])) - 1
        files = e.detail.get("files")
        patterns = tuple(map(str, files)) if isinstance(files, list) else ()
        text = str(e.detail.get("text") or found[i].text)
        found[i] = Lesson(i + 1, found[i].ticket, text, patterns, bool(e.detail["keep"]))
    return found


def lessons_for(board: Board, ticket: Ticket) -> list[str]:
    """The newest first, those for the ticket's files before those for everything."""
    kept = [x for x in reversed(all_lessons(board)) if x.kept]
    near = [
        x for x in kept if any(fnmatch.fnmatch(f, p) for f in ticket.files for p in x.files)
    ]  # fmt: skip
    return [x.text for x in (*near, *(x for x in kept if not x.files))][:MOST_LESSONS]


def propose(board: Board, number: int, who: str, reply: str) -> None:
    """Takes a lesson out of any agent's answer, if it has one."""
    try:
        said = answers.last_object(reply).get("lesson")
    except answers.BadAnswerError:
        return
    text = " ".join(said.split()) if isinstance(said, str) else ""
    if text and len(text) <= LONGEST and text not in {x.text for x in all_lessons(board)}:
        board.note(number, who, PROPOSED, text, {"text": text})


def judge(board: Board, number: int, who: str, *, keep: bool) -> str:
    known = all_lessons(board)
    if not 1 <= number <= len(known):
        raise ValueError(f"there is no lesson {number}")
    old = known[number - 1]
    detail = {"number": number, "keep": keep, "text": old.text, "files": list(old.files)}
    board.note(old.ticket, who, JUDGED, old.text, detail)
    return old.text


@dataclass
class Health:
    board: Board
    crew: Starter
    folder: Path  # where the analyst may read the code
    logs: Path
    clock: Callable[[], float]
    running: Path | None = None  # the logs of the analyst that is asked now
    _next: float | None = None
    _asked: tuple[list[Signal], list[Lesson], int, Future[Done]] | None = None
    _notes: tuple[list[Note], int] = ([], 0)  # asked about, and the event they reach to

    def look(self, hours: float, beside: Beside, improve: Improve) -> list[str]:
        """Asked in every round. Returns what is new for the log."""
        if self._asked:
            return self._take_in(improve) if self._asked[3].done() else []
        if self._next is None:
            self._next = self.clock() + FIRST
        if not hours or self.clock() < self._next:
            return []
        self._next = self.clock() + hours * 3600
        helped = self._what_helped()
        signs, until = self.new_signs()
        proposed = [x for x in all_lessons(self.board) if x.kept is None]
        notes, upto = self._notes = self._new_notes()
        if not notes and upto:
            self._noted(upto)
        if not signs and not proposed and not notes:
            self.board.set_mark(MARK, until)
            return helped
        prompt = prompts.health(
            [_sign_words(i, s) for i, s in enumerate(signs, start=1)],
            [f"{x.number}. {x.text}" for x in proposed],
            [x.text for x in all_lessons(self.board) if x.kept],
            [f"{i}. (ticket {x.ticket}) {x.text}" for i, x in enumerate(notes, start=1)],
        )
        logs = self.logs / f"health-{self.clock():.0f}"
        task = Task(Role.ANALYST, prompt, self.folder, 1, (), logs)
        self._asked = signs, proposed, until, beside(lambda: self.crew.start(task))
        self.running = logs
        return helped

    def _new_notes(self) -> tuple[list[Note], int]:
        """Once a day. Empty and 0: it is not yet time."""
        if (last := self.board.mark(NOTES_AT)) and self.clock() - last < DAY:
            return [], 0
        return notes_after(self.board, self.board.mark(NOTES))

    def _noted(self, upto: int) -> None:
        self.board.set_mark(NOTES, upto)
        self.board.set_mark(NOTES_AT, int(self.clock()))

    def new_signs(self) -> tuple[list[Signal], int]:
        """Those that nobody has judged, that are watched, or that came back after their ticket."""
        after = self.board.mark(MARK)
        _, until = self.board.news(after)
        last: dict[object, Entry] = {}
        for e in self.board.noted(SIGN):
            last[e.detail["fingerprint"]] = e
        tickets = self.board.tickets()

        def is_new(sign: Signal) -> bool:
            if not (before := last.get(sign.fingerprint)):
                return True
            made = before.detail.get("made")
            over = isinstance(made, int) and tickets[made].state in FINISHED
            return before.detail["verdict"] == "watch" or over

        return [s for s in signals(self.board, after, self.clock()) if is_new(s)], until

    def end(self) -> None:
        """The analyst is asked again later. Nothing is lost."""
        if self.running and self._asked and not self._asked[3].done():
            with suppress(OSError):
                end_left_over(self.running)

    def _what_helped(self) -> list[str]:
        """A week after its ticket is done, a trouble that stayed away counts as solved."""
        ended = {
            e.ticket: e
            for e in self.board.noted("moved")
            if isinstance(s := e.detail.get("state"), list) and s[-1] == State.DONE
        }
        said = {e.detail["fingerprint"] for e in self.board.noted(HELPED)}
        found = list[str]()
        for e in self.board.noted(SIGN):
            made, mark = e.detail.get("made"), e.detail["fingerprint"]
            end = ended.get(made) if isinstance(made, int) else None
            if mark in said or not end or self._age(end) < WEEK:
                continue
            if any(s.fingerprint == mark for s in signals(self.board, end.number, self.clock())):
                continue  # it came back, and is judged again
            said.add(mark)
            why = f"it has not come back in the week after ticket {made}"
            self.board.note(e.ticket, "afk", HELPED, why, {"fingerprint": mark})
            found.append(f"{e.detail['sign']}: {why}")
        return found

    def _age(self, entry: Entry) -> float:
        return self.clock() - datetime.fromisoformat(entry.at).timestamp()

    def _take_in(self, improve: Improve) -> list[str]:
        assert self._asked  # noqa: S101
        signs, proposed, until, future = self._asked
        notes, upto = self._notes
        self._asked = self.running = None
        try:
            done = future.result()
            if done.reply.outcome is not Outcome.OK:
                raise answers.BadAnswerError(done.reply.error or done.reply.outcome)  # noqa: TRY301
            said = read_health(done.reply.text, len(signs), [x.number for x in proposed])
            followed = read_notes(done.reply.text, len(notes)) if notes else ([], [])
        except Exception as error:  # noqa: BLE001  the look is repeated, the tickets go on
            self._next = self.clock() + AGAIN
            return [f"health check came to nothing: {error}"]
        with self.board.write():
            first = [x.ticket for x in proposed] + [x.ticket for x in notes]
            about = signs[0].tickets[0] if signs else first[0]
            self.board.note(about, done.agent.name, RAN, "", used(Role.ANALYST, done))
            words = [self._judged(s, a, done, improve) for s, a in zip(signs, said[0], strict=True)]
            for lesson, a in zip(proposed, said[1], strict=True):
                detail = {"number": lesson.number, "keep": a["keep"], "text": a["text"]}
                files = {"files": a["files"]}
                self.board.note(lesson.ticket, done.agent.name, JUDGED, a["text"], detail | files)
            self.board.set_mark(MARK, until)
            if notes:
                words += self._follow(notes, *followed, done.agent.name)
                self._noted(upto)
        return words

    def _follow(
        self,
        notes: Sequence[Note],
        decided: Sequence[Mapping[str, Any]],
        tickets: Sequence[Mapping[str, Any]],
        who: str,
    ) -> list[str]:
        """Makes tickets of the planned notes, which afk then works out and builds."""
        words, made = list[str](), dict[int, int]()
        for planned in tickets:
            taken = [notes[i - 1] for i in planned["notes"]]
            listed = "\n".join(f"- {x.text}" for x in taken)
            story = f"{planned['story']}\n\nReview notes:\n{listed}"
            new = Ticket(0, planned["title"], story=story, discovered_from=taken[0].ticket)
            number = self.board.add(new, who, "planned from review notes")
            self.board.move(number, State.SHAPING, who, "planned from review notes")
            made |= dict.fromkeys(planned["notes"], number)
            words.append(f"ticket {number} from {len(taken)} review notes: {planned['title']}")
        for i, (note, answer) in enumerate(zip(notes, decided, strict=True), start=1):
            detail = {"text": note.text, "decision": answer["decision"], "made": made.get(i)}
            self.board.note(note.ticket, who, FOLLOWED, answer["why"], detail)
        return words

    def _judged(self, sign: Signal, answer: Mapping[str, Any], done: Done, improve: Improve) -> str:
        verdict, where = answer["verdict"], ""
        about, made = sign.tickets[0], None
        if verdict == "ticket" and self._made_today() >= MOST_TICKETS:
            verdict = "watch"  # it is asked again
        if verdict == "ticket" and answer["cause"] in {"afk", "agent"}:
            where = improve(answer["title"], answer["story"])
        elif verdict == "ticket":
            idea = Ticket(0, answer["title"], story=answer["story"], discovered_from=about)
            made = self.board.add(idea, done.agent.name, "the health check found it")
            where = f"ticket {made}"
        detail = {
            "fingerprint": sign.fingerprint, "verdict": verdict, "cause": answer["cause"],
            "sign": sign.text, "made": made, "where": where, "title": answer["title"],
        }  # fmt: skip
        self.board.note(about, done.agent.name, SIGN, answer["why"], detail)
        return f"{sign.text}: {verdict}{f', {where}' if where else ''}. {answer['why']}"

    def _made_today(self) -> int:
        day = self.clock() - 86400
        return sum(
            e.detail["verdict"] == "ticket" and datetime.fromisoformat(e.at).timestamp() > day
            for e in self.board.noted(SIGN)
        )


def _sign_words(number: int, sign: Signal) -> str:
    evidence = "\n".join(f"   {e}" for e in sign.evidence)
    tickets = ", ".join(map(str, sign.tickets[:10]))
    return f"{number}. {sign.text} (tickets {tickets})\n{evidence}".rstrip()


def read_health(
    text: str, signs: int, lessons: Sequence[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = answers.last_object(text)
    judged, kept = _by_number(data, "signs"), _by_number(data, "lessons")
    if set(judged) != set(range(1, signs + 1)) or set(kept) != set(lessons):
        raise answers.BadAnswerError("every sign and every lesson has to be there exactly once")
    for a in judged.values():
        if a.get("cause") not in CAUSES or a.get("verdict") not in VERDICTS:
            raise answers.BadAnswerError("a sign has an unknown cause or verdict")
        for name in ("why", "title", "story"):
            a[name] = str(a.get(name) or "").strip()
        if a["verdict"] == "ticket" and not (a["title"] and a["story"]):
            raise answers.BadAnswerError("a ticket needs a title and a story")
    for a in kept.values():
        a["text"], a["keep"] = str(a.get("text") or "").strip(), a.get("keep") is True
        files = a.get("files")
        a["files"] = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
        if a["keep"] and not 0 < len(a["text"]) <= LONGEST:
            raise answers.BadAnswerError("a lesson is one short sentence")
    return [judged[i] for i in sorted(judged)], [kept[i] for i in lessons]


def read_notes(text: str, count: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = answers.last_object(text)
    decided = _by_number(data, "notes")
    if set(decided) != set(range(1, count + 1)):
        raise answers.BadAnswerError("every review note has to be there exactly once")
    for a in decided.values():
        a["why"] = str(a.get("why") or "").strip()
        if a.get("decision") not in DECISIONS or (a["decision"] != "planned" and not a["why"]):
            raise answers.BadAnswerError("a note is planned, or fixed or dropped with a reason")
    tickets = data.get("tickets") or []
    if not isinstance(tickets, list) or not all(isinstance(t, dict) for t in tickets):
        raise answers.BadAnswerError("tickets must be a list")
    taken = list[int]()
    for t in tickets:
        t["title"], t["story"] = (str(t.get(k) or "").strip() for k in ("title", "story"))
        numbers = t.get("notes")
        if not (t["title"] and t["story"] and isinstance(numbers, list) and numbers):
            raise answers.BadAnswerError("a ticket needs a title, a story and its notes")
        taken += numbers
    planned = [i for i, a in sorted(decided.items()) if a["decision"] == "planned"]
    if sorted(taken, key=str) != sorted(planned, key=str) or len(tickets) > MOST_TICKETS:
        raise answers.BadAnswerError("each planned note is in exactly one of 3 tickets at most")
    return [decided[i] for i in sorted(decided)], tickets


def _by_number(data: Mapping[str, Any], name: str) -> dict[int, dict[str, Any]]:
    found = data.get(name) or []
    if not isinstance(found, list) or not all(isinstance(a, dict) for a in found):
        raise answers.BadAnswerError(f"{name} must be a list")
    out = {a["number"]: dict(a) for a in found if isinstance(a.get("number"), int)}
    if len(out) != len(found):
        raise answers.BadAnswerError(f"{name}: a number is missing or there twice")
    return out
