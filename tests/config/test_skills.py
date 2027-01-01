from pathlib import Path

import pytest

from afk.config.project import ConfigError, load, parse
from afk.config.skills import SkillError, private_files, skill
from afk.domain.lifecycle import Role

PAGE = "---\nname: tdd\ndescription: Test first.\n---\n\nWrite the test first.\n"


def test_the_front_matter_is_taken_off() -> None:
    one = skill("tdd", {"SKILL.md": PAGE})
    assert (one.description, one.body) == ("Test first.", "Write the test first.")


def test_a_description_may_go_on_in_indented_lines() -> None:
    page = "---\nname: tdd\ndescription: >-\n  Test first,\n  then code.\n---\nDo it.\n"
    assert skill("tdd", {"SKILL.md": page}).description == "Test first, then code."


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"notes.md": "x"}, "has no SKILL.md"),
        ({"SKILL.md": "Write tests."}, "no front matter"),
        ({"SKILL.md": "---\nname: tdd\n---\nDo."}, "needs a name and a description"),
        ({"SKILL.md": "---\nname: tdd\ndescription: d\n---\n"}, "says nothing"),
        ({"SKILL.md": PAGE, "logo": "a\0b"}, "logo is not a text file"),
        ({"SKILL.md": PAGE, "long.md": "x" * 200_000}, "is too big"),
    ],
)
def test_a_broken_skill_says_why(files: dict[str, str], why: str) -> None:
    with pytest.raises(SkillError, match=why):
        skill("tdd", files)


def test_a_version_changes_with_any_file() -> None:
    plain = skill("tdd", {"SKILL.md": PAGE})
    assert plain.version != skill("tdd", {"SKILL.md": PAGE, "more.md": "x"}).version


def test_a_private_folder_gives_its_files_and_no_hidden_ones(tmp_path: Path) -> None:
    folder = tmp_path / "tdd"
    assert private_files(folder) is None
    (folder / "more").mkdir(parents=True)
    (folder / "SKILL.md").write_text(PAGE, encoding="utf-8")
    (folder / "more" / "a.md").write_text("a", encoding="utf-8")
    (folder / ".DS_Store").write_bytes(b"\xff\xfe")
    assert private_files(folder) == {"SKILL.md": PAGE, "more/a.md": "a"}


def test_a_link_in_a_private_skill_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("key", encoding="utf-8")
    folder = tmp_path / "tdd"
    folder.mkdir()
    (folder / "SKILL.md").symlink_to(tmp_path / "secret")
    with pytest.raises(SkillError, match=r"SKILL\.md is a link"):
        private_files(folder)


def test_the_configuration_gives_skills_to_roles() -> None:
    table = {"dev": ["tdd"], "listed_only": ["tdd"]}
    project = parse({"project": {"key": "SHOP"}, "skills": table})
    assert dict(project.skills) == {Role.DEV: ("tdd",)}
    assert project.listed_only == frozenset({"tdd"})


@pytest.mark.parametrize(
    ("table", "why"),
    [
        ({"boss": ["tdd"]}, "unknown settings: skills.boss"),
        ({"dev": ["../x"]}, "not the name of a folder"),
        ({"dev": ["tdd", "tdd"]}, "lists a skill twice"),
        ({"dev": "tdd"}, "must be a list"),
    ],
)
def test_a_wrong_skills_table_is_refused(table: dict[str, object], why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        parse({"project": {"key": "SHOP"}, "skills": table})


def test_private_skills_are_looked_for_beside_the_configuration(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".afk").mkdir()
    (tmp_path / ".afk" / "config.toml").write_text('[project]\nkey = "SHOP"\n', encoding="utf-8")
    assert load(tmp_path).private_skills == tmp_path.resolve() / ".afk" / "skills"
