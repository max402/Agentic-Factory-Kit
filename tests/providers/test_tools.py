"""How each tool starts, answers and shows its usage. The answers are shortened real ones."""

import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.providers import tool as tools
from afk.providers.catalog import TOOLS, tool_of
from afk.providers.prices import priced
from afk.providers.tool import (
    Job,
    Outcome,
    Reply,
    Request,
    ToolError,
    environment,
    gaps,
    run,
    served,
)
from tests.fakes import install, model_server

NOW = datetime(2026, 12, 24, 0, 30, tzinfo=UTC).timestamp()
DAY = 86400


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(tools, "PLACES", ())
    (tmp_path / "home").mkdir()
    return {
        "HOME": str(tmp_path / "home"),
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "GH_TOKEN": "made-up",
        "SSH_AUTH_SOCK": "/made/up",
        "ANTHROPIC_API_KEY": "made-up",
        "XAI_API_KEY": "made-up",
        "GROK_HOME": "/made/up",
    }


def a_job(tmp_path: Path, **changes: Any) -> Job:  # noqa: ANN401
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    return replace(Job("Hi", "m", folder, tmp_path / "l"), **changes)


def seen(job: Job) -> dict[str, Any]:
    first = (job.logs / "events.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return dict(json.loads(first)["seen"])


GOOD: dict[str, list[dict[str, Any]]] = {
    "claude": [
        {
            "type": "result",
            "is_error": False,
            "result": "done",
            "usage": {"input_tokens": 1, "cache_read_input_tokens": 9, "output_tokens": 5},
        }
    ],
    "codex": [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
    ],
    "grok": [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "first"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
        {
            "type": "result",
            "is_error": False,
            "result": "firstdone",
            "usage": {"inputTokens": 1, "cacheReadTokens": 9, "outputTokens": 5},
        },
    ],
}


def request(name: str, read: int, written: int) -> dict[str, Any]:
    usage = {"input_tokens": 1, "cache_read_input_tokens": read - 1, "output_tokens": written}
    return {"type": "assistant", "message": {"id": name, "usage": usage}}


def test_every_request_is_counted_once() -> None:
    lines = [request("a", 10, 1), request("a", 10, 2), request("b", 30, 5), request("c", 20, 1)]
    end = GOOD["claude"][0] | {"total_cost_usd": 0.25}
    got = TOOLS["claude"].reply([*lines, end])
    assert ([r.read for r in got.each], got.price, got.input_tokens) == ([10, 30, 20], 0.25, 10)
    stopped = TOOLS["claude"].reply(lines)
    assert (stopped.outcome, stopped.input_tokens, stopped.output_tokens) == (
        Outcome.FAILED, 60, 8,
    )  # fmt: skip


def test_the_cache_breakpoint_and_every_summary_are_kept() -> None:
    usage = {
        "input_tokens": 3, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50,
        "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 40},
    }  # fmt: skip
    summary = {"pre_tokens": 80_000, "post_tokens": 17_500}
    got = TOOLS["claude"].reply([
        {"type": "assistant", "message": {"id": "a", "usage": usage}},
        {"type": "system", "subtype": "compact_boundary", "compact_metadata": summary},
    ])  # fmt: skip
    assert got.each == (Request(cached=100, stored=10, stored_long=40, fresh=3),)
    assert (got.each[0].breakpoint, got.each[0].read) == (150, 153)
    assert got.shortened == ((80_000, 17_500),)


def test_a_stopped_run_is_priced_by_its_requests() -> None:
    plan = Provider("claude", "claude")
    short = Request(cached=50_000, stored=0, stored_long=10_000, fresh=0)
    long = Request(cached=100_000, stored=10_000, stored_long=0, fresh=0)
    reply = Reply(Outcome.FAILED, input_tokens=170_000, output_tokens=0, each=(short, long))
    dollars = 0.0005 + 0.002 + 5 * (0.001 + 0.00125)
    assert priced(reply, plan, "claude-haiku-5-5").price == pytest.approx(dollars)
    unlisted = replace(reply, each=(), cached_tokens=150_000)
    assert priced(unlisted, plan, "claude-haiku-5-5").price == pytest.approx(0.0015 + 0.002)


def test_prices() -> None:
    plan, server = Provider("codex", "codex"), Provider("attic", "claude", "http://127.0.0.1:1")
    reply = Reply(Outcome.OK, input_tokens=1_000_000, output_tokens=100_000, cached_tokens=500_000)
    assert priced(reply, plan, "gpt-6.2-sol").price == pytest.approx(1 + 0.05 + 1)
    assert priced(reply, plan, "unheard-of").price is None
    assert priced(replace(reply, price=7), server, "tiny").price == 0
    assert priced(replace(reply, price=7), plan, "gpt-6.2-sol").price == 7


def test_a_model_with_dearer_long_requests_is_kept_short(
    tmp_path: Path, env: dict[str, str]
) -> None:
    install(tmp_path / "bin", "claude", {"events": GOOD["claude"]})
    for model, short in (("claude-haiku-5-5", True), ("claude-sonnet-5-6", False)):
        job = a_job(tmp_path, model=model, writes=True)
        run(TOOLS["claude"], Provider("claude", "claude"), job, env)
        args = seen(job)["args"]
        assert ("--autocompact" in args) == short
        assert not short or args[args.index("--autocompact") + 1] == "100000"


@pytest.mark.parametrize("name", TOOLS)
@pytest.mark.parametrize("writes", [False, True])
def test_an_agent_starts_without_the_owners_sign_ins(
    tmp_path: Path, env: dict[str, str], name: str, writes: bool
) -> None:
    install(tmp_path / "bin", name, {"events": GOOD[name]})
    job = a_job(tmp_path, effort="high", writes=writes)
    cached = None if name == "codex" else 9
    assert run(TOOLS[name], Provider(name, name), job, env) == Reply(
        Outcome.OK, "done", input_tokens=10, output_tokens=5, cached_tokens=cached
    )
    got = seen(job)
    assert got["prompt"] == "Hi"
    assert got["cwd"] == str(job.folder.resolve())
    assert "Hi" not in got["args"]
    child = got["env"]
    assert not {"GH_TOKEN", "SSH_AUTH_SOCK", "ANTHROPIC_API_KEY", "XAI_API_KEY"} & child.keys()
    assert ("GROK_HOME" in child) == (name == "grok")
    assert list(Path(child["GH_CONFIG_DIR"]).iterdir()) == []
    assert (child["GIT_CONFIG_KEY_0"], child["GIT_CONFIG_VALUE_0"]) == ("credential.helper", "")
    words = " ".join(got["args"])
    can_write = {
        "claude": "acceptEdits" in words and "Bash" in words,
        "codex": '":workspace"' in words,
        "grok": "Write" in words or "Shell" in words,
    }
    assert can_write[name] == (writes and TOOLS[name].can_write)


@pytest.mark.parametrize(
    ("name", "event", "expected"),
    [
        (
            "claude",
            {"type": "result", "is_error": True, "result": "You've hit your weekly limit"},
            Outcome.LIMIT,
        ),
        (
            "claude",
            {"type": "result", "is_error": True, "result": "Overloaded", "api_error_status": 529},
            Outcome.UNAVAILABLE,
        ),
        ("claude", {"type": "result", "is_error": True, "subtype": "error"}, Outcome.FAILED),
        (
            "codex",
            {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}},
            Outcome.LIMIT,
        ),
        ("codex", {"type": "error", "message": "stream disconnected"}, Outcome.UNAVAILABLE),
        ("codex", {"type": "error", "message": "bad model"}, Outcome.FAILED),
        ("codex", {"type": "error", "message": "429 Too Many Requests"}, Outcome.UNAVAILABLE),
        (
            "claude",
            {"type": "result", "is_error": True, "api_error_status": 429, "result": "API Error"},
            Outcome.UNAVAILABLE,
        ),
        (
            "claude",
            {"type": "result", "is_error": True, "result": "Request timed out"},
            Outcome.UNAVAILABLE,
        ),
        ("grok", {"type": "error", "message": "429 Too many requests"}, Outcome.LIMIT),
        ("grok", {"type": "error", "message": "connect failed"}, Outcome.UNAVAILABLE),
        ("grok", {"type": "result", "is_error": True, "result": "no"}, Outcome.FAILED),
    ],
)
def test_what_went_wrong_is_told_apart(name: str, event: Any, expected: Outcome) -> None:  # noqa: ANN401
    assert TOOLS[name].reply([event]).outcome is expected


