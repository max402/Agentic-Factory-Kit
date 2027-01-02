"""The loop with made-up agents, a made-up git and a clock that jumps."""

import json
import random
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from afk.board.form import to_data
from afk.board.store import Board, OpenStep
from afk.config.project import Project
from afk.domain.history import Ci, add_up
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.planner import Action, Step
from afk.domain.staffing import Candidate
from afk.domain.tickets import Criterion, Kind, Lane, Method, Priority, Proof, Size, Ticket
from afk.domain.undo import Place
from afk.engine import prompts
from afk.engine.answers import SHAPED, BadAnswerError, read_shape
from afk.engine.checks import Checked
from afk.engine.crew import Done, Nobody, Task
from afk.engine.loop import Loop
from afk.engine.report import collect
from afk.machine.processes import remember
from afk.providers.tool import Outcome, Reply
from afk.workspace.git import Change

DEV = Candidate("dev", "p", level=1)
SENIOR = Candidate("senior", "p", level=3)
PROJECT = Project(
    "SHOP", checks=("make test",), roles={Role.DEV: (DEV,), Role.SENIOR_DEV: (SENIOR,)}
)


class Killed(BaseException):
    """afk dies here."""


@dataclass
class Outside:
    """What survives afk: the branches and the base branch."""

    luck: random.Random
    kill: float = 0
    trouble: float = 0
    now: float = 0
    commits: dict[int, int] = field(default_factory=dict)
    base: int = 0  # how often something was merged
    seen: dict[int, int] = field(default_factory=dict)  # the base in each branch
    left: set[int] = field(default_factory=set)  # changes nobody has committed
    merged_at: dict[int, int] = field(default_factory=dict)
    merges: list[int] = field(default_factory=list)
    risky: set[int] = field(default_factory=set)
    kills: int = 0
    onto: dict[int, int] = field(default_factory=dict)  # feature -> story

    def may_die(self) -> None:
        if self.luck.random() < self.kill:
            self.kills += 1
            raise Killed

    # -- the workspace

    main = Path()

    def prepare(self, n: int) -> Path:
        self.commits.setdefault(n, 0)
        self.seen.setdefault(n, self.base)
        return Path(str(n))

    def take_in_story(self, n: int) -> str:
        self.commits[n] = self.commits.get(n, 0) + 1
        self.seen[n] = self.base
        return self.head(n)

    def linearize(self, *_: object) -> str:
        return ""

    def settle(self, n: int, commit: str, _: Path) -> Path:
        self.left.discard(n)
        assert self.head(n) == commit
        return self.prepare(n)

    def head(self, n: int) -> str:
        return f"{n}:{self.commits[n]}"

    def started(self, n: int) -> bool:
        return self.commits[n] > 0

    def dirty(self, n: int) -> bool:
        return n in self.left

    def merged(self, n: int) -> bool:
        return n in self.merged_at

    def up_to_date(self, n: int) -> bool:
        return self.seen[n] == self.base

    def fetch(self) -> None: ...

    @contextmanager
    def unchanged(self, _: int) -> Iterator[None]:
        yield

    @staticmethod
    def branch(n: int) -> str:
        return f"afk/{n}"

    def change(self, n: int, since: str = "", only: object = ()) -> Change:  # noqa: ARG002
        name = "db/migrations/1.sql" if n in self.risky else f"src/{n}.py"
        return Change({name: "DROP TABLE a;" if n in self.risky else "x = 1"}, 1, "diff")

    def commit(self, n: int, _: str) -> str:
        self.may_die()
        if n not in self.left:
            return ""
        self.left.discard(n)
        self.commits[n] += 1
        self.may_die()
        return self.head(n)

    def push(self, _: int) -> None:
        self.may_die()

    def bring_up_to_date(self, n: int, *, keep_conflict: bool = False) -> str:
        if self.luck.random() < self.trouble / 2 and not keep_conflict:
            return ""
        self.commits[n] += 1
        self.seen[n] = self.base
        self.may_die()
        return "" if keep_conflict else self.head(n)

    def merge(self, n: int, _: str, **__: object) -> str:
        self.may_die()
        if n in self.merged_at:
            return f"m{self.merged_at[n]}"
        if self.seen[n] != self.base:
            return ""
        self.base += 1
        self.merged_at[n] = self.base
        self.merges.append(n)
        self.may_die()
        return f"m{self.base}"

    def remove(self, _: int) -> bool:
        return True

    # -- the checks

    def show(self, *_: object) -> None: ...

    @staticmethod
    def path(n: int) -> Path:
        return Path(str(n))

    def check(self, *_: object) -> Checked:
        self.may_die()
        self.now += 60
        roll = self.luck.random()
        if roll < self.trouble / 4:
            return Checked(Ci.ENVIRONMENT, "no disk")
        return Checked(Ci.FAILED if roll < self.trouble else Ci.GREEN, "output")

    # -- the agents

    project = PROJECT

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        picked()
        self.may_die()
        self.now += 300
        roll = self.luck.random()
        if roll < self.trouble / 4:
            raise Nobody("the plans are used up")
        agent = SENIOR if task.role is Role.SENIOR_DEV else DEV
        logs = task.logs or Path()
        if roll < self.trouble / 2:
            return Done(agent, Reply(self.luck.choice(list(Outcome)[1:])), logs)
        if task.role in {Role.DEV, Role.SENIOR_DEV}:
            if self.luck.random() >= self.trouble / 3:
                self.left.add(int(str(task.folder)))
            self.may_die()
            return Done(agent, Reply(Outcome.OK, '{"can_be_undone": "yes"}'), logs)
        return Done(agent, Reply(Outcome.OK, json.dumps(self.answer(task))), logs)

    def answer(self, task: Task) -> dict[str, object]:
        bad = self.luck.random() < self.trouble
        if task.role is Role.ARCHITECT:
            found = ["a second way"] if bad else []
            return {"approved": not bad, "findings": found, "can_be_undone": "yes"}
        if task.role is Role.ANALYST and "Turn this wish" in task.prompt:
            proof = {"method": "ci", "name": "test_wish"}
            criteria: list[object] = [{"id": "AC1", "text": "It is so.", "proof": proof}]
            shaped = {**to_data(ticket(9)), "criteria": [] if bad else criteria}
            made = {"question": "Which colour?", "chosen": "red", "why": "it is plain"}
            return {name: shaped[name] for name in SHAPED} | {"decisions": [made]}
        if task.role is Role.ANALYST:
            choice = self.luck.choice(["send_back", "fresh_budget", "drop"])
            return {"choice": choice, "why": "it is best", "answer": "do it"}
        known = [w[2:].split(":")[0] for w in task.prompt.splitlines() if w.startswith("- C")]
        findings: list[dict[str, object]] = [
            {"cause": c, "state": "resolved", "blocking": True, "text": "t"} for c in known
        ]
        if bad:
            new = {"cause": f"C{len(known) + 1}", "blocking": True, "text": "wrong"}
            findings.append(new)
        status = "fail" if bad else "pass"
        words = task.prompt.split()
        ids = sorted({w[:-1] for w in words if re.fullmatch(r"AC\d+:", w)} or {"AC1"})
        answers = [{"id": i, "status": status, "evidence": "a.py:1"} for i in ids]
        return {"criteria": answers, "findings": findings, "can_be_undone": "yes"}


