"""Stories: features are built one by one, then reviewed and merged as a whole. With real git."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from afk.board.store import Board, Link
from afk.domain.history import Ci
from afk.domain.lifecycle import Role, State
from afk.domain.stories import grouped, story_of, whole
from afk.domain.tickets import Criterion, Kind, Lane, Ticket
from afk.domain.undo import Place
from afk.engine.checks import Checked
from afk.engine.crew import Done, Task
from afk.engine.loop import Loop
from afk.providers.tool import Outcome, Reply
from afk.workspace.git import Workspace
from tests.engine.test_loop import DEV, PROJECT, SENIOR, board, ticket
from tests.workspace.test_git import git, practice

__all__ = ["board"]


@dataclass
class Team:
    """Writes one file for each feature and one for each repair. Reviews read all of it."""

    project = replace(PROJECT, roles={**PROJECT.roles, Role.REVIEWER: (SENIOR,)})

    finds: int = 0  # how many reviews still find a bug
    red: int = 0  # how many checks still fail
    prompts: list[tuple[str, str]] = field(default_factory=list)
    saw: list[set[str]] = field(default_factory=list)  # the files that each writer found

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        picked()
        self.prompts.append((task.role, task.prompt))
        if task.role in {Role.DEV, Role.SENIOR_DEV}:
            self.saw.append({p.name for p in task.folder.glob("*.txt")})
            name = f"work{len(self.prompts)}.txt"
            (task.folder / name).write_text("x\n", encoding="utf-8")
            return Done(DEV, Reply(Outcome.OK, '{"can_be_undone": "yes"}'), Path())
        if task.role is Role.ARCHITECT:
            said: dict[str, object] = {"approved": True, "findings": []}
        else:
            said = self.review(task.prompt)
        return Done(SENIOR, Reply(Outcome.OK, json.dumps(said | {"can_be_undone": "yes"})), Path())

    def review(self, prompt: str) -> dict[str, object]:
        bad, self.finds = self.finds > 0, self.finds - 1
        known = "- C1" in prompt
        ids = sorted({w[:-1] for w in prompt.split() if w.startswith("AC") and w.endswith(":")})
        findings = []
        if bad or known:
            state = "open" if bad and not known else "resolved"
            findings = [{"cause": "C1", "state": state, "blocking": True, "text": "they differ"}]
        answers = [{"id": i, "status": "pass", "evidence": "a.py:1"} for i in ids]
        return {"criteria": answers, "findings": findings}

    def check(self, *_: object) -> Checked:
        bad, self.red = self.red > 0, self.red - 1
        return Checked(Ci.FAILED if bad else Ci.GREEN, "output")

    def reviews(self) -> list[str]:
        return [prompt for role, prompt in self.prompts if role is Role.REVIEWER]


def story(board: Board, count: int = 2) -> tuple[int, list[int]]:
    top = board.add(Ticket(0, "Prices", Kind.STORY, story="As a buyer I see prices."), "me")
    parts = [board.add(ticket(i, lane=Lane.STANDARD), "me") for i in range(1, count + 1)]
    for n in parts:
        board.link(n, Link.PART_OF, top, "me")
    return top, parts


def loop_of(board: Board, ws: Workspace, team: Team, folder: Path) -> Loop:
    return Loop(
        board, team, ws, folder / "runs", team.check, Place(public=False), say=lambda _: None
    )


def run(loop: Loop) -> None:
    for _ in range(200):
        if not loop.round():
            return
    raise AssertionError("it never ends")


def files(ws: Workspace) -> set[str]:
    git(ws.main, "fetch", "-q", "origin")
    return set(git(ws.main, "ls-tree", "--name-only", "origin/main").split())


def test_the_features_of_a_story_are_reviewed_once_and_merged_together(
    board: Board, tmp_path: Path
) -> None:
    ws, team = practice(tmp_path), Team()
    top, parts = story(board, 3)
    run(loop_of(board, ws, team, tmp_path))
    assert [board.ticket(n).state for n in (top, *parts)] == [State.DONE] * 4
    assert len(team.reviews()) == 1
    assert "A whole story" in team.reviews()[0]
    assert [c.id for c in board.ticket(top).criteria] == ["AC1", "AC2", "AC3"]
    assert len(files(ws)) == 4  # the three features came in


def test_what_the_review_of_a_story_finds_is_repaired_on_its_branch(
    board: Board, tmp_path: Path
) -> None:
    ws, team = practice(tmp_path), Team(finds=1)
    top, parts = story(board)
    run(loop_of(board, ws, team, tmp_path))
    assert [board.ticket(n).state for n in (top, *parts)] == [State.DONE] * 3
    assert len(team.reviews()) == 2
    repairs = [p for role, p in team.prompts if p.startswith("Repair the change")]
    assert ["they differ" in p for p in repairs] == [True]
    assert len(files(ws)) == 4  # two features and the repair


def test_nothing_reaches_the_base_branch_before_the_whole_story(
    board: Board, tmp_path: Path
) -> None:
    ws, team = practice(tmp_path), Team()
    top, (first, second) = story(board)
    board.move(second, State.PARKED, "me")
    loop = loop_of(board, ws, team, tmp_path)
    run(loop)
    assert board.ticket(first).state is State.VERIFYING
    assert files(ws) == {"a.txt"}
    assert not team.reviews()
    assert "is in SHOP-1" in loop.why(first)
    assert "SHOP-3" in loop.why(top)


def test_a_feature_builds_on_what_its_story_has_already(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    _, (first, second) = story(board)
    board.link(second, Link.BLOCKED_BY, first, "me")
    run(loop_of(board, ws, team, tmp_path))
    assert team.saw == [{"a.txt"}, {"a.txt", "work1.txt"}]


@dataclass
class SameFile(Team):
    """Every build writes the same file, so the second feature does not fit the first."""

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        if task.role is not Role.DEV:
            return super().start(task, picked)
        picked()
        self.prompts.append((task.role, task.prompt))
        self.saw.append({p.name for p in task.folder.glob("*.txt")})
        (task.folder / "same.txt").write_text(f"{len(self.prompts)}\n", encoding="utf-8")
        return Done(DEV, Reply(Outcome.OK, '{"can_be_undone": "yes"}'), Path())


def test_the_features_of_a_story_are_built_side_by_side(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), SameFile()
    top = board.add(Ticket(0, "Prices", Kind.STORY, story="As a buyer I see prices."), "me")
    parts = [board.add(ticket(i, lane=Lane.STANDARD, files=("same.txt",)), "me") for i in (1, 2)]
    for n in parts:
        board.link(n, Link.PART_OF, top, "me")
    run(loop_of(board, ws, team, tmp_path))
    assert team.saw[:2] == [{"a.txt"}, {"a.txt"}]  # neither waited for the other
    assert [board.ticket(n).state for n in (top, *parts)] == [State.DONE] * 3
    assert any(p.startswith("Repair the change") for _, p in team.prompts)


def test_red_checks_of_a_feature_are_repaired_without_a_review(
    board: Board, tmp_path: Path
) -> None:
    ws, team = practice(tmp_path), Team(red=1)
    top, _ = story(board, 1)
    run(loop_of(board, ws, team, tmp_path))
    assert board.ticket(top).state is State.DONE
    assert len(team.reviews()) == 1
    assert sum(p.startswith("Repair the change") for _, p in team.prompts) == 1


def test_a_dropped_story_drops_its_features(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    top, (first, second) = story(board)
    board.move(second, State.PARKED, "me")
    loop = loop_of(board, ws, team, tmp_path)
    run(loop)
    board.move(top, State.CANCELLED, "me")
    run(loop)
    assert {board.ticket(n).state for n in (first, second)} == {State.CANCELLED}
    assert files(ws) == {"a.txt"}


def test_a_ticket_without_a_story_is_reviewed_alone(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    n = board.add(ticket(1, lane=Lane.STANDARD), "me")
    run(loop_of(board, ws, team, tmp_path))
    assert board.ticket(n).state is State.DONE
    assert len(team.reviews()) == 1


def test_only_a_story_holds_features_back() -> None:
    tickets = {
        1: Ticket(1, "Story", Kind.STORY),
        2: Ticket(2, "Split", Kind.EPIC, part_of=1),
        3: Ticket(3, "Part", part_of=2),
        4: Ticket(4, "Milestone", Kind.EPIC),
        5: Ticket(5, "Alone", part_of=4),
    }
    assert [story_of(n, tickets) for n in tickets] == [0, 0, 1, 0, 0]
    merged = tickets | {1: replace(tickets[1], state=State.DONE)}
    assert story_of(3, merged) == 0  # too late for that story


def test_the_criteria_of_the_features_get_new_numbers() -> None:
    a = ticket(1, criteria=(Criterion("AC1", "A."), Criterion("AC2", "After AC1.")))
    b = ticket(2, criteria=(Criterion("AC1", "B, as AC1 says."),), lane=Lane.CAREFUL)
    top = Ticket(1, "Story", Kind.STORY, criteria=(Criterion("AC1", "Own."),))
    got = whole(top, [a, b], ["AC1"], str)
    texts = [(c.id, c.text) for c in got["criteria"]]  # type: ignore[attr-defined]
    assert texts == [
        ("AC1", "Own."),
        ("AC2", "A."),
        ("AC3", "After AC2."),
        ("AC4", "B, as AC4 says."),
    ]
    assert got["lane"] is Lane.CAREFUL


def history(ws: Workspace) -> list[str]:
    git(ws.main, "fetch", "-q", "origin")
    assert not git(ws.main, "log", "--merges", "--format=%s", "origin/main")
    return git(ws.main, "log", "--reverse", "--format=%s", "origin/main").splitlines()[1:]


def test_a_story_arrives_as_one_commit_for_each_feature(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    story(board)
    run(loop_of(board, ws, team, tmp_path))
    assert history(ws) == ["SHOP-2: Change 1", "SHOP-3: Change 2"]


def test_the_repairs_of_a_story_are_one_commit_more(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team(finds=1)
    story(board)
    run(loop_of(board, ws, team, tmp_path))
    assert history(ws) == ["SHOP-2: Change 1", "SHOP-3: Change 2", "SHOP-1: Prices"]


def test_a_story_goes_on_top_of_what_was_merged_meanwhile(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    top, (_, second) = story(board)
    board.move(second, State.PARKED, "me")
    loop = loop_of(board, ws, team, tmp_path)
    run(loop)
    other = board.add(ticket(9, lane=Lane.STANDARD), "me")
    run(loop)
    board.move(second, State.READY, "me")
    run(loop)
    assert board.ticket(top).state is State.DONE
    assert history(ws) == [f"SHOP-{other}: Change 9", "SHOP-2: Change 1", "SHOP-3: Change 2"]
    assert len(files(ws)) == 4


def test_a_ticket_alone_arrives_as_one_commit(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team(red=1)
    board.add(ticket(1, lane=Lane.STANDARD), "me")
    run(loop_of(board, ws, team, tmp_path))
    assert history(ws) == ["SHOP-1: Change 1"]


class Quitter(Team):
    """The first writer says only what it will do next."""

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        done = super().start(task, picked)
        if task.role is Role.DEV and len(self.saw) == 1:
            return Done(done.agent, Reply(Outcome.OK, "Now I'll write the tests."), Path())
        return done


def test_a_writer_that_stops_early_is_asked_once_more(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Quitter()
    n = board.add(ticket(1, lane=Lane.STANDARD), "me")
    run(loop_of(board, ws, team, tmp_path))
    writers = [p for role, p in team.prompts if role is Role.DEV]
    assert len(writers) == 2
    assert "Now I'll write the tests." in writers[1]
    assert board.ticket(n).state is State.DONE
    assert not [d for d in board.decisions() if d.state == "waiting"]


def test_the_reviewer_hears_about_the_named_tests(board: Board, tmp_path: Path) -> None:
    ws, team = practice(tmp_path), Team()
    board.add(ticket(1, lane=Lane.STANDARD), "me")
    run(loop_of(board, ws, team, tmp_path))
    assert "The tests that the criteria name:\n- AC1 [ci] " in team.reviews()[0]


def test_the_parts_of_a_split_are_put_into_stories() -> None:
    assert [len(g) for g in grouped(3)] == [3]
    assert [len(g) for g in grouped(5)] == [3, 2]
    assert [len(g) for g in grouped(8)] == [4, 4]
    assert [list(g) for g in grouped(2)] == [[0, 1]]