def test_a_limit_comes_with_its_reset() -> None:
    limit = {"status": "rejected", "resetsAt": 1798120800}
    events: list[dict[str, Any]] = [
        {"type": "rate_limit_event", "rate_limit_info": limit},
        {"type": "result", "is_error": True, "result": "no"},
    ]
    got = TOOLS["claude"].reply(events)
    assert (got.outcome, got.resets_at) == (Outcome.LIMIT, 1798120800)


@pytest.mark.parametrize("name", TOOLS)
def test_an_agent_without_a_result_failed(tmp_path: Path, env: dict[str, str], name: str) -> None:
    install(tmp_path / "bin", name, {"stderr": "it broke", "code": 1})
    got = run(TOOLS[name], Provider(name, name), a_job(tmp_path), env)
    assert (got.outcome, got.error) == (Outcome.FAILED, "it broke")


def test_a_missing_tool_is_unavailable(tmp_path: Path, env: dict[str, str]) -> None:
    got = run(TOOLS["codex"], Provider("codex", "codex"), a_job(tmp_path), env)
    assert got == Reply(Outcome.UNAVAILABLE, error="codex is not installed")


@pytest.mark.parametrize(("limit", "says"), [("total", "after 1 s"), ("silent", "without output")])
def test_an_agent_that_takes_too_long_is_stopped(
    tmp_path: Path, env: dict[str, str], limit: str, says: str
) -> None:
    install(tmp_path / "bin", "claude", {"events": GOOD["claude"], "sleep": 60})
    start = time.monotonic()
    got = run(TOOLS["claude"], Provider("claude", "claude"), a_job(tmp_path, **{limit: 1}), env)
    assert got.outcome is Outcome.TIMEOUT
    assert says in got.error
    assert time.monotonic() - start < 20


