"""The per-epic subtree cache the epic strip reads through.

Every board render draws one chip per open epic, and a chip needs the epic's
whole subtree: one ``lithos_task_children(recursive=True, include_closed=True)``
per epic. Uncached, that read was most of production Lithos's traffic: a board
left open re-read the same 41 subtrees on every refresh, about 24,000 calls a
day (Lithos task f7b86374). Subtrees change only when a task in them does, so
what is cached is ONE ENTRY PER EPIC, holding what the strip reduces a subtree
to (:class:`EpicSubtree`) rather than the task records themselves.

- **TTL** (``[tasks].epic_cache_ttl_s``, 600 s) on a monotonic clock. It is
  the only bound on one kind of change: re-parenting a task with
  ``lithos_task_edge_upsert`` emits no event (ROADMAP ledger gap #1). 0 turns
  the cache off: every read goes upstream, and nothing is shared or kept.
- **Event eviction**, applied by the ``EventHub`` BEFORE an event reaches the
  browsers, so the reconcile that event causes reads the new subtree.
  :meth:`EpicSubtreeCache.apply_task_event` holds the rule: only events that
  can change counts or membership evict, and ``task.created`` flushes because
  its payload names no parent.
- **Live only.** Events are what keep entries current, so while the hub's
  stream is not live (``is_live``, checked on every read and every store) the
  cache neither serves nor keeps anything: a render already under way when
  the stream drops reads the rest of its subtrees upstream. The hub also
  flushes the cache when it leaves ``live``, so nothing from before an outage
  outlives it.
- **Single-flight per generation.** Concurrent renders (several tabs reconciling
  the same event) share one read. Any eviction starts a new generation: a read
  already in flight still answers its own waiters, but it is neither joined by
  a later reader nor stored, because it may describe the subtree as it was
  before the event.

A failed read is never cached, so the strip still reports it and still drops
that epic's chip rather than showing a wrong count.

Foundation module: it holds no client. The caller passes the read as a
callable, as :mod:`lithos_lens.graph_cache` does.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import NamedTuple

# Mirrors the ``[lithos-lens.tasks].epic_cache_ttl_s`` config default so a
# caller with nothing to tune gets the shipped behaviour;
# ``tests/test_epic_cache.py`` pins the two together.
DEFAULT_EPIC_CACHE_TTL_S = 600

# Ceiling on retained entries, least recently used evicted first. The working
# set is the open epics (41 on production), and each entry holds every
# descendant id, closed ones included, so the bound sits far above any real
# count. A board that outgrew it would re-read some subtrees each render
# rather than grow without limit.
MAX_EPIC_CACHE_ENTRIES = 1000

# Events that can change an epic's counts or descendant set. Claims, releases
# and findings change neither, and they are most of a busy fleet's events, so
# they evict nothing. ``task.updated`` carries only the id, and it might be a
# change of ``task_type``, which changes what counts as work.
SUBTREE_EVENT_TYPES = frozenset(
    {"task.completed", "task.cancelled", "task.reopened", "task.updated"}
)
# Lithos's ``task.created`` payload is ``{task_id, title, updated_at}``
# (lithos ``src/lithos/tools/tasks.py``, task_create and task_spawn): it does
# not say which epic gained a child, so a creation flushes every entry.
TASK_CREATED_EVENT = "task.created"


class EpicSubtree(NamedTuple):
    """What one epic's subtree reduces to: its progress counts and members.

    ``done`` and ``total`` count only workable descendants, and ``total``
    leaves cancelled ones out (see :class:`~lithos_lens.tasks.EpicRollup`).
    ``descendant_ids`` keeps EVERY descendant whatever its type or status. The
    strip needs it each render to decide whether the chip leads anywhere, and
    eviction needs it to find the epics an event's task belongs to.
    """

    done: int = 0
    total: int = 0
    cancelled: int = 0
    descendant_ids: frozenset[str] = frozenset()


#: How the cache reads one epic's subtree. The caller binds it to a client.
SubtreeFetch = Callable[[str], Awaitable[EpicSubtree]]

#: Injectable monotonic clock, in seconds. Monotonic so a wall-clock step
#: cannot stretch an entry past its TTL.
Ticks = Callable[[], float]

#: Whether the event stream that evicts entries is live. ``AppState`` binds it
#: to the hub's status.
LiveCheck = Callable[[], bool]


def _always_live() -> bool:
    return True


@dataclass(frozen=True)
class _Entry:
    subtree: EpicSubtree
    expires_at: float


@dataclass(frozen=True)
class _Flight:
    generation: int
    task: asyncio.Task[EpicSubtree]


class EpicSubtreeCache:
    """Per-epic subtrees with a TTL, single-flight reads and event eviction.

    One per process, on :class:`~lithos_lens.state.AppState` beside the hub
    that evicts from it.
    """

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_EPIC_CACHE_TTL_S,
        ticks: Ticks = time.monotonic,
        max_entries: int = MAX_EPIC_CACHE_ENTRIES,
        is_live: LiveCheck = _always_live,
    ) -> None:
        self._ttl_s = ttl_s
        self._ticks = ticks
        self._max_entries = max_entries
        self._is_live = is_live
        # Insertion order is recency order: a hit re-inserts its key.
        self._entries: dict[str, _Entry] = {}
        # The newest read of each epic. One that an eviction overtook stays
        # here until it finishes or a newer read replaces it, but its
        # generation no longer matches, so nobody joins or stores it.
        self._flights: dict[str, _Flight] = {}
        self._generation = 0
        #: Served from an entry or joined to a current read: no upstream call.
        self.hits = 0
        #: Upstream subtree reads this cache issued.
        self.misses = 0

    @property
    def size(self) -> int:
        return len(self._entries)

    def get(self, epic_id: str) -> EpicSubtree | None:
        """The live entry for ``epic_id``, or ``None`` when absent or expired."""
        entry = self._entries.get(epic_id)
        if entry is None:
            return None
        if self._ticks() >= entry.expires_at:
            del self._entries[epic_id]
            return None
        self._entries[epic_id] = self._entries.pop(epic_id)
        return entry.subtree

    async def subtree(self, epic_id: str, fetch: SubtreeFetch) -> EpicSubtree:
        """The epic's subtree, from the cache or from one shared read.

        Raises whatever ``fetch`` raises, to every reader waiting on it, and
        stores nothing. With the cache off (TTL 0) or the stream not live, the
        read is simply ``fetch``: not served, shared or kept.
        """
        if self._ttl_s <= 0 or not self._is_live():
            return await fetch(epic_id)
        cached = self.get(epic_id)
        if cached is not None:
            self.hits += 1
            return cached
        flight = self._flights.get(epic_id)
        if flight is None or flight.generation != self._generation:
            self.misses += 1
            flight = _Flight(
                self._generation,
                asyncio.create_task(
                    self._load(epic_id, fetch, self._generation),
                    name=f"epic-cache-subtree-{epic_id}",
                ),
            )
            self._flights[epic_id] = flight
        else:
            self.hits += 1
        # Shielded: one reader going away (a browser that left mid-render)
        # must not cancel the read other readers are waiting on.
        return await asyncio.shield(flight.task)

    async def _load(
        self, epic_id: str, fetch: SubtreeFetch, generation: int
    ) -> EpicSubtree:
        try:
            subtree = await fetch(epic_id)
            if generation == self._generation and self._is_live():
                self._store(epic_id, subtree)
            return subtree
        finally:
            current = self._flights.get(epic_id)
            if current is not None and current.generation == generation:
                del self._flights[epic_id]

    def _store(self, epic_id: str, subtree: EpicSubtree) -> None:
        self._entries.pop(epic_id, None)
        self._entries[epic_id] = _Entry(subtree, self._ticks() + self._ttl_s)
        while len(self._entries) > self._max_entries:
            self._entries.pop(next(iter(self._entries)))

    def apply_task_event(self, event_type: str, task_id: str) -> None:
        """Evict what one task event may have changed."""
        if event_type == TASK_CREATED_EVENT:
            self.flush()
        elif event_type in SUBTREE_EVENT_TYPES and task_id:
            self.evict_member(task_id)

    def evict_member(self, task_id: str) -> None:
        """Drop every epic that is ``task_id`` or has it as a descendant.

        A scan rather than a reverse index: the entries are the open epics,
        a few dozen set lookups per event. It also covers nested epics, since
        an inner epic's descendants are in every enclosing epic's set too.

        Every read in flight is retired as well, whichever epic it is for:
        its subtree is not known until it answers, so it cannot be cleared.
        """
        self._generation += 1
        stale = [
            epic_id
            for epic_id, entry in self._entries.items()
            if epic_id == task_id or task_id in entry.subtree.descendant_ids
        ]
        for epic_id in stale:
            del self._entries[epic_id]

    def flush(self) -> None:
        """Drop every entry and retire every read in flight.

        For ``lens.refresh`` (events were missed, so which tasks changed is
        unknown) and for ``task.created`` (the new task's parent is unknown).
        """
        self._generation += 1
        self._entries.clear()
