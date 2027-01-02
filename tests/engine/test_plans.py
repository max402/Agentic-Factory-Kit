"""The architect reads the owner's plans and slices what is wanted."""

import json
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from afk.board.store import Board
from afk.config.project import ConfigError, parse
from afk.domain.history import Ci
from afk.domain.lifecycle import Role, State
from afk.domain.tickets import Kind, Ticket
from afk.engine.answers import BadAnswerError
from afk.engine.crew import Done, Task
from afk.engine.loop import Loop
from afk.engine.plans import read_plans
from afk.providers.tool import Outcome, Reply
from tests.engine.test_loop import DEV, PROJECT, SENIOR, Outside, loop_for, luck_of, run, ticket
from tests.engine.test_pulls import World

ROLES = {
    Role.DEV: (DEV,), Role.SENIOR_DEV: (SENIOR,), Role.ARCHITECT: (SENIOR,),
    Role.ANALYST: (DEV,),
}  # fmt: skip
NOTHING: dict[str, object] = {"why": "nothing to build", "stories": [], "changes": []}


def feature(n: int, *after: int) -> dict[str, object]:
    return {"title": f"Feature {n}", "story": f"A user does {n}.", "after": list(after)}


class Planner(Outside):
    """The made-up agents, with an architect whose answers a test can set."""

    def __init__(self, **project: object) -> None:
        super().__init__(luck_of(1))
        self.project = replace(PROJECT, roles=ROLES, **project)  # type: ignore[arg-type]
        self.plan: dict[str, object] = NOTHING
        self.slices: dict[str, object] = {"whole": True, "why": "small", "guide": "Use the cache."}
        self.asked: list[tuple[Role, str]] = []

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        self.asked.append((task.role, task.prompt))
        if "The owner keeps plans" in task.prompt:
            return self._says(task, self.plan)
        if "how this wish is cut" in task.prompt:
            picked()
            return self._says(task, self.slices)
        return super().start(task, picked)

    def _says(self, task: Task, answer: dict[str, object]) -> Done:
        assert task.role is Role.ARCHITECT
        return Done(SENIOR, Reply(Outcome.OK, json.dumps(answer)), task.logs or Path())


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    with Board.open(tmp_path / "b.db") as opened:
        yield opened


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    folder = tmp_path / "notes"
    folder.mkdir()
    git(folder, "init", "-q")
    save(folder, "scope.md", "Users can pay by card.")
    return folder


def git(folder: Path, *command: str) -> None:
    who = ("-c", "user.name=o", "-c", "user.email=o@localhost")
    subprocess.run(["git", "-C", str(folder), *who, *command], check=True)


def save(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "plans")


def look(loop: Loop, outside: Outside, hours: float = 2) -> None:
    """Twice, because the first look only waits a minute."""
    loop.plans.look(1, now)
    outside.now += hours * 3600
    loop.plans.look(1, now)
    loop.plans.look(1, now)


def now[T](work: Callable[[], T]):  # type: ignore[no-untyped-def]  # noqa: ANN201
    from concurrent.futures import Future  # noqa: PLC0415

    done: Future[T] = Future()
    done.set_result(work())
    return done


def test_a_plan_becomes_a_story_with_its_features(
    board: Board, tmp_path: Path, notes: Path
) -> None:
    outside = Planner(plans=(notes / "scope.md",))
    outside.plan = {
        "why": "the owner wants cards",
        "stories": [
            {"title": "Pay", "story": "Pay.", "features": [feature(1), feature(2, 1)]},
            {"title": "", "story": "", "features": [feature(3, 2)]},
        ],
        "changes": [],
    }
    loop = loop_for(board, outside, tmp_path)
    look(loop, outside)
    tickets = board.tickets()
    assert "Users can pay by card." in outside.asked[0][1]
    assert [t.title for t in tickets.values()] == ["Pay", "Feature 1", "Feature 2", "Feature 3"]
    assert tickets[1].kind is Kind.STORY
    assert (tickets[2].part_of, tickets[3].part_of, tickets[4].part_of) == (1, 1, None)
    assert tickets[3].blocked_by == {2}
    assert tickets[4].blocked_by == {3}
    assert {tickets[n].state for n in (2, 3, 4)} == {State.SHAPING}

    look(loop, outside)  # nothing has changed
    assert len(outside.asked) == 1
    save(notes, "scope.md", "Users can pay by card or by bill.")
    outside.plan = NOTHING
    look(loop, outside)
    assert "+Users can pay by card or by bill." in outside.asked[-1][1]
    assert len(board.tickets()) == 4


def test_what_a_folder_has_at_first_is_no_news_and_drafts_are_left_alone(
    board: Board, tmp_path: Path, notes: Path
) -> None:
    outside = Planner(plans=(notes,))
    loop = loop_for(board, outside, tmp_path)
    look(loop, outside)
    (notes / "draft.md").write_text("perhaps")
    look(loop, outside)
    assert not outside.asked
    save(notes, "log.md", "today")
    look(loop, outside)  # the draft was committed with it, the log is no plan
    assert "### draft.md (new)" in outside.asked[0][1]
    assert "log.md" not in outside.asked[0][1]


