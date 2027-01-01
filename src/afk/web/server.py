"""Shows the dashboard to a browser. It answers GET only, so nothing can be changed here."""

import hmac
import re
import socket
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from afk.board.reading import Changes
from afk.board.store import Board
from afk.domain.tickets import Lane
from afk.engine import screens
from afk.engine.around import Around
from afk.web import pages
from afk.web.html import Html, Part

FILES = {
    "/style.css": "text/css; charset=utf-8",
    "/live.js": "text/javascript; charset=utf-8",
}
SAFE = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self';"
    " connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
HERE = {"127.0.0.1", "::1"}
HERE_NAMES = {"127.0.0.1", "localhost"}
COOKIE = "afk"
PROJECT = "project"  # the cookie with the key of the one that is shown
YEAR = 365 * 86400
LOOK = 1.0  # seconds between two looks at the board
ALIVE = 15.0  # seconds after which a silent connection says that it is there

type Look = Callable[[], AbstractContextManager[tuple[Board, Around]]]


@dataclass(frozen=True)
class Site:
    look: Look
    board: Path
    # For the home network: everybody but this machine needs it. Empty: only this machine.
    secret: str = ""
    # All projects on this machine by their keys, this one too. Looked up anew, so none is missed.
    projects: "Callable[[], Mapping[str, Site]]" = dict

    def page(
        self, path: str, query: Mapping[str, str], projects: Sequence[str] = ()
    ) -> Html | None:
        """None: there is no such page."""
        found = re.fullmatch(r"/(decision|ticket|run)/([\w-]{1,80})", path)
        if found and found[1] != "run" and not re.fullmatch(r"\d{1,9}", found[2], re.ASCII):
            return None
        if not found and path not in {p for p, _ in (*pages.SCREENS, pages.IMPROVEMENT)}:
            return None
        with self.look() as (board, around):
            title, here, inside = (
                _one(board, around, found[1], found[2])
                if found
                else _screen(board, around, path, query)
            )
            return pages.page(screens.head(board, around), here, title, *inside, projects=projects)


def _one(board: Board, around: Around, kind: str, name: str) -> tuple[str, str, list[Part]]:
    if kind == "run":
        return f"Run {name}", "/board", pages.run(around, screens.run(around, name))
    number = int(name)
    if kind == "decision":
        said = screens.decision(board, number)
        return f"Decision {number}", "/", pages.decision(around, said)
    shown = screens.ticket(board, around, number)
    return around.name(number), "/board", pages.ticket(around, shown)


