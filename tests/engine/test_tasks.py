"""Big tickets: all tasks in one session, one review at the end."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.history import Record
from afk.domain.lifecycle import Role, State
from afk.domain.planner import Action, Situation, Step
from afk.domain.tickets import Lane, Size
from afk.engine.crew import Done, Task
from afk.engine.loop import Loop
from tests.engine.test_loop import DEV, Outside, board, luck_of, run, ticket

__all__ = ["board"]
TASKS = ("Store the price", "Show the price", "Sort by price")
ENDING = ["reviewer", "architect"]


@dataclass
class Team(Outside):
    """Notes every run and what it was told about the tasks."""

    runs: list[tuple[str, str]] = field(default_factory=list)

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        self.runs.append((task.role, task.more(DEV)))
        return super().start(task, picked)


def big(board: Board, **more: object) -> int:
    usual: dict[str, object] = {"size": Size.L, "tasks": TASKS, "lane": Lane.STANDARD}
    return board.add(ticket(1, **(usual | more)), "me")


def test_a_big_ticket_is_built_in_one_session(board: Board, tmp_path: Path) -> None:
    n, team = big(board), Team(luck_of(1))
    run(board, team, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert [role for role, _ in team.runs] == [Role.DEV, *ENDING]
    assert team.runs[0][1] == ""
    assert board.built(n) == TASKS


def test_a_ticket_with_built_tasks_gets_all_the_others_at_once(board: Board) -> None:
    here = board.ticket(big(board))
    so_far = Situation(State.BUILDING, record=Record(tasks=TASKS[:1]), tasks_left=2)
    more, mine = Loop._tasks_of(here, Step(Action.BUILD, ""), so_far)  # noqa: SLF001
    assert "in the code already:\n- Store the price\n" in more(DEV)
    assert "others now:\n- Show the price\n- Sort by price" in more(DEV)
    assert mine("c2") == TASKS[1:]


@pytest.mark.parametrize("seed", range(12))
def test_nothing_is_lost_when_afk_dies(board: Board, tmp_path: Path, seed: int) -> None:
    n = big(board)
    run(board, Outside(luck_of(seed), kill=0.15), tmp_path)
    assert board.ticket(n).state is State.DONE
    assert board.built(n) == TASKS
