"""The hooks are tried with the real git."""

import os
import subprocess
from pathlib import Path

import pytest

from afk.machine.fence import REFUSED, git_data, put_up, refused
from tests.workspace.test_git import git


@pytest.fixture
def work(tmp_path: Path) -> Path:
    main, work = tmp_path / "main", tmp_path / "work"
    main.mkdir()
    for command in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "t"),
        ("config", "user.email", "t@example.com"),
        ("commit", "-q", "--allow-empty", "-m", "Start"),
        ("worktree", "add", "-q", "-b", "afk/1", str(work)),
    ):
        git(main, *command)
    (work / "a").write_text("a", encoding="utf-8")
    git(work, "add", "a")
    return work


def tried(work: Path, command: str) -> subprocess.CompletedProcess[str]:
    data = git_data(work)
    assert data
    ((key, value),) = put_up(work.parent / "hooks", data, work.parent / REFUSED).items()
    env = os.environ | {
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": value,
    }  # fmt: skip
    return subprocess.run(
        ["/bin/sh", "-c", command], cwd=work, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x",
        "git commit --no-verify -m x",
        "git -c user.name=x commit -n -m x",
        "git checkout -b other",
        "git tag v1",
        "git push ../main afk/1:refs/heads/new",
    ],
)
def test_git_refuses_what_is_afks_job(work: Path, command: str) -> None:
    head = git(work, "rev-parse", "HEAD")
    done = tried(work, command)
    assert done.returncode
    assert "made by afk after you end" in done.stderr
    assert git(work, "rev-parse", "HEAD") == head
    assert refused(work.parent)


@pytest.mark.parametrize(
    "command",
    ["git status", "git diff --cached", "git stash && git stash pop", "git reset -q --hard"],
)
def test_git_does_what_an_agent_needs(work: Path, command: str) -> None:
    assert tried(work, command).returncode == 0
    assert refused(work.parent) == []


def test_another_repository_keeps_its_own_hooks(work: Path) -> None:
    other = work.parent / "other"
    other.mkdir()
    git(other, "init", "-q")
    hook = other / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho own > seen\n", encoding="utf-8")
    hook.chmod(0o755)
    who = "-c user.name=t -c user.email=t@example.com"
    done = tried(work, f"git -C {other} {who} commit -q --allow-empty -m x")
    assert done.returncode == 0, done.stderr
    assert (other / "seen").exists()


def test_the_git_data_of_a_checkout(work: Path, tmp_path: Path) -> None:
    data = (tmp_path / "main/.git").resolve()
    assert git_data(work) == git_data(tmp_path / "main") == data
    assert git_data(tmp_path) is None
