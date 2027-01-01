"""An own checkout for each ticket, and the only code that commits, pushes and merges.

Hooks are off, because a checkout shares them with the owner's. The base branch has a straight line
of commits: a ticket arrives as one, and a merge that has already happened is noticed by its files.
It is never forced. Only a story's own branch is rewritten, to get that line before it is merged.
"""

import os
import posixpath
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

NAME, MAIL = "afk", "afk@localhost"
REMOTE = ("fetch", "push", "ls-remote")
MOST_LINES = 4000  # of a diff that an agent gets to read at once
STORY_SIZE = 4  # features, for the diff of a story
FEATURE = "afk-feature:"  # ends the message of a feature's commit in its story


class GitError(RuntimeError):
    pass


class RemoteAwayError(GitError, ConnectionError):
    """The remote cannot be reached. Later it may."""


_AWAY = re.compile(
    r"could not resolve|unable to access|connection|timed out|could not read from remote|hung up",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Change:
    files: dict[str, str]  # the added and removed lines of each
    lines: int
    text: str  # as a diff


@dataclass(frozen=True)
class Workspace:
    main: Path  # the owner's checkout; only its git data is used
    folder: Path  # one checkout for each ticket below it
    base: str = "main"
    # Settings for git that carry a sign-in, new for each call because it runs out.
    login: Callable[[], Mapping[str, str]] = dict
    # All checkouts share one git folder, and git does not wait for itself.
    alone: RLock = field(default_factory=RLock, compare=False)
    # ticket -> the story whose branch it is made from and merged into, instead of the base branch.
    onto: dict[int, int] = field(default_factory=dict, compare=False)

    def path(self, ticket: int) -> Path:
        return self.folder / str(ticket)

    @staticmethod
    def branch(ticket: int) -> str:
        return f"afk/{ticket}"

    def base_of(self, ticket: int) -> str:
        """The branch that the ticket's is made from and merged into."""
        story = self.onto.get(ticket)
        return self.branch(story) if story else self.base

    def target(self, ticket: int) -> str:
        return _remote(self.base_of(ticket))

    # ------------------------------------------------------------------------- a checkout

    def prepare(self, ticket: int) -> Path:
        """The ticket's checkout, new from the base branch or as it was left."""
        with self.alone:
            return self._prepare(ticket)

    def _prepare(self, ticket: int) -> Path:
        path = self.path(ticket)
        self.fetch()
        if story := self.onto.get(ticket):
            self._open_story(story)
        self._clear_half_made(path)
        if (path / ".git").exists():
            return path
        self.folder.mkdir(parents=True, exist_ok=True)
        self._git(self.main, "worktree", "prune")
        branch = self.branch(ticket)
        known = self._ask(self.main, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        start = [branch] if known else ["--no-track", "-b", branch, self.target(ticket)]
        self._git(self.main, "worktree", "add", str(path), *start)
        return path

    def _open_story(self, story: int) -> None:
        """The story's branch on the remote, with the newest base branch as far as that fits."""
        branch = self.branch(story)
        ref, base = _remote(branch), _remote(self.base)
        if not self._git(self.main, "ls-remote", "origin", f"refs/heads/{branch}"):
            self._git(self.main, "push", "-q", "origin", f"{base}:refs/heads/{branch}")
        self._fetch(branch)
        # With a checkout of its own, only that one may move the branch.
        if self.path(story).exists() or self._is_in(base, ref):
            return
        if self._is_in(ref, base):
            new = self._git(self.main, "rev-parse", base)
        else:
            done = self._run(self.main, ("merge-tree", "--write-tree", ref, base))
            if done.returncode:  # settled when the story is merged
                return
            tree = done.stdout.split()[0]
            words = f"Merge {self.base} into {branch}"
            new = self._git(self.main, "commit-tree", tree, "-p", ref, "-p", base, "-m", words)
        self._git(self.main, "push", "-q", "origin", f"{new}:refs/heads/{branch}")
        self._fetch(branch)

    def take_in_story(self, story: int) -> str:
        """The story's checkout with all that its features have brought. Returns its commit."""
        with self.alone:
            branch = self.branch(story)
            self.fetch()
            self._fetch(branch)
            path = self.path(story)
            if not path.exists():
                if not self._ask(self.main, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"):
                    self._git(self.main, "branch", "--no-track", branch, _remote(branch))
                self._prepare(story)
            words = f"Take the features into {branch}"
            done = self._run(path, ("merge", "-q", "--no-edit", "-m", words, _remote(branch)))
            if done.returncode:
                self._run(path, ("merge", "--abort"))
                raise GitError(f"the features do not fit the story: {done.stderr.strip()[:300]}")
            return self.head(story)

    @staticmethod
    def _clear_half_made(path: Path) -> None:
        """git died while it made the checkout, so nobody has worked in it.

        Its lock is still there then, or it has not listed the files yet.
        """
        with suppress(OSError):
            points_to = (path / ".git").read_text(encoding="utf-8").partition("gitdir: ")[2]
            place = Path(points_to.strip())
            lock = place / "locked"
            making = lock.exists() and lock.read_text(encoding="utf-8").strip() == "initializing"
            if place.is_dir() and (making or not (place / "index").exists()):
                shutil.rmtree(path)
                lock.unlink(missing_ok=True)

    def on_base(self, name: str) -> str:
        """A file as the base branch has it, whatever the checkout holds. Empty: it is not there."""
        ref, path = _remote(self.base), name
        for _ in range(3):  # a file may be a link to another one
            if not (entry := self._ask(self.main, "ls-tree", ref, "--", path)):
                break
            mode, kind, blob = entry.split()[:3]
            if kind != "blob":
                return ""
            text = self._git(self.main, "cat-file", "blob", blob)
            if mode != "120000":
                return text
            path = posixpath.normpath(posixpath.join(posixpath.dirname(path), text))
        if path != name:
            raise GitError(f"{name} on {self.base} is a link that leads to no file there")
        return ""

    def folder_on_base(self, folder: str) -> dict[str, str]:
        """The files below a folder of the base branch, by their paths in it. Links are refused."""
        ref = _remote(self.base)
        listed = self._ask(self.main, "ls-tree", "-r", "-z", ref, "--", folder)
        files = {}
        for entry in filter(None, listed.split("\0")):
            about, _, path = entry.partition("\t")
            mode, kind, blob = about.split()
            if mode == "120000" or kind != "blob":
                raise GitError(f"{path} on {self.base} is a link; put the file there instead")
            inside = path.removeprefix(f"{folder}/")
            if not any(part.startswith(".") for part in inside.split("/")):
                files[inside] = self._git(self.main, "cat-file", "blob", blob)
        return files

    def is_practice(self) -> bool:
        """The remote is a folder on this machine, so nothing that is pushed gets out."""
        remote = self._ask(self.main, "remote", "get-url", "--push", "origin")
        return bool(remote) and (self.main / remote).is_dir()

    def fetch(self, ticket: int = 0) -> None:
        self._fetch(self.base)
        if ticket in self.onto:
            self._fetch(self.base_of(ticket))

    def _fetch(self, branch: str) -> None:
        # With the target, because a checkout that was cloned otherwise may not map it.
        refs = f"+refs/heads/{branch}:{_remote(branch)}"
        with self.alone:
            self._git(self.main, "fetch", "-q", "origin", refs)

    def _is_in(self, old: str, new: str) -> bool:
        return self._run(self.main, ("merge-base", "--is-ancestor", old, new)).returncode == 0

    def remove(self, ticket: int) -> bool:
        """False: it holds work that is nowhere else, so it stays."""
        path = self.path(ticket)
        if not path.exists():
            return True
        if self.dirty(ticket) or not self.merged(ticket):
            return False
        with self.alone:
            self._git(self.main, "worktree", "remove", "--force", str(path))  # ignored files too
            self._git(self.main, "branch", "-D", self.branch(ticket))
        return True

    def settle(self, ticket: int, commit: str, keep: Path) -> Path:
        """The checkout with exactly this commit, for whoever judges it.

        What a run has left there without a commit goes into the file `keep`.
        """
        path = self.prepare(ticket)
        if self.dirty(ticket):
            self._git(path, "add", "-A")
            keep.parent.mkdir(parents=True, exist_ok=True)
            left = self._git(path, "diff", "--cached", "--binary", "HEAD")
            keep.write_text(left + "\n", encoding="utf-8", errors="replace")
            self._git(path, "reset", "-q", "--hard")
        if (head := self.head(ticket)) != commit:
            raise GitError(f"the checkout is at {head[:10]}, and {commit[:10]} has to be judged")
        return path

    def show(self, ticket: int, commit: str) -> None:
        """Puts another commit into the checkout, to look at. The branch stays where it is."""
        self._git(self.path(ticket), "checkout", "-q", "--detach", commit)

    @contextmanager
    def unchanged(self, ticket: int) -> Iterator[None]:
        """Takes back what a program leaves in the checkout, if everything was committed before."""
        clean = not self.dirty(ticket)
        try:
            yield
        finally:
            if clean and self.dirty(ticket):
                self._git(self.path(ticket), "reset", "-q", "--hard")
                self._git(self.path(ticket), "clean", "-fdq")

    # ---------------------------------------------------------------------- what is there

    def head(self, ticket: int) -> str:
        return self._git(self.path(ticket), "rev-parse", "HEAD")

    def started(self, ticket: int) -> bool:
        """There is a commit that the base branch does not have."""
        span = f"{self.target(ticket)}..HEAD"
        ahead = self._git(self.path(ticket), "rev-list", "--count", span)
        return ahead != "0"

    def dirty(self, ticket: int) -> bool:
        return bool(self._git(self.path(ticket), "status", "--porcelain"))

    def merged(self, ticket: int) -> bool:
        """The base branch has these commits, or a commit with exactly these files."""
        target = self.target(ticket)
        if self._is_part(ticket, "HEAD", target):
            return True
        path = self.path(ticket)
        since = self._ask(path, "merge-base", "HEAD", target)
        trees = self._git(path, "log", "--format=%T", f"{since}..{target}").split()
        return self._git(path, "rev-parse", "HEAD^{tree}") in trees

    def up_to_date(self, ticket: int) -> bool:
        return self._is_part(ticket, self.target(ticket), "HEAD")

    def _is_part(self, ticket: int, old: str, new: str) -> bool:
        command = ("merge-base", "--is-ancestor", old, new)
        return self._run(self.path(ticket), command).returncode == 0

    def holds(self, commit: str, older: str) -> bool:
        """Whether `older` is a part of `commit`. A commit that nobody knows here is not."""
        self.fetch()
        command = ("merge-base", "--is-ancestor", older, commit)
        return self._run(self.main, command).returncode == 0

    def change(self, ticket: int, since: str = "", only: Iterable[str] = ()) -> Change:
        """What the ticket changed, or what came after the commit `since`.

        `only`: these files, because the base branch may have been merged in with others.
        """
        path = self.path(ticket)
        span = f"{since}..HEAD" if since else f"{self.target(ticket)}...HEAD"
        paths = ("--", *(f":(top,literal){name}" for name in only)) if only else ()
        text = self._git(path, "diff", "--no-ext-diff", "--no-renames", span, *paths)
        files: dict[str, str] = {}
        for name in self._git(
            path, "diff", "--no-renames", "--name-only", "-z", span, *paths
        ).split("\0"):
            if name:
                part = self._git(path, "diff", "--no-ext-diff", "-U0", span, "--", name)
                rows = part.splitlines()
                files[name] = "\n".join(
                    r[1:] for r in rows if r[:1] in "+-" and r[:3] not in {"+++", "---"}
                )
        count = sum(len(rows.splitlines()) for rows in files.values())
        shown = text.splitlines()
        # A story is several features.
        most = MOST_LINES * (STORY_SIZE if ticket in self.onto.values() else 1)
        if len(shown) > most:
            shown = [*shown[:most], f"[{len(shown) - most} more lines; read the files]"]
        return Change(files, count, "\n".join(shown))

    # ----------------------------------------------------------------------------- writing

    def commit(self, ticket: int, message: str) -> str:
        """Commits all that the agent left. Empty: there was nothing new."""
        path = self.path(ticket)
        before = self.head(ticket)
        self._git(path, "add", "-A")
        marks = self._run(path, ("diff", "--cached", "--check"))
        if "leftover conflict marker" in marks.stdout:
            raise GitError("conflict markers are left in the files")
        merging = self._ask(path, "rev-parse", "-q", "--verify", "MERGE_HEAD")
        if self._ask(path, "diff", "--cached", "--name-only") or merging:
            self._git(path, "commit", "-q", "--no-verify", "-m", message)
        now = self.head(ticket)
        return now if now != before else ""

    def conflicts(self, ticket: int) -> bool:
        """Whether the newest base branch cannot be merged into the ticket's. Changes nothing."""
        both = (self.target(ticket), self.branch(ticket))
        done = self._run(self.path(ticket), ("merge-tree", "--write-tree", *both))
        if done.returncode > 1:
            raise GitError(done.stderr.strip()[:500])
        return done.returncode == 1

    def bring_up_to_date(self, ticket: int, *, keep_conflict: bool = False) -> str:
        """Merges the base branch into the ticket's. Empty: they conflict.

        `keep_conflict` leaves the marks in the files, for an agent to settle them.
        """
        path = self.path(ticket)
        if self._ask(path, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            return ""  # left from before a crash
        words = f"Merge {self.base_of(ticket)} into {self.branch(ticket)}"
        done = self._run(path, ("merge", "-q", "--no-edit", "-m", words, self.target(ticket)))
        if done.returncode == 0:
            return self.head(ticket)
        if not self._ask(path, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            raise GitError(done.stderr.strip()[:500])
        if not keep_conflict:
            self._git(path, "merge", "--abort")
        return ""

    def push(self, ticket: int) -> None:
        branch = self.branch(ticket)
        self._git(self.path(ticket), "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

    def merge(self, ticket: int, message: str, *, keep: bool = False) -> str:
        """Puts the finished branch on the base branch. Empty: the base has moved.

        As one commit with the tree that was checked. `keep`: the branch is a straight line already,
        so its own commits go on. If the push gets through and afk dies, the next try finds it done.
        """
        with self.alone:
            return self._merge(ticket, message, keep=keep)

    def _merge(self, ticket: int, message: str, *, keep: bool) -> str:
        path = self.path(ticket)
        self.fetch(ticket)
        base, target = self.base_of(ticket), self.target(ticket)
        if self.merged(ticket):
            return self._git(path, "rev-parse", target)
        if not self.up_to_date(ticket):
            return ""
        if ticket in self.onto:  # so that the story can tell its features from its repairs
            message = f"{message}\n\n{FEATURE} {self.branch(ticket)}"
        made = self.head(ticket) if keep else self._commit_tree(path, "HEAD", target, message)
        pushed = self._run(path, ("push", "-q", "origin", f"{made}:refs/heads/{base}"))
        self.fetch(ticket)
        if pushed.returncode and not self.merged(ticket):
            if not self.up_to_date(ticket):
                return ""
            raise GitError(pushed.stderr.strip()[:500])
        return made

    def linearize(self, story: int, message: str) -> str:
        """Makes a straight line of a story's branch: a commit for each feature, one for the rest.

        The files stay exactly as they are. The branch has to hold the newest base branch. Empty: it
        was a straight line already.
        """
        with self.alone:
            path, target = self.path(story), self.target(story)
            span = f"{target}..HEAD"
            commits = self._git(path, "rev-list", "--reverse", "--topo-order", "--no-merges", span)
            said = {c: self._git(path, "log", "-1", "--format=%B", c) for c in commits.split()}
            features = [c for c, words in said.items() if f"\n{FEATURE} " in words]
            rest = [c for c in said if c not in features]
            merges = self._git(path, "rev-list", "--merges", span)
            if not merges and rest in ([], [self.head(story)]):
                return ""
            tip = self._replay(path, target, {c: said[c] for c in features})
            if self._tree(path, "HEAD") != self._tree(path, tip):
                if tip != self._git(path, "rev-parse", target):
                    message = f"{message} (fixes from its review)"
                tip = self._commit_tree(path, "HEAD", tip, message)
            branch = self.branch(story)
            old = self._git(path, "rev-parse", _remote(branch))
            lease = f"--force-with-lease=refs/heads/{branch}:{old}"
            self._git(path, "push", "-q", lease, "origin", f"{tip}:refs/heads/{branch}")
            self._git(path, "reset", "-q", "--hard", tip)
            return tip

    def _replay(self, path: Path, target: str, commits: Mapping[str, str]) -> str:
        """These commits, one after the other on the target. The target: they do not go so."""
        start = tip = self._git(path, "rev-parse", target)
        for commit, words in commits.items():
            command = ("merge-tree", "--write-tree", f"--merge-base={commit}^", tip, commit)
            done = self._run(path, command)
            if done.returncode:  # settled somewhere later, so it all becomes one commit
                return start
            tree = done.stdout.split()[0]
            if tree != self._tree(path, tip):
                tip = self._git(path, "commit-tree", tree, "-p", tip, "-m", words)
        return tip

    def _tree(self, path: Path, commit: str) -> str:
        return self._git(path, "rev-parse", f"{commit}^{{tree}}")

    def _commit_tree(self, path: Path, files_of: str, parent: str, message: str) -> str:
        tree = f"{files_of}^{{tree}}"
        return self._git(path, "commit-tree", tree, "-p", parent, "-m", message)

    # --------------------------------------------------------------------------------- git

    def _git(self, folder: Path, *command: str) -> str:
        done = self._run(folder, command)
        if done.returncode:
            why = f"git {command[0]}: {done.stderr.strip()[:500]}"
            away = command[0] in REMOTE and _AWAY.search(done.stderr)
            raise RemoteAwayError(why) if away else GitError(why)
        return done.stdout.strip("\n")

    def _ask(self, folder: Path, *command: str) -> str:
        """The answer, or nothing if git says no."""
        done = self._run(folder, command)
        return "" if done.returncode else done.stdout.strip()

    def _run(self, folder: Path, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        safe = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
        plain = ("-c", "commit.gpgSign=false", "-c", "core.quotePath=false")
        return subprocess.run(
            ["git", *safe, *plain, *command],  # noqa: S607
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=_env(os.environ, self.login() if command[0] in REMOTE else {}),
            cwd=folder,
        )


def _remote(branch: str) -> str:
    return f"refs/remotes/origin/{branch}"


def tracked(checkout: Path) -> list[str]:
    """The files of the project, as paths in its checkout."""
    command = ["git", "-C", str(checkout), "ls-files", "-z"]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode:
        raise GitError(done.stderr.strip())
    return [f for f in done.stdout.split("\0") if f]


def _env(parent: Mapping[str, str], settings: Mapping[str, str]) -> dict[str, str]:
    kept = {k: v for k, v in parent.items() if not k.startswith("GIT_")}
    who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in _WHO}
    # Through the environment, because everybody on this machine can read a command line.
    given = {"GIT_CONFIG_COUNT": str(len(settings))} if settings else {}
    for n, (key, value) in enumerate(settings.items()):
        given |= {f"GIT_CONFIG_KEY_{n}": key, f"GIT_CONFIG_VALUE_{n}": value}
    return kept | who | given | {"GIT_TERMINAL_PROMPT": "0"}


_WHO = (("NAME", NAME), ("EMAIL", MAIL))