def test_a_run_stops_when_the_plan_is_used_up(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools, "WATCH", 0.3)
    install(tmp_path / "bin", "codex", {"events": GOOD["codex"], "sleep": 60})
    asked = iter(["", "weekly limit"])
    job = a_job(tmp_path)
    got = run(TOOLS["codex"], Provider("codex", "codex"), job, env, lambda: next(asked))
    assert (got.outcome, got.error) == (Outcome.LIMIT, "stopped: weekly limit")


def test_a_run_stops_as_soon_as_it_costs_money(tmp_path: Path, env: dict[str, str]) -> None:
    paid = {"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": True}}
    install(tmp_path / "bin", "claude", {"first": [paid], "sleep": 60})
    start = time.monotonic()
    got = run(TOOLS["claude"], Provider("claude", "claude"), a_job(tmp_path), env)
    assert (got.outcome, got.error) == (Outcome.LIMIT, "stopped: it went on for money")
    assert time.monotonic() - start < 20


# ------------------------------------------------------------------------------- usage

PAGE = """You are currently using your subscription

Current session: 57% used · 2h 50m of 5h · resets Dec 24 at 3:30am (Europe/Berlin)
Current week (all models): 25.5% used · day 7 of 7 · resets Jan 2 at 3pm (Europe/Berlin)
Current week (Big): 80% used
"""


