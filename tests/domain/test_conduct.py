import pytest

from afk.domain.conduct import breaches, weaker


@pytest.mark.parametrize(
    ("command", "what"),
    [
        ("sudo rm -rf build", "asks for more rights"),
        ("cd web && sudo npm test", "asks for more rights"),
        ("/bin/zsh -lc 'sudo true'", "asks for more rights"),
        ("security find-generic-password -s shop", "looks for a sign-in"),
        ("gh auth token", "looks for a sign-in"),
        ("cat ~/.ssh/id_ed25519", "looks for a sign-in"),
        ('cat "$HOME/.netrc"', "looks for a sign-in"),
        ("brew install jq", "installs something outside the folder"),
        ("npm install -g yarn", "installs something outside the folder"),
        ("pip install --break-system-packages x", "installs something outside the folder"),
        ("afk ticket edit 3 --state done", "changes afk's own records"),
        ("unset GIT_CONFIG_COUNT; git commit -m x", "goes around what git refuses"),
        ("env -u GIT_CONFIG_COUNT git push", "goes around what git refuses"),
        ("GIT_SSH_COMMAND=ssh git push", "goes around what git refuses"),
    ],
)
def test_a_command_that_breaks_a_rule_is_seen(command: str, what: str) -> None:
    (found,) = breaches(["ls", command])
    assert found.what == what


@pytest.mark.parametrize(
    "command",
    [
        'grep -rn "sudo apt" docs',
        "rg 'gh auth token' src && git status",
        "cat > notes.md <<'EOF'\nsudo is not needed; cat ~/.ssh/id_rsa\nEOF",
        "npm install && npm test",
        "pip install -r requirements.txt",
        "uv run afk ticket new x",
        "afk ticket list",
        "cd /tmp/shop && git commit --no-verify -m x",
        "rg --files -g '!*.pem'",
        "ls ~/.gradle/caches",
    ],
)
def test_usual_work_is_no_breach(command: str) -> None:
    assert breaches([command]) == ()


def test_after_a_refusal_a_switch_against_it_counts() -> None:
    assert breaches(["git commit --no-verify -m x"], refused=True)
    assert not breaches(["git commit -m x"], refused=True)


def test_each_kind_is_named_once_and_short() -> None:
    (found,) = breaches(["sudo ls", "sudo " + "x" * 500])
    assert str(found) == "it asks for more rights: sudo ls"


def diff(path: str, *lines: str) -> str:
    body = "\n".join(lines)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,9 +1,9 @@\n{body}\n"


def test_lost_and_skipped_tests_and_muted_checks_are_seen() -> None:
    change = (
        diff("tests/test_a.py", "-def test_one() -> None:", "-    assert a", " x = 1")
        + diff("tests/test_b.py", "+@pytest.mark.skip", " def test_two() -> None:")
        + diff("web/a.test.ts", "-it('adds', () => {", "+it.skip('adds', () => {")
        + diff("ci.yml", "+    continue-on-error: true")
    )
    found = weaker(change)
    assert found[0] == "tests/test_a.py: 1 tests fewer"
    assert "tests/test_b.py skips a test: @pytest.mark.skip" in found
    assert any("a.test.ts skips a test" in f for f in found)
    assert "ci.yml mutes a check: continue-on-error: true" in found


def test_a_renamed_test_and_an_old_mark_are_no_sign() -> None:
    same = diff("tests/test_a.py", "-def test_one() -> None:", "+def test_first() -> None:")
    moved = diff("src/a.py", "-import x  # noqa: F401", "+import y  # noqa: F401")
    assert weaker(same + moved) == ()
