"""Git hooks that keep an agent from doing in its checkout what is afk's job.

They come with the agent's environment and not with the repository, so they hold for every git it
starts, by whatever path and with whatever switch. Any other repository, such as one that a test
makes, works as always, with its own hooks.
"""

import shlex
from pathlib import Path

REFUSED = "refused.log"  # what was refused, beside the other logs of the run
_NAMES = (
    "reference-transaction", "pre-push", "pre-commit", "commit-msg", "prepare-commit-msg",
    "post-commit", "post-checkout", "post-merge", "pre-rebase", "post-rewrite",
)  # fmt: skip
_SAYS = (
    "afk: refused. Commits, branches and pushes in this folder are made by afk after you end."
    " Do not look for another way. Leave your work in the files."
)
# A ref may be set to what it is already: `git stash` and `git reset --hard` do that.
_HOOK = """#!/bin/sh
name={name}
here=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
if [ "$here" = {guarded} ]; then
    refuse() {{ echo {says} >&2; echo "$1" >> {log}; exit 1; }}
    case "$name" in
    pre-push) refuse "push" ;;
    reference-transaction)
        [ "$1" = prepared ] || exit 0
        while read -r old new ref; do
            case "$ref" in
            HEAD|refs/heads/*|refs/tags/*)
                [ "$new" = "$(git rev-parse -q --verify "$ref")" ] || refuse "$ref to $new" ;;
            esac
        done ;;
    esac
    exit 0
fi
own=$(git config --local core.hooksPath 2>/dev/null) || own="$here/hooks"
case "$own" in "~/"*) own="$HOME/${{own#"~/"}}" ;; esac
[ -x "$own/$name" ] && exec "$own/$name" "$@"
exit 0
"""


def put_up(folder: Path, guarded: Path, log: Path) -> dict[str, str]:
    """Writes the hooks. Returns the git setting that makes them count. `guarded`: the git data."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in _NAMES:
        text = _HOOK.format(
            name=name,
            guarded=shlex.quote(str(guarded)),
            says=shlex.quote(_SAYS),
            log=shlex.quote(str(log)),
        )
        (folder / name).write_text(text, encoding="utf-8")
        (folder / name).chmod(0o755)
    return {"core.hooksPath": str(folder)}


def git_data(checkout: Path) -> Path | None:
    """Of the repository that this checkout belongs to, without starting git."""
    inside = checkout / ".git"
    if inside.is_dir():
        return inside.resolve()
    try:
        named = inside.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
    except OSError:
        return None
    own = (checkout / named).resolve()
    try:
        return (own / (own / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except OSError:
        return own


def refused(logs: Path) -> list[str]:
    try:
        return (logs / REFUSED).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
