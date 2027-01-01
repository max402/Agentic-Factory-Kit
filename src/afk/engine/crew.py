"""Finds an agent for a role and runs it."""

import json
import shutil
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from afk.config.machine import Machine, Provider, machine_file, state_folder
from afk.config.project import ConfigError, Project
from afk.config.skills import (
    COMMITTED,
    LONGEST,
    LONGEST_ALL,
    PAGE,
    Skill,
    SkillError,
    private_files,
    skill,
)
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate, Offer, able, independent, ranked, reviewers
from afk.engine import prompts
from afk.engine.meter import Meter, Reading
from afk.machine.processes import AGENT, end_left_over, goes_on
from afk.machine.slots import NO_LIMIT, slot_file
from afk.providers.box import Gap
from afk.providers.catalog import tool_of
from afk.providers.prices import priced
from afk.providers.tool import (
    Job,
    Outcome,
    Reply,
    ToolError,
    environment,
    gaps,
    go_on,
    program,
    run,
    served,
)
from afk.workspace.git import GitError, Workspace

WRITES = {Role.DEV, Role.SENIOR_DEV}
MOST_SUMMARIES = 3  # of one conversation, before somebody else goes on with the work
TASK = "task.md"  # the whole prompt, for a writer whose conversation was summed up
RULES = "AGENTS.md"  # in the project's root
LONGEST_RULES = 32_000  # characters, because every run reads them
COMMANDS = WRITES | {Role.QA}  # may run programs in the checkout; all others only read


# Name of a limit -> percent used, and when it starts again.
Used = Mapping[str, Sequence[float | None]]


class Nobody(RuntimeError):
    """No agent of the pool may or can start now."""


@dataclass(frozen=True)
class Task:
    role: Role
    prompt: str
    folder: Path
    level: int = 1
    authors: tuple[Candidate, ...] = ()  # for a review: who wrote the change
    logs: Path | None = None  # a new folder for this run
    # What only the agent that gets it has to know. It stands after the prompt.
    more: Callable[[Candidate], str] = lambda _: ""


@dataclass(frozen=True)
class Done:
    agent: Candidate
    reply: Reply
    logs: Path
    seconds: float = 0
    prompt: int = 0  # characters that afk gave it; what it read by itself comes on top
    begun: float = 0  # seconds since 1970; 0: not known
    before: Used = field(default_factory=dict)  # the plan at its start
    after: Used = field(default_factory=dict)  # and at its end
    skills: tuple[str, ...] = ()  # each with its version