def test_a_page_that_is_being_changed_waits_and_the_others_are_read(
    board: Board, tmp_path: Path, notes: Path
) -> None:
    save(notes, "ready.md", "Users can search.")
    (notes / "scope.md").write_text("Users can pay by bill.")
    outside = Planner(plans=(notes / "scope.md", notes / "ready.md"))
    loop = loop_for(board, outside, tmp_path)
    loop.plans.look(1, now)
    outside.now += 3600
    said = loop.plans.look(1, now)
    assert "not read before their changes are committed: scope.md" in said
    assert "Users can search." in outside.asked[0][1]
    assert "pay by" not in outside.asked[0][1]
    look(loop, outside)  # it still waits, and that was said already
    assert len(outside.asked) == 1

    save(notes, "scope.md", "Users can pay by bill.")
    outside.now += 60  # a page that waits is looked at again soon
    loop.plans.look(1, now)
    loop.plans.look(1, now)
    assert "Users can pay by bill." in outside.asked[-1][1]


def test_the_architect_is_told_which_pages_are_older_than_the_brief(
    board: Board, tmp_path: Path, notes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2001-01-01T00:00:00Z")
    save(notes, "old.md", "Users pay by cheque.")
    board.put_brief("Users pay by card.", "owner")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2099-01-01T00:00:00Z")
    save(notes, "new.md", "Users can search.")
    outside = Planner(plans=(notes / "old.md", notes / "new.md"))
    look(loop_for(board, outside, tmp_path), outside)
    prompt = outside.asked[0][1]
    assert "### old.md (new, older than the brief)" in prompt
    assert "### new.md (new)" in prompt


def test_an_answer_without_sense_is_asked_for_again(
    board: Board, tmp_path: Path, notes: Path
) -> None:
    outside = Planner(plans=(notes / "scope.md",))
    outside.plan = {"stories": []}
    loop = loop_for(board, outside, tmp_path)
    look(loop, outside)
    assert not board.tickets()
    outside.plan = {"why": "x", "stories": [{"features": [feature(1)]}]}
    look(loop, outside)
    assert [t.title for t in board.tickets().values()] == ["Feature 1"]


def test_plans_change_what_is_not_begun_and_follow_what_is(
    board: Board, tmp_path: Path, notes: Path
) -> None:
    waits, runs = board.add(ticket(1), "me"), board.add(ticket(2), "me")
    board.move(runs, State.BUILDING, "afk")
    outside = Planner(plans=(notes / "scope.md",))
    changes = [{"ticket": f"SHOP-{n}", "what": "It is blue."} for n in (waits, runs)]
    outside.plan = {"why": "a new colour", "stories": [], "changes": changes}
    look(loop_for(board, outside, tmp_path), outside)
    tickets = board.tickets()
    assert tickets[waits].state is State.SHAPING
    assert "It is blue." in tickets[waits].story
    assert "It is blue." not in tickets[runs].story
    assert tickets[3].blocked_by == {runs}


@pytest.mark.parametrize(
    "answer",
    [
        {"stories": []},
        {"why": "x", "stories": [{"features": [feature(1, 1)]}]},
        {"why": "x", "stories": [{"features": [feature(1), feature(2)]}]},
        {"why": "x", "changes": [{"ticket": "SHOP-9", "what": "y"}]},
        {"why": "x", "changes": [{"ticket": "?", "what": "y"}]},
    ],
)
def test_a_broken_plan_is_refused(answer: dict[str, object]) -> None:
    with pytest.raises(BadAnswerError):
        read_plans(json.dumps(answer), "SHOP", {})


def test_the_architect_slices_and_the_analyst_describes(board: Board, tmp_path: Path) -> None:
    n = board.add(Ticket(0, "A wish"), "me")
    board.move(n, State.SHAPING, "me")
    outside = Planner()
    run(board, outside, tmp_path)
    assert [role for role, _ in outside.asked[:2]] == [Role.ARCHITECT, Role.ANALYST]
    assert "Use the cache." in outside.asked[1][1]
    assert "If you split it" not in outside.asked[1][1]
    assert outside.merges == [n]


def test_a_big_wish_is_cut_by_the_architect_once(board: Board, tmp_path: Path) -> None:
    n = board.add(Ticket(0, "A big wish"), "me")
    board.move(n, State.SHAPING, "me")
    outside = Planner()
    outside.slices = {"why": "two things", "parts": [feature(1), feature(2, 1)]}
    run(board, outside, tmp_path)
    assert board.ticket(n).kind is Kind.EPIC
    assert board.ticket(n).state is State.DONE
    assert sum("how this wish is cut" in prompt for _, prompt in outside.asked) == 1


def test_a_bug_goes_straight_to_the_analyst(board: Board, tmp_path: Path) -> None:
    n = board.add(Ticket(0, "It breaks", Kind.BUG), "me")
    board.move(n, State.SHAPING, "me")
    outside = Planner()
    run(board, outside, tmp_path)
    assert outside.asked[0][0] is Role.ANALYST


def test_without_pull_requests_the_branch_is_checked_and_merged(
    board: Board, tmp_path: Path
) -> None:
    world = World(tmp_path, board)
    world.team.project = replace(world.team.project, pull_requests=False)
    n = board.add(ticket(1), "me")
    world.run()
    assert board.ticket(n).state is State.DONE
    assert not world.github.pulls
    assert any(e.detail.get("ci") == Ci.GREEN.value for e in board.events(n))


def test_the_settings_for_plans() -> None:
    project = parse(
        {
            "project": {"key": "SHOP", "plans": ["~/notes/shop"]},
            "policy": {"plans_hours": 2, "pull_requests": False},
        }
    )
    assert project.plans == (Path.home() / "notes" / "shop",)
    assert (project.plans_hours, project.pull_requests) == (2, False)
    with pytest.raises(ConfigError, match="whole path"):
        parse({"project": {"key": "SHOP", "plans": ["notes"]}})
