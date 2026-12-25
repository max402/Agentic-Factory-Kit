"""Big tickets: one task in each session, one review at the end."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.history import Ci, Worked
from afk.domain.lifecycle import Role, State
from afk.domain.staffing import Candidate
from afk.domain.tickets import Lane, Size
from afk.engine.checks import Checked
from afk.engine.cost import cost_of
from afk.engine.crew import Done, Task
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import (
    DEV,
    PROJECT,
    SENIOR,
    Outside,
    board,
    loop_for,
    luck_of,
    run,
    ticket,
)

__all__ = ["board"]
TASKS = ("Store the price", "Show the price", "Sort by price")
STRONG = Candidate("strong", "p", level=3)


@dataclass
class Team(Outside):
    """Notes every run. After a failure the strong one takes over."""

    project = replace(PROJECT, roles={**PROJECT.roles, Role.DEV: (DEV, STRONG)})

    runs: list[tuple[str, str]] = field(default_factory=list)
    checks: list[Ci] = field(default_factory=list)
    idle: set[int] = field(default_factory=set)  # runs that find nothing to do
    fails: set[int] = field(default_factory=set)

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        writes = task.role in {Role.DEV, Role.SENIOR_DEV}
        agent = next((a for a in (DEV, STRONG) if a.level >= task.level), STRONG)
        agent = SENIOR if task.role is Role.SENIOR_DEV else agent
        number = len(self.runs)
        self.runs.append((f"{task.role} {agent.name}" if writes else task.role, task.more(agent)))
        if number in self.fails:
            return Done(agent, Reply(Outcome.TIMEOUT, error="summed up 3 times"), Path())
        done = super().start(task, picked)
        if number in self.idle:
            self.left.clear()
        return replace(done, agent=agent) if writes else done

    def check(self, *_: object) -> Checked:
        return Checked(self.checks.pop(0) if self.checks else Ci.GREEN, "output")

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.runs]


def big(board: Board, **more: object) -> int:
    usual: dict[str, object] = {"size": Size.L, "tasks": TASKS, "lane": Lane.STANDARD}
    return board.add(ticket(1, **(usual | more)), "me")


def commits(board: Board, n: int) -> int:
    return sum(isinstance(e, Worked) and bool(e.commit) for e in board.history(n))


ENDING = ["reviewer", "architect"]


def test_a_small_agent_gets_one_task_at_a_time(board: Board, tmp_path: Path) -> None:
    n, team = big(board), Team(luck_of(1))
    run(board, team, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert team.names == ["dev dev"] * 3 + ENDING
    assert commits(board, n) == 3
    assert board.built(n) == TASKS
    cost = cost_of(board)
    assert "repairing" not in cost.kinds
    assert cost.builders["dev"].at_once == 1
    second = team.runs[1][1]
    assert "in the code already:\n- Store the price\n" in second
    assert "only this:\n- Show the price\n" in second
    assert "leave them out:\n- Sort by price\n" in second
    assert "leave them out" not in team.runs[2][1]


def test_a_strong_agent_gets_the_whole_ticket(board: Board, tmp_path: Path) -> None:
    n, team = big(board, level=3), Team(luck_of(1))
    run(board, team, tmp_path)
    assert team.names == ["dev strong", *ENDING]
    assert board.built(n) == TASKS


def test_a_small_ticket_is_built_in_one_go(board: Board, tmp_path: Path) -> None:
    big(board, size=Size.S)
    team = Team(luck_of(1))
    run(board, team, tmp_path)
    assert team.runs[0] == ("dev dev", "")
    assert len(team.runs) == 1 + len(ENDING)


def test_whoever_loses_the_thread_hands_over_to_a_stronger_one(
    board: Board, tmp_path: Path
) -> None:
    n, team = big(board), Team(luck_of(1))
    team.fails = {1}
    run(board, team, tmp_path)
    assert team.names == ["dev dev", "dev dev", "dev strong", *ENDING]
    assert "only this:\n- Show the price\n- Sort by price" in team.runs[2][1]
    assert board.ticket(n).state is State.DONE


def test_a_red_task_is_repaired_before_the_next_one(board: Board, tmp_path: Path) -> None:
    n, team = big(board), Team(luck_of(1))
    team.checks = [Ci.GREEN, Ci.FAILED, Ci.FAILED, Ci.FAILED]
    run(board, team, tmp_path)
    # Two repairs, then the senior, and only then the last task. Nobody reviews a half.
    assert team.names == ["dev dev"] * 4 + ["senior_dev senior", "dev dev", *ENDING]
    assert "not built yet, and somebody else will do it:\n- Sort by price" in team.runs[2][1]
    assert board.ticket(n).state is State.DONE


def test_a_task_that_two_find_done_is_done(board: Board, tmp_path: Path) -> None:
    n, team = big(board), Team(luck_of(1))
    team.idle = {1, 2}
    run(board, team, tmp_path)
    assert team.names == ["dev dev", "dev dev", "dev strong", *ENDING]
    assert (board.built(n), commits(board, n)) == (TASKS, 1)
    assert board.ticket(n).state is State.DONE


@pytest.mark.parametrize("seed", range(12))
def test_nothing_is_lost_when_afk_dies(board: Board, tmp_path: Path, seed: int) -> None:
    n = big(board)
    run(board, Outside(luck_of(seed), kill=0.15), tmp_path)
    assert board.ticket(n).state is State.DONE
    assert board.built(n) == TASKS


def test_ci_waits_for_the_last_task_but_never_longer(board: Board, tmp_path: Path) -> None:
    """A result from between two tasks does not count for the whole ticket."""
    n, team = big(board), Team(luck_of(1))
    loop = loop_for(board, team, tmp_path)
    while len(team.runs) < 2:
        loop.round()
    commit = board.history(n)[-1].commit  # type: ignore[union-attr]
    detail = {"commit": commit, "ci": "green", "between": True}
    board.note(n, "afk", "checked", "", detail)
    here = board.ticket(n)
    assert loop.situation(here, board.tickets()).ci is Ci.GREEN
    assert loop.situation(replace(here, tasks=()), board.tickets()).ci is Ci.PENDING


def test_nobody_pays_for_ci_between_two_tasks(board: Board, tmp_path: Path) -> None:
    n, team = big(board), Team(luck_of(1))
    loop = loop_for(board, team, tmp_path)
    asked: list[str] = []

    class Forge:
        def publish(self, *_: object) -> int:
            return 1

        def ci(self, commit: str) -> tuple[Ci, str]:
            asked.append(commit)
            return Ci.GREEN, "said"

    loop.forge = Forge()  # type: ignore[assignment]
    here = board.ticket(n)
    first = loop._judge(here, "c1", tmp_path, tmp_path, between=True)  # noqa: SLF001
    last = loop._judge(here, "c2", tmp_path, tmp_path, between=False)  # noqa: SLF001
    assert (first.between, last.between, asked) == (True, False, ["c2"])
    team.checks = [Ci.FAILED]
    assert loop._judge(here, "c3", tmp_path, tmp_path, between=True).ci is Ci.FAILED  # noqa: SLF001