@dataclass
class Crew:
    project: Project
    machine: Machine
    env: Mapping[str, str]
    clock: Callable[[], float] = time.time
    state: Path = field(init=False)
    meter: Meter = field(init=False)

    def __post_init__(self) -> None:
        self.state = state_folder(self.env)
        self.meter = Meter(self.state / "usage", self.env, self.clock)

    def fit(
        self, role: Role, level: int = 1, authors: Collection[Candidate] = ()
    ) -> list[Candidate]:
        pool = able(self.project.roles.get(role, ()), level)
        if role in COMMANDS:
            pool = [c for c in pool if self._can_write(c)]
        return reviewers(pool, authors) if authors else pool

    def _can_write(self, agent: Candidate) -> bool:
        return not self.machine.sandbox or tool_of(self.provider(agent)).can_write

    def provider(self, agent: Candidate) -> Provider:
        return self.machine.provider(agent.provider)

    def readings(self, agents: Collection[Candidate]) -> dict[str, Reading]:
        """By the providers' names. Asks them all at the same time."""
        providers = {a.provider: self.provider(a) for a in agents}
        with ThreadPoolExecutor(max_workers=max(1, len(providers))) as threads:
            return dict(
                zip(providers, threads.map(self.meter.read, providers.values()), strict=True)
            )

    def offers(self, agents: Collection[Candidate]) -> dict[str, Offer]:
        readings, now = self.readings(agents), self.clock()
        return {a.name: readings[a.provider].offer(self.provider(a), a.model, now) for a in agents}

    def start(self, task: Task, picked: Callable[[], None] = lambda: None) -> Done:
        """Runs the agent with the most to spare. Nobody: the message says what each waits for."""
        agents = self.fit(task.role, task.level, task.authors)
        if not agents:
            raise Nobody(self._why_nobody(task))
        if going := self._going(task, agents):
            picked()
            return self._go_on(*going, task)
        rules = self._rules(task.folder)
        skills = self._skills(task.role, task.folder)
        offers = self.offers(agents)
        why = {n: o.blocked for n, o in offers.items() if o.blocked}
        for agent in ranked(agents, offers):
            provider = self.provider(agent)
            with slot_file(self.state / "slots", provider.name, provider.slots) as held:
                if held is None:
                    why[agent.name] = "all slots are taken"
                    continue
                job = self._job(agent, task, rules, skills)
                if through := self._gaps_of(provider, job):
                    why[agent.name] = _open_box(through)
                    continue
                picked()  # it has its place, so whoever comes next may look for one
                slot = None if held == NO_LIMIT else held
                return self._run(agent, provider, job, slot, skills)
        raise Nobody("; ".join(f"{name}: {reason}" for name, reason in why.items()))

    def _why_nobody(self, task: Task) -> str:
        if not self.project.roles.get(task.role):
            return f"no agent has the role {task.role}"
        if task.authors:
            return "no agent has the role reviewer"
        return f"no agent with the role {task.role} has level {task.level}"

    def _rules(self, folder: Path) -> str:
        """What the prompt says about the project's AGENTS.md. Nobody: it cannot be given whole."""
        base = self.project.base
        try:
            text = Workspace(folder, folder, base).on_base(RULES)
        except GitError as error:
            raise Nobody(str(error)) from None
        if len(text) > LONGEST_RULES:
            raise Nobody(
                f"{RULES} on {base} has {len(text)} characters, and an agent gets at most"
                f" {LONGEST_RULES}; shorten it there"
            )
        return prompts.project_rules(text, base)

    def instruction_problems(self, folder: Path) -> list[str]:
        """What is wrong with the project's rules and skills. Nobody could start with it."""
        found = []
        try:
            self._rules(folder)
        except Nobody as error:
            found.append(str(error))
        for role in self.project.skills:
            try:
                self._skills(role, folder)
            except Nobody as error:
                found.append(str(error))
        assigned = {name for names in self.project.skills.values() for name in names}
        if unused := sorted(self.project.listed_only - assigned):
            found.append(f"skills.listed_only: no role has {', '.join(unused)}")
        return list(dict.fromkeys(found))

    def _skills(self, role: Role, folder: Path) -> tuple[Skill, ...]:
        """The skills of a role. Nobody: one is missing, broken or too long."""
        found, wrong, length = [], [], 0
        for name in self.project.skills.get(role, ()):
            try:
                one = self._find_skill(name, folder)
                if name not in self.project.listed_only:
                    length += len(one.body)
                    if len(one.body) > LONGEST:
                        wrong.append(
                            f"skill {name} has {len(one.body)} characters, and at most {LONGEST}"
                            " are given in full; shorten it or add it to skills.listed_only"
                        )
                found.append(one)
            except (SkillError, GitError) as error:
                wrong.append(str(error))
        if length > LONGEST_ALL:
            wrong.append(
                f"the skills of {role} have {length} characters together, and at most"
                f" {LONGEST_ALL} are given in full; add some to skills.listed_only"
            )
        if wrong:
            raise Nobody("; ".join(wrong))
        return tuple(found)

    def _find_skill(self, name: str, folder: Path) -> Skill:
        own = self.project.private_skills
        if own and (private := private_files(own / name)) is not None:
            return skill(name, private, private=True)
        base = self.project.base
        files = Workspace(folder, folder, base).folder_on_base(f"{COMMITTED}/{name}")
        if not files:
            raise SkillError(
                f"skill {name} is missing: neither .afk/skills/{name} nor"
                f" {COMMITTED}/{name} on {base}"
            )
        return skill(name, files)

    def _skill_folder(self, logs: Path) -> Path:
        # A folder of this run alone, which no box closes and which is outside every checkout.
        return Path(self.env["HOME"]).resolve() / ".afk" / "run-skills" / logs.name

    def _job(
        self,
        agent: Candidate,
        task: Task,
        rules: str = "",
        skills: Sequence[Skill] = (),
    ) -> Job:
        moment = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        name = f"{moment}-{task.role}-{uuid.uuid4().hex[:6]}"
        logs = task.logs or self.state / "runs" / name
        folder, writes = task.folder.resolve(), task.role in COMMANDS
        private = (*self.machine.private(), str(self.state), str(machine_file(self.env).parent))
        prompt = task.prompt + task.more(agent) + rules
        if note := self.project.notes.get(task.role):
            prompt = f"{prompt}\n\nThe owner's rules for you in this project:\n{note}"
        copies = self._skill_folder(logs)
        listed = [s for s in skills if s.name in self.project.listed_only]
        full = [s for s in skills if s not in listed]
        system = prompts.skills(
            [(s.name, s.body, str(copies / s.name) if len(s.files) > 1 else "") for s in full],
            [(s.name, s.description, str(copies / s.name / PAGE)) for s in listed],
        )
        if task.role in WRITES:  # a summary of the conversation loses what the ticket says exactly
            system = "\n\n".join(filter(None, (system, prompts.read_again(copies / TASK))))
        files = listed or any(len(s.files) > 1 for s in full)
        reads = copies if files or task.role in WRITES else None
        job = Job(
            prompt, agent.model, folder, logs, agent.effort, writes, private,
            system=system, reads=reads,
            internet=writes and self.machine.internet, free=not self.machine.sandbox,
        )  # fmt: skip
        return replace(job, summaries=MOST_SUMMARIES) if task.role in WRITES else job

    def _going(self, task: Task, agents: Collection[Candidate]) -> tuple[Candidate, float] | None:
        """Who does this already since before afk restarted, and the time of the start.

        Whoever may not do it any more is ended.
        """
        if not task.logs or not goes_on(task.logs):
            return None
        try:
            found = json.loads((task.logs / AGENT).read_text(encoding="utf-8"))
            agent, begun = Candidate(**found["agent"]), float(found["begun"])
        except (OSError, ValueError, TypeError, KeyError):
            agent, begun = None, 0.0
        if agent in agents and agent:
            return agent, begun
        end_left_over(task.logs)
        return None

    def _go_on(self, agent: Candidate, begun: float, task: Task) -> Done:
        provider, job = self.provider(agent), self._job(agent, task)
        used_up, since = self.meter.watch(provider, agent.model), max(0.0, self.clock() - begun)
        reply = go_on(tool_of(provider), job, since, used_up)
        return self._done(agent, provider, job, reply, begun)

    def _run(
        self,
        agent: Candidate,
        provider: Provider,
        job: Job,
        slot: int | None,
        skills: Sequence[Skill],
    ) -> Done:
        used_up = self.meter.watch(provider, agent.model)
        job.logs.mkdir(parents=True, exist_ok=True)
        begun = self.clock()
        about = {"agent": vars(agent), "begun": begun, "used": self._used(provider, agent.model)}
        about["skills"] = [self._version(s) for s in skills]
        if job.reads:
            _lay_out(job.reads, skills)
            (job.reads / TASK).write_text(job.prompt, encoding="utf-8")
        (job.logs / AGENT).write_text(json.dumps(about), encoding="utf-8")
        reply = run(tool_of(provider), provider, job, self.env, used_up, slot)
        return self._done(agent, provider, job, reply, begun)

    def _done(
        self, agent: Candidate, provider: Provider, job: Job, reply: Reply, begun: float
    ) -> Done:
        ended = self.clock()
        after = self._used(provider, agent.model)
        if reply.outcome is Outcome.LIMIT and not provider.url and not reply.by_afk:
            self.meter.limit_met(provider, reply.resets_at, agent.model)
        try:
            about = json.loads((job.logs / AGENT).read_text(encoding="utf-8"))
            before, given = about.get("used") or {}, tuple(about.get("skills") or ())
        except (OSError, ValueError, AttributeError):
            before, given = {}, ()
        shutil.rmtree(self._skill_folder(job.logs), ignore_errors=True)
        reply = priced(reply, provider, agent.model)
        length = len(job.system) + len(job.prompt)
        return Done(agent, reply, job.logs, ended - begun, length, begun, before, after, given)

    def _version(self, one: Skill) -> str:
        marks = ", private" * one.private + ", listed" * (one.name in self.project.listed_only)
        return f"{one.name} {one.version}{marks}"

    def _used(self, provider: Provider, model: str) -> Used:
        """How much of the plan is used now, by all who use it."""
        windows = self.meter.read(provider).windows
        return {w.name: (w.used, w.resets_at) for w in windows if w.model.lower() in model.lower()}

    def _gaps_of(self, provider: Provider, job: Job) -> dict[Gap, list[str]]:
        """Tried before every start, because an update of a tool can open its box."""
        try:
            found = gaps(tool_of(provider), provider, job, self.env)
        except (ToolError, ConfigError) as error:
            return {gap: [str(error)] for gap in Gap}
        return {gap: what for gap, what in found.items() if gap not in self.machine.accepted_gaps}

    def open_boxes(self, folder: Path) -> list[str]:
        """What the agents of each role could get at beyond the accepted gaps."""
        found = []
        for role, pool in self.project.roles.items():
            for agent in pool:
                task = Task(role, "", folder)
                for gap, what in self._gaps_of(
                    self.provider(agent), self._job(agent, task)
                ).items():
                    found.append(f"{agent.name} as {role}: {gap} is open: {', '.join(what[:3])}")
        return found

    # ------------------------------------------------------------------------- checks

    def problems(self) -> list[str]:
        """Everything that would keep an agent from working, without starting one."""
        agents = list(self.project.agents.values())
        providers = {a.provider: self.provider(a) for a in agents}
        with ThreadPoolExecutor(max_workers=max(1, len(providers))) as threads:
            offered = dict(
                zip(providers, threads.map(self._offered, providers.values()), strict=True)
            )
        found = [f"{name}: {got}" for name, got in offered.items() if isinstance(got, str)]
        for agent in agents:
            models = offered[agent.provider]
            if not isinstance(models, str):
                found += self._wrong_model(agent, models)
        used = {a.name for pool in self.project.roles.values() for a in pool}
        found += [f"{a.name} has no role" for a in agents if a.name not in used]
        for role in sorted(COMMANDS):
            found += [
                f"{a.name}: {a.provider} may not write code, so it cannot be a {role}"
                for a in self.project.roles.get(role, ())
                if not isinstance(offered[a.provider], str) and not self._can_write(a)
            ]
        if wrong := self.machine.accepted_gaps - set(Gap):
            found.append(f"accepted_gaps: there is no {', '.join(sorted(wrong))}")
        return found + self._gaps()

    def _offered(self, provider: Provider) -> dict[str, tuple[str, ...]] | str:
        try:
            tool = tool_of(provider)
            env = environment(tool, provider, self.env)
            program(tool, env)
            if provider.url:
                return {name: model.efforts for name, model in served(provider).items()}
            models = tool.models(env)
        except (ToolError, ConfigError) as error:
            return str(error)
        unknown = self.meter.read(provider).unknown
        return f"its usage cannot be read: {unknown}" if unknown else models

    def _wrong_model(self, agent: Candidate, models: Mapping[str, Sequence[str]]) -> list[str]:
        name = f"{agent.name}: {agent.provider}"
        if models and agent.model not in models:
            return [f"{name} does not offer {agent.model}; it has {', '.join(models)}"]
        efforts = models.get(agent.model) or tool_of(self.provider(agent)).efforts
        if agent.effort and agent.effort not in efforts:
            return [f"{name} knows no effort {agent.effort}; it has {', '.join(efforts)}"]
        return []

    def _gaps(self) -> list[str]:
        roles = self.project.roles
        waits = {
            Role.ANALYST: "nobody shapes tickets",
            Role.ARCHITECT: "changes that need one wait",
            Role.DEV: "nothing is built",
            Role.SENIOR_DEV: "a ticket that gets stuck gets no second try",
            Role.REVIEWER: "every change waits for a review",
            Role.QA: "proofs by QA wait",
        }
        found = [
            f"no agent has the role {r}: {what}" for r, what in waits.items() if not roles.get(r)
        ]
        pool = roles.get(Role.REVIEWER, ())
        for author in dict.fromkeys(a for r in sorted(WRITES) for a in roles.get(r, ())):
            fitting = reviewers(pool, [author])
            names = ", ".join(c.name for c in fitting)
            if pool and not independent(fitting[0], [author]):
                found.append(f"nobody is independent of {author.name}, so {names} would review it")
            elif pool and fitting[0].level == author.level:
                found.append(f"no stronger agent reviews {author.name}, only {names} of its level")
        return found


def _lay_out(folder: Path, skills: Sequence[Skill]) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for one in skills:
        for name, text in one.files.items():
            path = folder / one.name / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{text}\n", encoding="utf-8")


def _open_box(through: Mapping[Gap, Sequence[str]]) -> str:
    reasons = {what for found in through.values() for what in found}
    if set(through) == set(Gap) and len(reasons) == 1:  # it could not be tried at all
        return f"its box could not be tried: {reasons.pop()}"
    return "its box is not closed, see afk doctor: " + ", ".join(through)