def test_the_usage_page(tmp_path: Path, env: dict[str, str]) -> None:
    install(tmp_path / "bin", "claude", {"asks": {"/usage": json.dumps({"result": PAGE})}})
    claude = TOOLS["claude"]
    child = environment(claude, Provider("claude", "claude"), env)
    assert claude.usage(child, NOW) == [
        Window("5 hour", 57, datetime(2026, 12, 24, 2, 30, tzinfo=UTC).timestamp(), 5 * 3600),
        Window("weekly", 25.5, datetime(2027, 1, 2, 14, tzinfo=UTC).timestamp(), 7 * DAY),
        Window("weekly Big", 80, None, 7 * DAY, "Big"),
    ]


def test_the_usage_from_the_tools_own_server(tmp_path: Path, env: dict[str, str]) -> None:
    limits = {
        "primary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": 5},
        "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 9},
        "rateLimitReachedType": "weekly",
    }
    listed = [{"id": "big", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]
    server = {
        "account/rateLimits/read": {"rateLimitsByLimitId": {"codex": limits}},
        "model/list": {"data": listed},
    }
    install(tmp_path / "bin", "codex", {"server": server})
    codex = TOOLS["codex"]
    child = environment(codex, Provider("codex", "codex"), env)
    assert codex.usage(child, NOW) == [
        Window("5 hour", 3, 5, 5 * 3600),
        Window("weekly", 100, 9, 7 * DAY),
        Window("plan", 100, 9),
    ]
    assert codex.models(child) == {"big": ("low",)}


def test_the_usage_as_json(tmp_path: Path, env: dict[str, str]) -> None:
    usage = {"status": "ok", "period": "weekly", "usedPercent": 41.3}
    usage |= {"resetsAt": "2026-12-29T14:39:50Z"}
    page = "Available models:\n  - default\n  * big (default)\n"
    install(tmp_path / "bin", "grok", {"asks": {"usage": json.dumps(usage), "models": page}})
    grok = TOOLS["grok"]
    child = environment(grok, Provider("grok", "grok"), env)
    resets = datetime(2026, 12, 29, 14, 39, 50, tzinfo=UTC).timestamp()
    assert grok.usage(child, NOW) == [Window("weekly", 41.3, resets, 7 * DAY)]
    assert grok.models(child) == {"default": (), "big": ()}


@pytest.mark.parametrize(
    ("name", "play"),
    [
        ("claude", {"asks": {"/usage": '{"result": "a new layout"}'}}),
        ("claude", {"asks": {"/usage": "no JSON"}}),
        ("codex", {"server": {}}),
        ("grok", {"asks": {"usage": '{"partialFailure": "away"}'}}),
        ("grok", {"asks": {"usage": "signed out"}, "ask_code": 1}),
    ],
)
def test_a_usage_that_cannot_be_read_is_an_error(
    tmp_path: Path, env: dict[str, str], name: str, play: dict[str, object]
) -> None:
    install(tmp_path / "bin", name, play)
    with pytest.raises(ToolError):
        TOOLS[name].usage(environment(TOOLS[name], Provider(name, name), env), NOW)


# ------------------------------------------------------------------------- model servers


def test_a_model_server_gets_only_its_own_key(tmp_path: Path, env: dict[str, str]) -> None:
    install(tmp_path / "bin", "claude", {"events": GOOD["claude"]})
    key = tmp_path / "key"
    key.write_text("made-up-key", encoding="utf-8")
    key.chmod(0o600)
    models: list[dict[str, object]] = [
        {"id": "small", "max_model_len": 5000, "reasoning": {"efforts": ["low"]}},
        {"id": "bare"},
    ]
    with model_server(models, "made-up-key") as url:
        attic = Provider("attic", "claude", url, str(key))
        assert served(attic) == {"small": tools.Served(5000, ("low",)), "bare": tools.Served()}
        job = a_job(tmp_path)
        assert run(tool_of(attic), attic, job, env).outcome is Outcome.OK
        with pytest.raises(ToolError, match="refuses the key"):
            served(Provider("attic", "claude", url))
    child = seen(job)["env"]
    assert child["ANTHROPIC_BASE_URL"] == url
    assert child["ANTHROPIC_AUTH_TOKEN"] == "made-up-key"  # noqa: S105
    assert child["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "5000"
    assert child["CLAUDE_CONFIG_DIR"].startswith(str(job.logs))
    # The server is gone now.
    assert run(tool_of(attic), attic, job, env).outcome is Outcome.UNAVAILABLE


def test_only_one_tool_can_use_a_model_server(tmp_path: Path, env: dict[str, str]) -> None:
    with model_server([]) as url, pytest.raises(ToolError, match="own sign-in"):
        environment(TOOLS["codex"], Provider("attic", "codex", url), env)
    with pytest.raises(ToolError, match="unknown tool"):
        tool_of(Provider("attic", "attic"))
    assert not list(tmp_path.glob("l/*"))


def test_a_run_that_forgets_too_much_is_stopped(tmp_path: Path, env: dict[str, str]) -> None:
    line = {"type": "system", "subtype": "compact_boundary", "compact_metadata": {}}
    install(tmp_path / "bin", "claude", {"first": [line] * 3, "sleep": 30})
    plan = Provider("claude", "claude")
    got = run(TOOLS["claude"], plan, a_job(tmp_path, summaries=3), env)
    assert (got.outcome, got.error) == (
        Outcome.TIMEOUT, "stopped: its conversation had to be summed up 3 times",
    )  # fmt: skip
    assert len(got.shortened) == 3


def test_grok_starts_without_the_owners_skills_and_plugins() -> None:
    said = TOOLS["grok"].access(Provider("g", "grok"), 0, None)
    assert said["GROK_CLAUDE_SKILLS_ENABLED"] == said["GROK_MANAGED_MCPS_ENABLED"] == "false"
    assert said["GROK_FOLDER_TRUST"] == "1"


def test_codex_does_not_read_the_checkouts_own_instructions(tmp_path: Path) -> None:
    box = tools.box_of(Provider("codex", "codex"), a_job(tmp_path), {"HOME": str(tmp_path)})
    command = TOOLS["codex"].command(a_job(tmp_path), box, "codex")
    assert "project_doc_max_bytes=0" in command


@pytest.mark.parametrize("writes", [False, True])
def test_claude_takes_skills_into_its_system_prompt(tmp_path: Path, writes: bool) -> None:
    job = a_job(tmp_path, writes=writes, system="Look twice.", reads=tmp_path / "copies")
    box = tools.box_of(Provider("claude", "claude"), job, {"HOME": str(tmp_path)})
    command = " ".join(TOOLS["claude"].command(job, box, "claude"))
    page = box.own.resolve() / "system.md"
    assert f"--append-system-prompt-file {page}" in command
    assert f"--add-dir {tmp_path / 'copies'}" in command
    assert page.read_text(encoding="utf-8") == "Look twice."


@pytest.mark.parametrize("name", TOOLS)
@pytest.mark.parametrize("writes", [False, True])
def test_without_a_box_an_agent_is_asked_nothing_but_still_has_no_github(
    tmp_path: Path, env: dict[str, str], name: str, writes: bool
) -> None:
    install(tmp_path / "bin", name, {"events": GOOD[name]})
    job = a_job(tmp_path, writes=writes, free=True)
    assert gaps(TOOLS[name], Provider(name, name), job, env) == {}
    assert run(TOOLS[name], Provider(name, name), job, env).outcome is Outcome.OK
    got = seen(job)
    words = " ".join(got["args"])
    free = {
        "claude": "--allowedTools Read",
        "codex": "--dangerously-bypass-approvals-and-sandbox",
        "grok": "--always-approve",
    }
    assert free[name] in words
    assert "sandbox-exec" not in words
    if name != "codex":  # who only reads gets a shell, but nothing to edit files with
        assert ("Read,Grep,Glob,Bash" in words) != writes
    assert list(Path(got["env"]["GH_CONFIG_DIR"]).iterdir()) == []
