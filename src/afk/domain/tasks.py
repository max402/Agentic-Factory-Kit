"""A ticket is built in one session, with all its tasks. They are ticked once they are built."""

from collections.abc import Collection

from afk.domain.tickets import Size, Ticket

MOST_TASKS = 10


def ticked(ticket: Ticket) -> tuple[str, ...]:
    """The tasks of a big ticket, which the board ticks. A small one has only points to do."""
    big = ticket.size is not None and ticket.size >= Size.M
    return ticket.tasks if big and len(ticket.tasks) > 1 else ()


def left(ticket: Ticket, done: Collection[str]) -> tuple[str, ...]:
    """`done`: their words, so that a changed plan keeps what is built already."""
    return tuple(t for t in ticked(ticket) if t not in done)
