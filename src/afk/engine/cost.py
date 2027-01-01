"""What the work has cost in tokens, money and shares of the plans, from the runs on the board."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import pairwise

from afk.board.store import HISTORY, Board, Entry
from afk.domain.lifecycle import Role, State
from afk.engine.crew import Done

RAN = "ran"
WASTED = "wasted"  # a run whose result could not be used

KINDS = {
    Role.ANALYST: "planning",
    Role.DEV: "building",
    Role.SENIOR_DEV: "building",
    Role.REVIEWER: "reviewing",
    Role.ARCHITECT: "judging the design",
    Role.QA: "trying it",
}


@dataclass
class Sum:
    runs: int = 0
    read: int = 0  # cached tokens included
    cached: int = 0
    unknown: int = 0  # runs that do not say how much was cached
    written: int = 0
    seconds: float = 0
    dollars: float = 0  # list price, as if there were no plan
    unpriced: int = 0  # runs without a known price
    largest: int = 0  # tokens read by the largest request of all runs
    requests: int = 0
    shortened: int = 0  # how often a conversation got too long and was summed up
    plans: dict[str, float] = field(default_factory=dict)  # "provider limit" -> percent points

    def add(self, detail: dict[str, object], plans: Mapping[str, float] | None = None) -> None:
        tokens = detail.get("tokens")
        read, written = tokens if isinstance(tokens, list) else (0, 0)
        cached, seconds = detail.get("cached"), detail.get("seconds")
        self.runs += 1
        self.read += read
        self.written += written
        self.cached += cached if isinstance(cached, int) else 0
        self.unknown += not isinstance(cached, int)
        self.seconds += seconds if isinstance(seconds, int | float) else 0
        price = detail.get("price")
        self.dollars += price if isinstance(price, int | float) else 0
        self.unpriced += not isinstance(price, int | float)
        largest, requests = detail.get("largest"), detail.get("requests")
        self.largest = max(self.largest, largest if isinstance(largest, int) else 0)
        self.requests += requests if isinstance(requests, int) else 0
        shortened = detail.get("shortened")
        self.shortened += len(shortened) if isinstance(shortened, list | tuple) else 0
        for name, points in (plans or {}).items():
            self.plans[name] = self.plans.get(name, 0) + points


@dataclass
class Built:
    """The finished tickets that one agent began to build, with all that was done for them."""

    tickets: int = 0
    at_once: int = 0  # of them, never repaired
    all: Sum = field(default_factory=Sum)
    judged: Sum = field(default_factory=Sum)  # reviews and the architect, a part of `all`


@dataclass
class Cost:
    finished: int
    all: Sum = field(default_factory=Sum)
    kinds: dict[str, Sum] = field(default_factory=dict)
    agents: dict[str, Sum] = field(default_factory=dict)
    tickets: dict[int, Sum] = field(default_factory=dict)
    builders: dict[str, Built] = field(default_factory=dict)
    designs: int = 0  # approved changes that the architect judged
    refused: int = 0  # of them, how often something was found that the reviewer had not seen


def used(role: Role, done: Done) -> dict[str, object]:
    reply = done.reply
    return {
        "role": role.value,
        "agent": vars(done.agent),
        "tokens": [reply.input_tokens, reply.output_tokens],
        "cached": reply.cached_tokens,
        "seconds": round(done.seconds),
        "price": reply.price,
        "requests": len(reply.each) or None,
        "largest": max((r.read for r in reply.each), default=None),
        # Each one: found in the cache, stored for 5 minutes, stored for an hour, not cached.
        "each": [[r.cached, r.stored, r.stored_long, r.fresh] for r in reply.each],
        "shortened": reply.shortened,
        "begun": done.begun,
        "limits": {
            name: [*used, *done.after[name]]
            for name, used in done.before.items()
            if name in done.after
        },
        "prompt": done.prompt,
        "logs": str(done.logs),
        "skills": list(done.skills),
    }


def cost_of(board: Board, since: str = "") -> Cost:
    """`since`: a time as the board writes it. What was spent on tickets still open counts too."""
    built: set[int] = set()
    ended = {
        e.ticket
        for e in board.noted("moved")
        if e.at >= since and _state(e) == State.DONE
    }  # fmt: skip
    out = Cost(len(ended))
    runs = list(board.noted(RAN, WASTED))
    plans = shares(runs)
    _by_builder(out, runs, ended, plans)
    for e in board.noted(HISTORY):
        event = e.detail.get("event")
        if e.at >= since and isinstance(event, dict) and event.get("type") == "ArchitectReviewed":
            out.designs += 1
            out.refused += not event["approved"]
    for e in runs:
        role = Role(str(e.detail["role"]))
        kind = KINDS[role]
        if kind == "building":
            kind = "repairing" if e.detail.get("repair", e.ticket in built) else kind
            if e.what == RAN:
                built.add(e.ticket)
        if e.what == WASTED:
            kind = "without a result"
        if e.at < since:
            continue
        sums = (
            out.all, out.kinds.setdefault(kind, Sum()), out.agents.setdefault(e.who, Sum()),
            out.tickets.setdefault(e.ticket, Sum()),
        )  # fmt: skip
        for total in sums:
            total.add(e.detail, plans.get(e.number, {}))
    return out


def _by_builder(
    out: Cost, runs: Iterable[Entry], ended: set[int], plans: Mapping[int, Mapping[str, float]]
) -> None:
    """All runs of a finished ticket count for whoever built it first, also those before `since`."""
    of = defaultdict[int, list[Entry]](list)
    for e in runs:
        if e.ticket in ended:
            of[e.ticket].append(e)
    for entries in of.values():
        writing = [e for e in entries if KINDS[Role(str(e.detail["role"]))] == "building"]
        if not writing:
            continue
        built = out.builders.setdefault(writing[0].who, Built())
        built.tickets += 1
        built.at_once += not any(e.detail.get("repair", i > 0) for i, e in enumerate(writing))
        for e in entries:
            built.all.add(e.detail, plans.get(e.number, {}))
            if e.detail["role"] in {Role.REVIEWER.value, Role.ARCHITECT.value}:
                built.judged.add(e.detail, plans.get(e.number, {}))


NEW_START = 600.0  # seconds; a limit that starts again so much later is the next one


def shares(runs: Iterable[Entry]) -> dict[int, dict[str, float]]:
    """How many percent points of each limit every run has used, by the number of its entry.

    A plan only says how much all have used together. So what was added between two readings is
    divided among the runs that were going on, by their price for each second. What the owner or
    another project uses at the same time cannot be told apart and counts too.
    """
    readings = defaultdict[str, list[tuple[float, float, float | None]]](list)
    going = defaultdict[str, list[tuple[float, float, float, int]]](list)
    for e in runs:
        begun, seconds, limits = (e.detail.get(k) for k in ("begun", "seconds", "limits"))
        agent, price = e.detail.get("agent"), e.detail.get("price")
        if not (begun and isinstance(limits, dict) and isinstance(agent, dict)):
            continue
        start = float(begun)  # type: ignore[arg-type]
        end = start + float(seconds or 0)  # type: ignore[arg-type]
        weight = float(price or 0) / max(1.0, end - start)  # type: ignore[arg-type]
        for name, (used, resets, used_then, resets_then) in limits.items():
            plan = f"{agent['provider']} {name}"
            readings[plan] += [(start, used, resets), (end, used_then, resets_then)]
            going[plan].append((start, end, weight, e.number))
    out = defaultdict[int, dict[str, float]](dict)
    for plan, read in readings.items():
        read.sort(key=lambda r: r[0])
        for (at, used, resets), (then, used_then, resets_then) in pairwise(read):
            again = (
                used_then < used or (resets_then or 0) > (resets or resets_then or 0) + NEW_START
            )
            points = used_then if again else used_then - used
            active = [(w, n) for a, b, w, n in going[plan] if a <= at and b >= then]
            if not points or not active:
                continue
            total = sum(w for w, _ in active)
            for weight, n in active:
                part = weight / total if total else 1 / len(active)
                out[n][plan] = out[n].get(plan, 0) + points * part
    return dict(out)


def _state(entry: Entry) -> object:
    state = entry.detail.get("state")
    return state[-1] if isinstance(state, list) else None


def cost_words(cost: Cost, name: Callable[[int], str]) -> str:
    if not cost.all.runs:
        return "no runs yet"
    each = f", {short(cost.all.read // cost.finished)} read for each" if cost.finished else ""
    lines = [f"{cost.finished} tickets finished{each}", "", _row("", None)]
    dear = sorted(cost.tickets.items(), key=lambda x: -x[1].read)[:5]
    for rows in (
        [("all", cost.all)],
        sorted(cost.kinds.items(), key=lambda x: -x[1].read),
        sorted(cost.agents.items(), key=lambda x: -x[1].read),
        [(name(n), s) for n, s in dear],
    ):
        lines += [*(_row(what, s) for what, s in rows), ""]
    if cost.designs:
        lines += [
            f"The architect judged {cost.designs} approved changes and refused {cost.refused}.", ""
        ]  # fmt: skip
    lines += _builders(cost) + _plans(cost)
    return "\n".join(lines).rstrip() + _NOTE


_NOTE = """

