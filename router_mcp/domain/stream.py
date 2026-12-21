"""A place for an answer to leave before it is finished (ADR-0013).

A caller that asked for a stream wants the first words while the model is
still writing. The router's contract is the opposite on purpose: an adapter
returns one whole `RouterResponse`, and cost, the journal and the fallback
policy are all built on having it whole.

Both hold with a channel beside the return value. Whoever accepted the request
installs a sink; an adapter that can stream asks its provider for a stream,
hands every chunk to the sink as it arrives, and still returns the complete
response at the end. An adapter that cannot stream never looks here, and the
entry point sends its answer as one piece.

A ContextVar for the reason `domain/progress.py` gives: `generate(request,
model)` is one signature shared by every adapter, and a variable set by the
entry point is invisible to the ones that have nothing to say.

A chunk is the provider's own `chat.completion.chunk` object, as parsed JSON.
Only OpenAI-shaped providers stream here, so there is one shape and the entry
point relays it without rebuilding it.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Callable

Sink = Callable[[dict[str, Any]], None]

_sink: ContextVar[Sink | None] = ContextVar("stream_sink", default=None)


def set_sink(sink: Sink | None) -> Token:
    return _sink.set(sink)


def reset_sink(token: Token) -> None:
    _sink.reset(token)


def current_sink() -> Sink | None:
    """The sink of the request being served, or None when nobody is listening."""
    return _sink.get()
