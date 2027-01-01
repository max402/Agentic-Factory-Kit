"""afk looks at how it ran, and what it finds becomes tickets on its own board."""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.lifecycle import Role, State
from afk.domain.tickets import Kind
from afk.engine import screens
from afk.engine.answers import BadAnswerError
from afk.engine.around import Around
from afk.engine.crew import Done, Task
from afk.engine.improve import FOUND, read_findings
from afk.engine.loop import Loop
from afk.providers.tool import Outcome, Reply
from afk.web import pages
from tests.engine.test_loop import DEV, PROJECT, Outside, loop_for, luck_of, run
from tests.engine.test_plans import now

HOURS = 12


def finding(decision: str = "ticket", n: int = 1) -> dict[str, str]:
    return {
        "project": "shop", "what": f"Run {n} was repeated", "evidence": "loop.log: again",
        "cause": "afk", "decision": decision, "why": "It costs a run.",
        "title": f"Repeat run {n} once", "story": "A repeat is wasted.",
    }  # fmt: skip


class Watcher(Outside):
    def __init__(self, folder: Path) -> None:
        super().__init__(luck_of(1))
        self.project = replace(PROJECT, improve_hours=HOURS)
        self.now = 1_798_000_000.0
        self.says: dict[str, object] = {"read": True, "summary": "It ran.", "findings": []}
        self.asked: list[str] = []
        self.folder = folder

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        if "You look after afk" not in task.prompt:
            return super().start(task, picked)
        assert task.role is Role.ANALYST
        self.asked.append(task.prompt)
        return Done(DEV, Reply(Outcome.OK, json.dumps(self.says)), task.logs or Path("x"))


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    with Board.open(tmp_path / "b.db") as opened:
        yield opened


@pytest.fixture
def watcher(tmp_path: Path) -> Watcher:
    return Watcher(tmp_path)


def loop_in(board: Board, watcher: Watcher) -> Loop:
    """Its runs lie where those of the other projects are."""
    loop = loop_for(board, watcher, watcher.folder)
    loop.improvement.logs = watcher.folder / "loops" / "afk" / "runs"
    return loop


def worked(watcher: Watcher, name: str = "1-build-0123abcd") -> None:
    watcher.now += 1
    path = watcher.folder / "loops" / "shop" / "runs" / name
    path.mkdir(parents=True)
    os.utime(path, (watcher.now, watcher.now))


def look(loop: Loop, watcher: Watcher, hours: float = HOURS) -> list[str]:
    """Twice, because the first look only waits a few minutes."""
    loop.improvement.look(HOURS, now)
    watcher.now += hours * 3600 + 400
    return [*loop.improvement.look(HOURS, now), *loop.improvement.look(HOURS, now)]


def test_what_it_finds_is_on_the_board_and_gets_built(board: Board, watcher: Watcher) -> None:
    worked(watcher)
    watcher.says = {
        "read": True,
        "summary": "One run was wasted.",
        "findings": [finding(), finding("watch", 2)],
    }
    look(loop_in(board, watcher), watcher)
    assert "shop: " in watcher.asked[0]
    tickets = board.tickets()
    assert (tickets[1].kind, tickets[1].story) == (Kind.EPIC, "One run was wasted.")
    assert (tickets[2].part_of, tickets[2].state) == (1, State.SHAPING)
    assert "Evidence: loop.log: again" in tickets[2].story
    assert [e.detail["decision"] for e in board.noted(FOUND)] == ["ticket", "watch"]

    (shown,) = screens.looks(board, Around(watcher.project, watcher.now))
    html = "".join(map(str, pages.improvement(Around(watcher.project, watcher.now), [shown])))
    for words in ("One run was wasted.", "Run 2 was repeated", "Watched", "It costs a run."):
        assert words in html

    watcher.project = replace(watcher.project, improve_hours=0)
    run(board, watcher, watcher.folder)
    assert watcher.merges == [2]
    assert board.ticket(1).state is State.DONE


def test_it_looks_again_only_when_agents_have_worked(board: Board, watcher: Watcher) -> None:
    loop = loop_in(board, watcher)
    look(loop, watcher)
    assert not watcher.asked
    assert not board.tickets()
    worked(watcher)
    look(loop, watcher)
    assert len(watcher.asked) == 1
    assert board.ticket(1).state is State.DONE  # nothing was found
    look(loop, watcher)
    assert len(watcher.asked) == 1
    worked(watcher, "2-build-0123abcd")
    look(loop, watcher)
    assert len(watcher.asked) == 2


def test_a_restart_does_not_make_it_look_earlier(board: Board, watcher: Watcher) -> None:
    worked(watcher)
    look(loop_in(board, watcher), watcher)
    worked(watcher, "2-build-0123abcd")
    look(loop_in(board, watcher), watcher, hours=1)
    assert len(watcher.asked) == 1


def test_an_answer_without_sense_is_asked_for_again(board: Board, watcher: Watcher) -> None:
    worked(watcher)
    watcher.says = {"read": False, "summary": "All was closed."}
    loop = loop_in(board, watcher)
    assert "came to nothing" in look(loop, watcher)[-1]
    watcher.says = {"read": True, "summary": "Fine.", "findings": []}
    look(loop, watcher, hours=1)
    assert len(board.tickets()) == 1
    assert board.ticket(1).state is State.DONE


@pytest.mark.parametrize(
    "answer",
    [
        {"summary": "x", "findings": []},
        {"read": True, "findings": []},
        {"read": True, "summary": "x"},
        {"read": True, "summary": "x", "findings": [finding("perhaps")]},
        {"read": True, "summary": "x", "findings": [finding() | {"evidence": ""}]},
        {"read": True, "summary": "x", "findings": [finding() | {"story": ""}]},
        {"read": True, "summary": "x", "findings": [finding(n=n) for n in range(4)]},
    ],
)
def test_a_broken_answer_is_refused(answer: dict[str, object]) -> None:
    with pytest.raises(BadAnswerError):
        read_findings(json.dumps(answer))
