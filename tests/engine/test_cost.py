from pathlib import Path

import pytest

from afk.board.store import Board
from afk.domain.history import ArchitectReviewed
from afk.domain.lifecycle import Role, State
from afk.engine.cost import RAN, WASTED, cost_of, cost_words, requests_of, requests_words, shares
from tests.engine.test_loop import Outside, board, luck_of, run, ticket

__all__ = ["board"]


def used(role: Role, read: int, cached: int | None = 0) -> dict[str, object]:
    return {"role": role.value, "tokens": [read, 10], "cached": cached, "seconds": 60}


def test_it_is_split_by_the_kind_of_work(board: Board) -> None:
    n = board.add(ticket(1), "me")
    board.note(n, "a", RAN, "", used(Role.DEV, 1000, 900))
    board.note(n, "b", RAN, "", used(Role.REVIEWER, 200))
    board.note(n, "b", WASTED, "no JSON", used(Role.REVIEWER, 50))
    board.note(n, "a", RAN, "", used(Role.DEV, 300, None))
    cost = cost_of(board)
    assert {k: s.read for k, s in cost.kinds.items()} == {
        "building": 1000, "reviewing": 200, "without a result": 50, "repairing": 300,
    }  # fmt: skip
    assert (cost.all.read, cost.all.runs, cost.agents["a"].read) == (1550, 4, 1300)
    text = cost_words(cost, str)
    assert "building" in text
    assert "90 %" in text
    assert "?" in text  # one run did not say how much was cached
    assert cost_of(board, "9999").all.runs == 0


def spent(
    role: Role, time: tuple[float, float], price: float | None, limit: tuple[float, float]
) -> dict[str, object]:
    """`limit`: percent used before and after. Less than before means that it started again."""
    (begun, end), (then, now) = time, limit
    return used(role, 100) | {
        "agent": {"provider": "plan"}, "price": price, "begun": begun, "seconds": end - begun,
        "largest": 70, "requests": 3, "limits": {"5 hour": [then, None, now, None]},
    }  # fmt: skip


def test_a_finished_ticket_costs_whoever_built_it_first(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    run(board, Outside(luck_of(3)), tmp_path)
    old = cost_of(board).builders
    assert sum(b.tickets for b in old.values()) == 1
    who = next(iter(old))
    runs = old[who].all.runs
    board.note(n, "judge", RAN, "", spent(Role.REVIEWER, (100, 200), 0.5, (10, 14)))
    open_one = board.add(ticket(2), "me")
    board.note(open_one, who, RAN, "", spent(Role.DEV, (300, 400), 9, (14, 15)))
    built = cost_of(board).builders[who]
    assert (built.tickets, built.all.runs, built.all.dollars) == (1, runs + 1, 0.5)
    assert built.judged.dollars == 0.5
    assert built.all.plans == {"plan 5 hour": 4}
    text = cost_words(cost_of(board), str)
    assert "plan 5 hour limit: 4.0 %" in text
    assert "$0.50+" in text  # the made-up runs have no price


def test_a_plan_is_divided_among_the_runs_that_used_it(board: Board) -> None:
    n = board.add(ticket(1), "me")
    for detail in (
        spent(Role.DEV, (10, 110), 3, (10, 20)),
        spent(Role.DEV, (60, 110), 0.5, (12, 20)),
        spent(Role.DEV, (500, 600), None, (40, 41)),  # 20 points before it belong to nobody
        spent(Role.DEV, (700, 800), 1, (98, 6)),  # the limit started again: 6 points since then
    ):
        board.note(n, "a", RAN, "", detail)
    found = [round(p["plan 5 hour"], 2) for _, p in sorted(shares(board.noted(RAN)).items())]
    assert found == [2 + 8 * 0.75, 8 * 0.25, 1, 6]
    assert sum(cost_of(board).agents["a"].plans.values()) == pytest.approx(17)


def test_every_request_is_listed_with_its_breakpoint(board: Board) -> None:
    n = board.add(ticket(1), "me")
    more = {"each": [[0, 0, 90, 10], [90, 5, 0, 1]], "shortened": [[80, 20]], "requests": 2}
    board.note(n, "a", RAN, "", used(Role.DEV, 196) | more)
    board.note(n, "b", RAN, "", used(Role.DEV, 1))  # its tool lists none
    found = requests_of(board)
    assert [(r["request"], r["size"], r["breakpoint"]) for r in found] == [
        (1, 100, 90),
        (2, 96, 95),
    ]
    assert requests_words(found).splitlines()[2].endswith(",dev,a,2,96,95,90,5,0,1")
    assert requests_of(board, "9999") == []
    assert cost_of(board).agents["a"].shortened == 1


def test_it_says_how_often_the_architect_found_more_than_the_reviewer(board: Board) -> None:
    n = board.add(ticket(1), "me")
    board.note(n, "a", RAN, "", used(Role.DEV, 1))
    for approved in (True, False, True):
        board.happened(n, "a", ArchitectReviewed(approved, "c1"))
    cost = cost_of(board)
    assert (cost.designs, cost.refused) == (3, 1)
    assert "judged 3 approved changes and refused 1" in cost_words(cost, str)


def test_every_run_of_the_loop_counts(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(3), trouble=0.3)
    run(board, outside, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert cost_of(board).finished == 1
    assert cost_of(board).all.runs >= 2