Prices are list prices, to compare; with a plan nobody pays them. + means that some runs have none.
"largest" is the biggest single request, "summed" how often a conversation got too long and was
summed up; `--requests` lists every request. Limits are read before and after each run, so what you
use yourself at the same time counts too."""


def _builders(cost: Cost) -> list[str]:
    if not cost.builders:
        return []
    head = f"{'':<20}{'tickets':>8}{'price':>9}{'judging':>9}{'runs':>6}{'unrepaired':>12}"
    lines = ["For each finished ticket, by who built it first:", head]
    for who, b in sorted(cost.builders.items(), key=lambda x: -x[1].tickets):
        lines.append(
            f"{who:<20}{b.tickets:>8}{_dollars(b.all, b.tickets):>9}"
            f"{_dollars(b.judged, b.tickets):>9}{b.all.runs / b.tickets:>6.1f}"
            f"{f'{100 * b.at_once // b.tickets} %':>12}"
        )
        lines += [
            f"  {plan} limit: {points / b.tickets:.1f} %"
            for plan, points in sorted(b.all.plans.items())
        ]
    return [*lines, ""]


def _plans(cost: Cost) -> list[str]:
    found = [
        f"{who:<20}{plan}: {points:.1f} %"
        for who, s in sorted(cost.agents.items())
        for plan, points in sorted(s.plans.items())
    ]
    return ["Used of the limits, 100 % is one whole limit:", *found, ""] if found else []


def _dollars(s: Sum, among: int = 1) -> str:
    if s.unpriced == s.runs:
        return "?" if s.runs else "-"
    return f"${s.dollars / among:.2f}{'+' if s.unpriced else ''}"


def _row(what: str, s: Sum | None) -> str:
    if s is None:
        return (
            f"{'':<20}{'runs':>6}{'read':>9}{'cached':>9}{'written':>9}{'hours':>8}"
            f"{'price':>10}{'largest':>9}{'requests':>10}{'summed':>8}"
        )
    # A part of the runs says nothing about all of them.
    cached = "?" if s.unknown or not s.read else f"{100 * s.cached // s.read} %"
    return (
        f"{what:<20}{s.runs:>6}{short(s.read):>9}{cached:>9}{short(s.written):>9}"
        f"{s.seconds / 3600:>8.1f}{_dollars(s):>10}"
        f"{short(s.largest) if s.largest else '?':>9}{s.requests or '?':>10}"
        f"{s.shortened if s.requests else '?':>8}"
    )


HEAD = "at,ticket,role,agent,request,size,breakpoint,cached,stored_5m,stored_1h,not_cached"


def requests_of(board: Board, since: str = "") -> list[dict[str, object]]:
    """Every request that a tool has listed, with its size and where its cache breakpoint was."""
    out = []
    for e in board.noted(RAN, WASTED):
        each = e.detail.get("each")
        if e.at < since or not isinstance(each, list):
            continue
        for i, (cached, stored, long, fresh) in enumerate(each, 1):
            until = cached + stored + long
            sizes = (until + fresh, until, cached, stored, long, fresh)
            values = (e.at, e.ticket, e.detail["role"], e.who, i, *sizes)
            out.append(dict(zip(HEAD.split(","), values, strict=True)))
    return out


def requests_words(found: Iterable[Mapping[str, object]]) -> str:
    return "\n".join([HEAD, *(",".join(map(str, r.values())) for r in found)])


def short(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f} M"
    return f"{tokens / 1000:.0f} k" if tokens >= 1000 else str(tokens)
