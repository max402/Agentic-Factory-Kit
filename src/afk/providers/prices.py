"""List prices, to compare runs of different models. With a plan nobody pays them.

US dollars for a million tokens, from the vendors' price lists of December 2026.
"""

from dataclasses import dataclass, replace

from afk.config.machine import Provider
from afk.providers.tool import Reply, Request


@dataclass(frozen=True)
class Price:
    read: float
    cached: float  # read again from the cache
    written: float
    dearer_from: int = 0  # tokens; a request with more costs `times` as much. 0: never
    times: float = 1

    def plain(self, request: Request) -> float:
        """In dollars. Storing costs more than reading, for an hour more than for five minutes."""
        new = request.fresh + STORED * request.stored + STORED_LONG * request.stored_long
        return (request.cached * self.cached + new * self.read) / 1e6

    def reading(self, request: Request) -> float:
        dearer = self.dearer_from and request.read > self.dearer_from
        return self.plain(request) * (self.times if dearer else 1)


STORED, STORED_LONG = 1.25, 2  # times the price of reading

# By the beginning of the model's name.
PRICES = {
    "claude-opus-5-6": Price(4, 0.2, 20),
    "claude-sonnet-5-6": Price(2, 0.1, 10),
    "claude-haiku-5-5": Price(0.1, 0.01, 0.5, 100_000, 5),
    "gpt-6.3-astra": Price(8, 0.4, 40),
    "gpt-6.2-sol": Price(2, 0.1, 10),
    "grok-4.7": Price(2, 0.5, 6),
}


def price_of(model: str) -> Price | None:
    return next((p for name, p in PRICES.items() if model.startswith(name)), None)


def priced(reply: Reply, provider: Provider, model: str) -> Reply:
    """With its price. What the tool says itself is exact. Ours is a little low: no tool lists the
    requests that sum a conversation up. One that lists none at all does not say either what it
    stored in the cache, or which requests were long ones.
    """
    if provider.url:
        return replace(reply, price=0.0)
    if reply.price is not None or not (price := price_of(model)):
        return reply
    if not reply.input_tokens:
        return reply
    again = reply.cached_tokens or 0
    if reply.each:
        reading = sum(map(price.reading, reply.each))
    else:
        reading = price.plain(Request(again, 0, 0, reply.input_tokens - again))
    return replace(reply, price=reading + reply.output_tokens * price.written / 1e6)
