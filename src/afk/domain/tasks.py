"""A big ticket is built task by task, each in a new session, and reviewed once as a whole."""

from collections.abc import Collection, Sequence

from afk.domain.tickets import Size, Ticket

STRONG = 3  # the level of an agent that gets all that is left at once
MOST_TASKS = 10


def in_turn(ticket: Ticket) -> tuple[str, ...]:
    """The tasks that are built one after the other. Empty: the ticket is built in one go."""
    big = ticket.size is not None and ticket.size >= Size.M
    return ticket.tasks if big and len(ticket.tasks) > 1 else ()


def left(ticket: Ticket, done: Collection[str]) -> tuple[str, ...]:
    """`done`: their words, so that a changed plan keeps what is built already."""
    return tuple(t for t in in_turn(ticket) if t not in done)


def share(waiting: Sequence[str], level: int) -> tuple[str, ...]:
    """What an agent of this level gets in one session. A small one would lose the thread."""
    return tuple(waiting if level >= STRONG else waiting[:1])