def luck_of(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311


def ticket(n: int, **more: object) -> Ticket:
    proof = Proof(Method.CI, f"test_{n}")
    plain: dict[str, object] = {
        "state": State.READY,
        "story": "As a buyer I want it.",
        "tasks": ("do it",),
        "criteria": (Criterion("AC1", "It works.", proof),),
        "out_of_scope": ("the rest",),
        "files": (f"src/{n}.py",),
        "size": Size.S,
        "level": 1,
        "lane": Lane.FAST,
    }
    return Ticket(0, f"Change {n}", **(plain | more))  # type: ignore[arg-type]


def loop_for(board: Board, outside: Outside, folder: Path) -> Loop:
    return Loop(
        board,
        outside,
        outside,  # type: ignore[arg-type]
        folder / "runs",
        outside.check,
        Place(public=False),
        clock=lambda: outside.now,
        say=lambda _: None,
    )


def run(board: Board, outside: Outside, folder: Path, rounds: int = 20_000) -> int:
    """Until every ticket has ended or waits for the owner. Returns how often afk died."""
    loop = loop_for(board, outside, folder)
    for _ in range(rounds):
        try:
            happened = loop.round()
        except Killed:
            loop = loop_for(board, outside, folder)
            loop.recover()
            continue
        if not happened:
            waits = [s.not_before for s in board.steps().values() if s.not_before > outside.now]
            if not waits:
                return outside.kills
            outside.now = min(waits)
    raise AssertionError("it never ends")


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    with Board.open(tmp_path / "b.db") as opened:
        yield opened


def test_a_ticket_goes_from_ready_to_done(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(1))
    run(board, outside, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert outside.merges == [n]
    assert board.steps() == {}


def test_a_wish_is_worked_out_and_built_but_an_idea_is_not(board: Board, tmp_path: Path) -> None:
    wish, idea = board.add(Ticket(0, "A wish"), "me"), board.add(Ticket(0, "An idea"), "me")
    board.move(wish, State.SHAPING, "me")
    outside = Outside(luck_of(1))
    run(board, outside, tmp_path)
    assert outside.merges == [wish]
    assert board.ticket(idea).state is State.IDEA
    assert [d.chosen for d in board.decisions()] == ["red"]


def test_a_ticket_too_hard_for_the_developers_goes_to_a_senior(
    board: Board, tmp_path: Path
) -> None:
    n = board.add(ticket(1, level=2), "me")
    outside, roles = Outside(luck_of(1)), []
    start = outside.start

    def noted(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        roles.append((task.role, task.level))
        return start(task, picked)

    outside.start = noted  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert outside.merges == [n]
    assert roles[0] == (Role.SENIOR_DEV, 2)


@pytest.mark.parametrize("state", [State.CANCELLED, State.PARKED])
def test_what_the_owner_drops_ends_with_its_agent(
    board: Board, tmp_path: Path, state: State
) -> None:
    n = board.add(ticket(1), "me")
    loop = loop_for(board, Outside(luck_of(1)), tmp_path)
    agent = subprocess.Popen(["sleep", "60"], start_new_session=True)
    answer: Future[Callable[[], None]] = Future()

    def start(_: Ticket, step: Step) -> bool:
        logs = tmp_path / "run"
        logs.mkdir()
        remember(agent.pid, logs)
        board.move(n, State.BUILDING, "afk")
        board.put_step(OpenStep(n, step.action, str(logs)))
        loop.running[n] = answer
        return True

    loop._go = start  # type: ignore[assignment]  # noqa: SLF001
    loop.round()
    board.move(n, state, "owner")
    loop.round()
    assert agent.wait(5) != 0
    answer.set_result(lambda: pytest.fail("its result counts no more"))
    loop.round()
    assert (board.steps(), loop.running, board.ticket(n).state) == ({}, {}, state)


def split(outside: Outside, first: dict[str, object]) -> list[str]:
    """The analyst answers `first` to the first wish and works out all later ones."""
    plain, prompts = outside.answer, []

    def answer(task: Task) -> dict[str, object]:
        if task.role is Role.ANALYST and "Turn this wish" in task.prompt:
            prompts.append(task.prompt)
            if len(prompts) == 1:
                return first
        return plain(task)

    outside.answer = answer  # type: ignore[method-assign]
    return prompts


def part(title: str, *after: int, criteria: Sequence[str] = ()) -> dict[str, object]:
    return {"title": title, "story": f"I want {title}", "after": after, "takes_over": criteria}


def test_the_brief_goes_to_those_who_decide_about_the_product(board: Board, tmp_path: Path) -> None:
    board.put_brief("Children use it.", "owner")
    board.move(board.add(Ticket(0, "A shop"), "me"), State.SHAPING, "me")
    outside = Outside(luck_of(1))
    seen: dict[Role, bool] = {}
    plain = outside.answer

    def answer(task: Task) -> dict[str, object]:
        seen[task.role] = "Children use it." in task.prompt
        return plain(task)

    outside.answer = answer  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert seen[Role.ANALYST]
    assert not seen[Role.REVIEWER]
    assert seen.get(Role.ARCHITECT, True)


def test_a_ticket_that_is_too_big_becomes_several(board: Board, tmp_path: Path) -> None:
    proof = Proof(Method.CI, "test_a")
    has = tuple(Criterion(f"AC{i}", f"It does {i}.", proof) for i in (1, 2))
    big = board.add(Ticket(0, "A shop", criteria=has, priority=Priority.P2), "me")
    waits = board.add(ticket(1, blocked_by=frozenset({big})), "me")
    board.move(big, State.SHAPING, "me")
    outside = Outside(luck_of(1))
    parts = [part("list", criteria=["AC1"]), part("cart", 1, criteria=["AC2"])]
    prompts = split(outside, {"why": "two weeks", "parts": parts})
    run(board, outside, tmp_path)
    [story] = [t for t in board.tickets().values() if t.part_of == big]
    one, two = [t for t in board.tickets().values() if t.part_of == story.number]
    assert outside.merges == [one.number, two.number, story.number, waits]
    assert (board.ticket(big).kind, board.ticket(big).state) == (Kind.EPIC, State.DONE)
    assert (two.blocked_by, two.priority) == (frozenset({one.number}), Priority.P2)
    assert "A whole feature is one ticket" in prompts[0]
    assert "A whole feature is one ticket" not in prompts[1]
    assert "A shop" in prompts[1]
    assert collect(board, 0).split == [(big, "A shop", [one.number, two.number], "two weeks")]
    assert collect(board, 0).milestones == []  # it has ended


def test_what_a_ticket_leaves_over_is_not_lost(board: Board, tmp_path: Path) -> None:
    wish = board.add(Ticket(0, "A list"), "me")
    board.move(wish, State.SHAPING, "me")
    outside = Outside(luck_of(1))
    shaped = {name: to_data(ticket(9))[name] for name in SHAPED}
    split(outside, shaped | {"left_over": ["Print it"]})
    run(board, outside, tmp_path)
    assert outside.merges == [wish]
    rest = board.ticket(2)
    assert (rest.title, rest.state, rest.discovered_from) == ("Print it", State.IDEA, wish)
    assert collect(board, 0).found == [(2, "Print it")]


@pytest.mark.parametrize(
    ("parts", "wrong"),
    [
        ([part("a", criteria=["AC1"])], "2 to 8 parts"),
        ([part("a"), part("b")], "no part takes over AC1"),
        ([part("a", 2, criteria=["AC1"]), part("b")], "can only come after"),
        ([part("a", criteria=["AC1"]), part("b", criteria=["AC1"])], "more than one part"),
        ([part("a", criteria=["AC1", "AC9"]), part("b")], "has no criterion AC9"),
    ],
)
def test_a_split_that_loses_something_is_refused(parts: list[object], wrong: str) -> None:
    with pytest.raises(BadAnswerError, match=wrong):
        read_shape(json.dumps({"parts": parts}), ["AC1"])


def test_invented_numbers_do_no_harm_where_there_were_no_criteria() -> None:
    parts = [part("a", criteria=["AC1"]), part("b", 1, criteria=["AC1"])]
    assert [p.criteria for p in read_shape(json.dumps({"parts": parts})).parts] == [(), ()]


def test_a_ticket_that_waits_for_something_is_left_alone(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1, waiting="for the new phone"), "me")
    outside = Outside(luck_of(1))
    run(board, outside, tmp_path)
    assert outside.merges == []
    assert loop_for(board, outside, tmp_path).why(n) == "waits: for the new phone"


def test_a_wish_that_cannot_be_worked_out_is_put_aside(board: Board, tmp_path: Path) -> None:
    wish = board.add(Ticket(0, "A wish"), "me")
    board.move(wish, State.SHAPING, "me")
    run(board, Outside(luck_of(1), trouble=1), tmp_path)
    assert board.ticket(wish).state is State.PARKED


def test_a_risky_merge_waits_for_the_owner_and_nothing_else_does(
    board: Board, tmp_path: Path
) -> None:
    risky, plain = board.add(ticket(1), "me"), board.add(ticket(2), "me")
    outside = Outside(luck_of(1), risky={risky})
    run(board, outside, tmp_path)
    assert outside.merges == [plain]
    (asked,) = board.decisions()
    assert (asked.ticket, asked.state) == (risky, "waiting")
    assert "cannot be undone" in asked.question


def test_more_important_and_blocking_tickets_go_first(board: Board, tmp_path: Path) -> None:
    low = board.add(ticket(1, priority=Priority.P2), "me")
    blocker = board.add(ticket(2, priority=Priority.P2), "me")
    high = board.add(ticket(3, priority=Priority.P1, blocked_by=frozenset({blocker})), "me")
    outside = Outside(luck_of(1))
    loop = loop_for(board, outside, tmp_path)
    assert [t.number for t, _ in loop.queue()] == [blocker, low]
    run(board, outside, tmp_path)
    assert outside.merges.index(blocker) < outside.merges.index(high)


def test_tickets_with_the_same_files_do_not_run_together(board: Board, tmp_path: Path) -> None:
    first = board.add(ticket(1), "me")
    second = board.add(ticket(2, files=("src/1.py",)), "me")
    loop = loop_for(board, Outside(luck_of(1)), tmp_path)
    board.move(first, State.BUILDING, "me")
    assert [(t.number, s.action) for t, s in loop.queue()] == [(first, Action.BUILD)]
    assert "same files" in loop.why(second)


@pytest.mark.parametrize(("seed", "count"), [(0, 200), (1, 40), (2, 40), (3, 40), (4, 40)])
def test_many_tickets_with_trouble_and_kills(
    board: Board, tmp_path: Path, seed: int, count: int
) -> None:
    luck = luck_of(seed)
    numbers: list[int] = []
    for i in range(1, count + 1):
        blockers = frozenset(luck.sample(numbers, 1)) if numbers and luck.random() < 0.2 else ()
        numbers.append(
            board.add(
                ticket(
                    i,
                    lane=luck.choice(list(Lane)),
                    priority=luck.choice([Priority.P1, Priority.P2]),
                    blocked_by=frozenset(blockers),
                ),
                "me",
            )
        )
    outside = Outside(luck, kill=0.02, trouble=0.2)
    kills = run(board, outside, tmp_path)
    assert kills > count / 10
    assert max(Counter(outside.merges).values()) == 1  # nothing is merged twice
    tickets = board.tickets()
    done = {n for n, t in tickets.items() if t.state is State.DONE}
    assert done == set(outside.merges)  # and nothing is forgotten
    assert len(done) > count / 3
    for n, t in tickets.items():
        ended = t.state in FINISHED | {State.PARKED}
        stuck_behind = any(tickets[b].state is not State.DONE for b in t.blocked_by)
        assert ended or stuck_behind, (n, t.state, loop_for(board, outside, tmp_path).why(n))


def test_a_review_waits_for_a_strong_reviewer_and_other_work_goes_on(
    board: Board, tmp_path: Path
) -> None:
    numbers = [board.add(ticket(n), "me") for n in (1, 2)]
    outside, start = Outside(luck_of(1)), Outside.start
    back, built = 6 * 3600.0, list[float]()

    def limited(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        if task.role is Role.REVIEWER and outside.now < back:
            raise Nobody("sonnet: week limit: 100 % used")
        if task.role is Role.DEV:
            built.append(outside.now)
        return start(outside, task, picked)

    outside.start = limited  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert outside.merges == numbers
    assert max(built) < 3600  # nobody waited with building
    assert outside.now > back


def test_a_new_loop_takes_over_the_agent_and_its_checkout(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(1))
    logs = tmp_path / "runs" / "1-build-abc"
    logs.mkdir(parents=True)
    (logs / "agent.json").write_text("{}", encoding="utf-8")
    (logs / "ended").write_text("0", encoding="utf-8")
    board.move(n, State.BUILDING, "afk")
    board.put_step(OpenStep(n, "build", str(logs)))
    touched, folders, start = list[int](), list[Path | None](), outside.start

    def noted(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        folders.append(task.logs)
        return start(task, picked)

    def touch(n: int, *, keep_conflict: bool = False) -> str:  # noqa: ARG001
        touched.append(n)
        return ""

    outside.start = noted  # type: ignore[method-assign]
    bring, outside.bring_up_to_date = outside.bring_up_to_date, touch  # type: ignore[method-assign]
    loop = loop_for(board, outside, tmp_path)
    loop.recover()
    assert (folders, touched) == ([logs], [])
    assert add_up(board.history(n)).commit == "1:1"
    outside.bring_up_to_date = bring  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert outside.merges == [n]


def test_an_agent_whose_step_is_no_longer_wanted_is_ended(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    logs = tmp_path / "run"
    logs.mkdir()
    agent = subprocess.Popen(["sleep", "60"], start_new_session=True)
    remember(agent.pid, logs)
    (logs / "agent.json").write_text("{}", encoding="utf-8")
    board.put_step(OpenStep(n, "review", str(logs)))  # but nothing is built yet
    loop_for(board, Outside(luck_of(1)), tmp_path).recover()
    assert agent.wait(5) != 0
    assert board.steps()[n].logs == ""


def test_a_second_review_gets_only_the_repair(board: Board, tmp_path: Path) -> None:
    n = board.add(ticket(1), "me")
    outside = Outside(luck_of(1))
    prompts: list[str] = []
    plain = outside.answer

    def answer(task: Task) -> dict[str, object]:
        said = plain(task)
        if task.role is Role.REVIEWER:
            prompts.append(task.prompt)
            state = "open" if len(prompts) == 1 else "resolved"
            said["findings"] = [
                {"cause": "C1", "state": state, "blocking": True, "where": "a:1", "text": "wrong"}
            ]
            said["criteria"] = [{"id": "AC1", "status": "pass", "evidence": "test_one"}]
        return said

    outside.answer = answer  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert board.ticket(n).state is State.DONE
    assert ["## The repair" in p for p in prompts] == [False, True]
    assert "C1: wrong (a:1)" in prompts[1]
    assert "AC1: pass, test_one" in prompts[1]


def test_a_whole_feature_is_one_ticket() -> None:
    whole = prompts.shape("T", "", {}, 3, may_split=True)
    assert "A whole feature is one ticket" in whole
    assert '"L" for one whole feature' in whole
    assert "One developer builds the whole ticket in one session" in " ".join(whole.split())
    assert "A whole feature is" not in prompts.shape("T", "", {}, 3, may_split=False)


def test_those_who_write_get_the_rules_for_good_code() -> None:
    rule = "No test may depend on today's date."
    assert rule in prompts.build("T", left_over=False)
    assert rule in prompts.repair("T", "why", [], "", conflict=False)
    assert rule not in prompts.review("T", "diff", "", [])


def test_a_ticket_names_the_test_of_each_criterion() -> None:
    proven = Criterion("AC1", "adds", Proof(Method.CI, "test_adds"))
    shown = Criterion("AC2", "says so", Proof(Method.DIFF))
    text = prompts.ticket_text(Ticket(1, "t", criteria=(proven, shown)), "SHOP-1")
    assert "- AC1: adds [test: test_adds]" in text
    assert "- AC2: says so\n" in text + "\n"


def test_the_work_of_a_run_that_broke_a_rule_is_not_taken(board: Board, tmp_path: Path) -> None:
    board.add(ticket(1), "me")
    outside = Outside(luck_of(0))
    first, prompts_seen = outside.start, list[str]()

    def start(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        done = first(task, picked)
        if task.role in {Role.DEV, Role.SENIOR_DEV}:
            prompts_seen.append(task.prompt)
            if len(prompts_seen) == 1:
                done = replace(done, logs=tmp_path / "bad")
                done.logs.mkdir()
                used = {"type": "tool_use", "name": "Bash", "input": {"command": "sudo make"}}
                event = {"type": "assistant", "message": {"content": [used]}}
                (done.logs / "events.jsonl").write_text(json.dumps(event), encoding="utf-8")
        return done

    outside.start = start  # type: ignore[method-assign]
    # Nothing new on the base branch, so no commit is there before the first run.
    outside.bring_up_to_date = lambda *_, **__: ""  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert board.ticket(1).state is State.DONE
    (why,) = [e.why for e in board.events(1) if e.what == "failed"]
    assert "asks for more rights: sudo make" in why
    assert "asks for more rights" in prompts_seen[1]


def test_what_a_writer_did_not_get_reaches_the_review(board: Board, tmp_path: Path) -> None:
    board.add(ticket(1), "me")
    outside, seen = Outside(luck_of(0)), list[str]()
    usual = outside.start

    def start(task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        done = usual(task, picked)
        if task.role is Role.REVIEWER:
            seen.append(task.prompt)
            return done
        said = {"can_be_undone": "yes", "refused": ["the licence key is missing"]}
        return replace(done, reply=replace(done.reply, text=json.dumps(said)))

    outside.start = start  # type: ignore[method-assign]
    run(board, outside, tmp_path)
    assert "the licence key is missing" in seen[0]
    assert [e.why for e in board.events(1) if e.what == "lacks"] == ["the licence key is missing"]