def _screen(
    board: Board, around: Around, path: str, query: Mapping[str, str]
) -> tuple[str, str, list[Part]]:
    if path == "/board":
        epic, lane = query.get("milestone", ""), query.get("lane", "")
        only = int(epic) if epic.isdecimal() else 0
        lane = lane if lane in set(Lane) else ""
        return "Board", path, pages.board(around, screens.tickets(board), only, lane)
    if path == "/factory":
        return "Factory", path, pages.factory(around, screens.factory(board, around))
    if path == "/results":
        return "Results", path, pages.results(screens.results(board, around))
    if path == pages.IMPROVEMENT[0]:
        name = pages.IMPROVEMENT[1]
        return name, path, pages.improvement(around, screens.looks(board, around))
    return "Today", path, pages.today(around, screens.today(board, around))


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], site: Site) -> None:
        super().__init__(address, Handler)
        self.site = site

    def links(self) -> list[str]:
        """For this machine and, if others may look, for them."""
        here = f"http://localhost:{self.server_port}/"
        secret = self.site.secret
        there = f"http://{socket.gethostname()}:{self.server_port}/?key={secret}"
        return [here, there] if secret else [here]


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 60

    def do_GET(self) -> None:
        asked = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(asked.query).items()}
        try:
            if not self._may_look(asked.path, query):
                return
            if asked.path == "/changes":
                self._changes()
            elif asked.path.startswith("/project/"):
                self._switch(asked.path.removeprefix("/project/"))
            elif asked.path in FILES:
                text = files("afk.web").joinpath(asked.path[1:]).read_text(encoding="utf-8")
                self._answer(HTTPStatus.OK, text, FILES[asked.path])
            else:
                self._page(asked.path, query)
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def _may_look(self, path: str, query: Mapping[str, str]) -> bool:
        """Another site may lead a browser here under its own name, so the name counts too."""
        secret = self.server.site.secret
        if self.client_address[0] in HERE:
            if urlsplit(f"//{self.headers.get('Host', '')}").hostname in HERE_NAMES:
                return True
        elif secret and _same(query.get("key", ""), secret):
            self.send_response(HTTPStatus.SEE_OTHER)
            kept = f"{COOKIE}={secret}; Max-Age={YEAR}; Path=/; HttpOnly; SameSite=Lax"
            self._heads({"Location": path if path.startswith("/") else "/", "Set-Cookie": kept})
            return False
        elif secret and _same(self._cookie(), secret):
            return True
        text = pages.problem("Not from here", "Open the link that `afk` has shown.")
        self._answer(HTTPStatus.FORBIDDEN, text)
        return False

    def _switch(self, key: str) -> None:
        if key not in self.server.site.projects():
            self._answer(HTTPStatus.NOT_FOUND, pages.problem("There is no such project", key))
            return
        self.send_response(HTTPStatus.SEE_OTHER)
        kept = f"{PROJECT}={key}; Max-Age={YEAR}; Path=/; HttpOnly; SameSite=Lax"
        self._heads({"Location": "/", "Set-Cookie": kept, "Content-Length": "0"})

    def _site(self) -> tuple[Site, list[str]]:
        """The project that was chosen, or the one that the dashboard was started for."""
        first = self.server.site
        known = first.projects()
        return known.get(self._cookie(PROJECT), first), sorted(known)

    def _cookie(self, name: str = COOKIE) -> str:
        try:
            found = SimpleCookie(self.headers.get("Cookie", "")).get(name)
        except CookieError:
            return ""
        return found.value if found else ""

    def _page(self, path: str, query: Mapping[str, str]) -> None:
        try:
            site, known = self._site()
            text = site.page(path, query, known)
        except screens.Missing as error:
            text = pages.problem("There is no such page", str(error))
            self._answer(HTTPStatus.NOT_FOUND, text)
            return
        except (ValueError, LookupError, OSError, RuntimeError) as error:
            text = pages.problem("This cannot be shown", str(error))
            self._answer(HTTPStatus.INTERNAL_SERVER_ERROR, text)
            return
        if text is None:
            text = pages.problem("There is no such page", "The address may be mistyped.")
            self._answer(HTTPStatus.NOT_FOUND, text)
            return
        self._answer(HTTPStatus.OK, text)

    def _answer(
        self, status: HTTPStatus, text: str, kind: str = "text/html; charset=utf-8"
    ) -> None:
        data = text.encode()
        self.send_response(status)
        self._heads({"Content-Type": kind, "Content-Length": str(len(data))})
        self.wfile.write(data)

    def _heads(self, heads: Mapping[str, str]) -> None:
        for name, value in {**SAFE, **heads}.items():
            self.send_header(name, value)
        self.end_headers()

    def _changes(self) -> None:
        """Stays open and says each time that the board has changed."""
        changes = Changes(self._site()[0].board)
        try:
            self.send_response(HTTPStatus.OK)
            self._heads({"Content-Type": "text/event-stream"})
            silent = ALIVE
            while True:
                if changes.any():
                    said, silent = b"data: changed\n\n", 0.0
                elif silent >= ALIVE:
                    said, silent = b": here\n\n", 0.0
                else:
                    said = b""
                if said:
                    self.wfile.write(said)
                    self.wfile.flush()
                time.sleep(LOOK)
                silent += LOOK
        finally:
            changes.close()

    def version_string(self) -> str:
        return "afk"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Nobody reads who looked at what."""


def _same(given: str, secret: str) -> bool:
    return hmac.compare_digest(given.encode(), secret.encode())
