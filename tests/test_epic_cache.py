"""The epic strip's per-epic subtree cache (Lithos task f7b86374).

Uncached, every board render read one recursive subtree per open epic, and a
board left open made that most of production's Lithos traffic. These tests pin
what the cache may and may not do: serve a subtree nothing has touched, drop
exactly the epics an event can have changed, never keep a read that an event
overtook, and never keep a failure.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

import pytest

from lithos_lens.config import DEFAULT_TASKS_EPIC_CACHE_TTL_S, load_config
from lithos_lens.config_schema import EventsConfig, LithosConfig
from lithos_lens.epic_cache import (
    DEFAULT_EPIC_CACHE_TTL_S,
    EpicSubtree,
    EpicSubtreeCache,
)
from lithos_lens.epic_strip import load_epic_rollups
from lithos_lens.errors import ConfigError
from lithos_lens.events import EventHub, LensEvent
from lithos_lens.tasks import TaskRecord


class _Ticks:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _subtree(*ids: str) -> EpicSubtree:
    return EpicSubtree(done=0, total=len(ids), descendant_ids=frozenset(ids))


class _Reads:
    """A subtree fetch that counts its calls, answering from a fixed map."""

    def __init__(self, subtrees: dict[str, EpicSubtree]) -> None:
        self.subtrees = subtrees
        self.calls: Counter[str] = Counter()

    async def __call__(self, epic_id: str) -> EpicSubtree:
        self.calls[epic_id] += 1
        return self.subtrees[epic_id]


def _read_all(cache: EpicSubtreeCache, reads: _Reads, *epic_ids: str) -> None:
    async def go() -> None:
        for epic_id in epic_ids:
            await cache.subtree(epic_id, reads)

    asyncio.run(go())


# ── the cache on its own ────────────────────────────────────────────────


def test_the_default_ttl_is_the_shipped_config_default() -> None:
    assert DEFAULT_EPIC_CACHE_TTL_S == DEFAULT_TASKS_EPIC_CACHE_TTL_S == 600


def test_a_second_read_of_an_untouched_epic_is_served_from_the_cache() -> None:
    cache = EpicSubtreeCache()
    reads = _Reads({"e1": _subtree("a", "b")})

    _read_all(cache, reads, "e1", "e1")

    assert reads.calls["e1"] == 1
    assert (cache.hits, cache.misses) == (1, 1)


def test_an_entry_is_read_again_once_its_ttl_has_passed() -> None:
    ticks = _Ticks()
    cache = EpicSubtreeCache(ttl_s=600, ticks=ticks)
    reads = _Reads({"e1": _subtree("a")})

    _read_all(cache, reads, "e1")
    ticks.now += 599
    _read_all(cache, reads, "e1")
    ticks.now += 1
    _read_all(cache, reads, "e1")

    assert reads.calls["e1"] == 2


def test_a_ttl_of_zero_turns_the_cache_off() -> None:
    """Off means off: overlapping reads are not shared either, and nothing is
    kept, so an operator opting out holds no descendant ids at all."""
    cache = EpicSubtreeCache(ttl_s=0)
    reads = _Reads({"e1": _subtree("a")})

    async def overlapping() -> None:
        await asyncio.gather(cache.subtree("e1", reads), cache.subtree("e1", reads))

    _read_all(cache, reads, "e1", "e1")
    asyncio.run(overlapping())

    assert reads.calls["e1"] == 4
    assert cache.size == 0


class _Live:
    """The hub's liveness, switched by hand."""

    def __init__(self) -> None:
        self.live = True

    def __call__(self) -> bool:
        return self.live


def test_nothing_is_served_or_kept_while_the_stream_is_down() -> None:
    live = _Live()
    cache = EpicSubtreeCache(is_live=live)
    reads = _Reads({"e1": _subtree("a"), "e2": _subtree("b")})
    _read_all(cache, reads, "e1")

    live.live = False
    _read_all(cache, reads, "e1", "e2", "e2")

    assert reads.calls == Counter({"e1": 2, "e2": 2})
    assert cache.get("e2") is None


def test_a_read_that_finishes_after_the_stream_drops_is_not_kept() -> None:
    """A render already under way when the hub disconnects: its read started
    while live, but nothing may evict what it would store, so it is not kept
    (PR #157 review, item 2)."""
    live = _Live()
    cache = EpicSubtreeCache(is_live=live)
    release = asyncio.Event()

    async def read(epic_id: str) -> EpicSubtree:
        await release.wait()
        return _subtree("a")

    async def go() -> EpicSubtree:
        pending = asyncio.create_task(cache.subtree("e1", read))
        await asyncio.sleep(0)
        live.live = False
        release.set()
        return await pending

    assert asyncio.run(go()) == _subtree("a")
    assert cache.size == 0


def test_an_event_on_a_descendant_drops_only_the_epics_it_is_under() -> None:
    cache = EpicSubtreeCache()
    # e2 is nested in e1, so its child "c" is in both subtrees.
    reads = _Reads(
        {
            "e1": _subtree("a", "e2", "c"),
            "e2": _subtree("c"),
            "e3": _subtree("z"),
        }
    )
    _read_all(cache, reads, "e1", "e2", "e3")

    cache.apply_task_event("task.completed", "c")

    assert cache.get("e1") is None
    assert cache.get("e2") is None
    assert cache.get("e3") == _subtree("z")


def test_an_event_on_the_epic_itself_drops_its_entry() -> None:
    cache = EpicSubtreeCache()
    reads = _Reads({"e1": _subtree("a")})
    _read_all(cache, reads, "e1")

    cache.apply_task_event("task.updated", "e1")

    assert cache.get("e1") is None


@pytest.mark.parametrize(
    "event_type", ["task.completed", "task.cancelled", "task.reopened", "task.updated"]
)
def test_every_event_that_can_change_a_rollup_evicts(event_type: str) -> None:
    cache = EpicSubtreeCache()
    _read_all(cache, _Reads({"e1": _subtree("a")}), "e1")

    cache.apply_task_event(event_type, "a")

    assert cache.get("e1") is None


@pytest.mark.parametrize(
    "event_type",
    ["task.claimed", "task.released", "finding.posted", "agent.registered"],
)
def test_events_that_change_no_rollup_evict_nothing(event_type: str) -> None:
    cache = EpicSubtreeCache()
    _read_all(cache, _Reads({"e1": _subtree("a")}), "e1")

    cache.apply_task_event(event_type, "a")

    assert cache.get("e1") == _subtree("a")


def test_a_created_task_flushes_every_epic_because_its_parent_is_unknown() -> None:
    cache = EpicSubtreeCache()
    _read_all(cache, _Reads({"e1": _subtree("a"), "e2": _subtree("b")}), "e1", "e2")

    cache.apply_task_event("task.created", "new-task")

    assert cache.size == 0


def test_a_failed_read_is_not_cached() -> None:
    cache = EpicSubtreeCache()
    calls = Counter[str]()

    async def failing(epic_id: str) -> EpicSubtree:
        calls[epic_id] += 1
        raise RuntimeError("lithos is down")

    async def go() -> None:
        for _ in range(2):
            with pytest.raises(RuntimeError):
                await cache.subtree("e1", failing)

    asyncio.run(go())

    assert calls["e1"] == 2
    assert cache.size == 0


def test_concurrent_readers_share_one_read() -> None:
    cache = EpicSubtreeCache()
    reads = _Reads({"e1": _subtree("a")})

    async def go() -> list[EpicSubtree]:
        return await asyncio.gather(*(cache.subtree("e1", reads) for _ in range(5)))

    results = asyncio.run(go())

    assert reads.calls["e1"] == 1
    assert results == [_subtree("a")] * 5


def test_a_read_an_event_overtook_is_neither_joined_nor_stored() -> None:
    """A read in flight when an event lands may describe the subtree before
    it. Its own reader still gets it, but a reader arriving after the event
    starts a fresh read, and only that fresh read is kept."""
    cache = EpicSubtreeCache()
    release_first = asyncio.Event()
    answers = iter([_subtree("old"), _subtree("old", "new")])
    calls = 0

    async def read(epic_id: str) -> EpicSubtree:
        nonlocal calls
        calls += 1
        answer = next(answers)
        if calls == 1:
            await release_first.wait()
        return answer

    async def go() -> tuple[EpicSubtree, EpicSubtree]:
        before = asyncio.create_task(cache.subtree("e1", read))
        await asyncio.sleep(0)
        cache.apply_task_event("task.created", "new")
        after = asyncio.create_task(cache.subtree("e1", read))
        await asyncio.sleep(0)
        release_first.set()
        return await before, await after

    first, second = asyncio.run(go())

    assert calls == 2
    assert first == _subtree("old")
    assert second == _subtree("old", "new")
    assert cache.get("e1") == _subtree("old", "new")


def test_the_least_recently_used_entry_goes_first_past_the_bound() -> None:
    cache = EpicSubtreeCache(max_entries=2)
    reads = _Reads({"e1": _subtree("a"), "e2": _subtree("b"), "e3": _subtree("c")})

    _read_all(cache, reads, "e1", "e2", "e1", "e3")

    assert cache.get("e2") is None
    assert cache.get("e1") is not None
    assert cache.get("e3") is not None


# ── the hub evicts before browsers hear ─────────────────────────────────


def test_the_hub_evicts_before_the_event_reaches_a_browser() -> None:
    hub = EventHub(EventsConfig(enabled=False), LithosConfig())
    cache = EpicSubtreeCache()
    hub.epic_cache = cache
    _read_all(cache, _Reads({"e1": _subtree("a")}), "e1")

    seen_at_delivery: list[EpicSubtree | None] = []

    async def go() -> None:
        queue = hub.subscribe()
        deliver = queue.put_nowait

        def recording(event: LensEvent) -> None:
            seen_at_delivery.append(cache.get("e1"))
            deliver(event)

        queue.put_nowait = recording  # type: ignore[method-assign]
        await hub.publish(LensEvent("ev-1", "task.completed", "a", {}))

    asyncio.run(go())

    assert seen_at_delivery == [None]


def test_a_lens_refresh_flushes_the_cache() -> None:
    hub = EventHub(EventsConfig(enabled=False), LithosConfig())
    cache = EpicSubtreeCache()
    hub.epic_cache = cache
    _read_all(cache, _Reads({"e1": _subtree("a")}), "e1")

    asyncio.run(hub.publish(LensEvent("lens.refresh:1", "lens.refresh", "", {})))

    assert cache.size == 0


def test_the_hub_flushes_the_cache_when_its_stream_is_not_live() -> None:
    """Nothing evicts while the stream is down, and the reconnect's
    lens.refresh may be deferred, so entries from before the gap must go the
    moment the hub stops being live."""
    hub = EventHub(EventsConfig(enabled=False), LithosConfig())
    cache = EpicSubtreeCache()
    hub.epic_cache = cache
    _read_all(cache, _Reads({"e1": _subtree("a")}), "e1")

    asyncio.run(hub.start())

    assert hub.status == "disabled"
    assert cache.size == 0


# ── the strip reads through it ──────────────────────────────────────────


def _task(task_id: str, *, task_type: str = "task", status: str = "open") -> TaskRecord:
    return TaskRecord(id=task_id, title=task_id, task_type=task_type, status=status)  # type: ignore[arg-type]


class _ChildrenFake:
    """The strip's narrow client: subtrees by epic, every call counted."""

    def __init__(self, children: dict[str, list[TaskRecord]]) -> None:
        self.children = children
        self.calls: Counter[str] = Counter()

    async def task_children(
        self, task_id: str, *, recursive: bool = False, include_closed: bool = False
    ) -> list[TaskRecord]:
        assert recursive and include_closed
        self.calls[task_id] += 1
        await asyncio.sleep(0)
        return self.children[task_id]

    async def task_get(self, task_id: str) -> TaskRecord:
        return _task(task_id, task_type="epic")


EPICS = [_task(f"epic-{n}", task_type="epic") for n in range(3)]
CHILDREN = {
    "epic-0": [_task("a", status="completed"), _task("b")],
    "epic-1": [_task("c")],
    "epic-2": [],
}


def _strip(fake: _ChildrenFake, cache: EpicSubtreeCache | None) -> list[str]:
    strip = asyncio.run(
        load_epic_rollups(fake, EPICS, selected="", visible_ids=None, cache=cache)
    )
    assert not strip.failed
    return [f"{r.task.id}={r.progress_label}" for r in strip.rollups]


def test_a_refresh_with_nothing_changed_reads_no_subtree() -> None:
    fake = _ChildrenFake(CHILDREN)
    cache = EpicSubtreeCache()

    first = _strip(fake, cache)
    second = _strip(fake, cache)

    assert second == first == _strip(_ChildrenFake(CHILDREN), None)
    assert sum(fake.calls.values()) == len(EPICS)


def test_an_event_under_one_epic_re_reads_that_epic_alone() -> None:
    fake = _ChildrenFake(CHILDREN)
    cache = EpicSubtreeCache()
    _strip(fake, cache)

    finished = [_task("a", status="completed"), _task("b", status="completed")]
    fake.children = {**CHILDREN, "epic-0": finished}
    cache.apply_task_event("task.completed", "b")
    labels = _strip(fake, cache)

    assert fake.calls == Counter({"epic-0": 2, "epic-1": 1, "epic-2": 1})
    assert labels[0] == "epic-0=2/2"


def test_a_failed_subtree_is_read_again_on_the_next_refresh() -> None:
    fake = _ChildrenFake(CHILDREN)
    cache = EpicSubtreeCache()
    original = fake.task_children
    failures = iter([True])

    async def flaky(task_id: str, **kwargs: bool) -> list[TaskRecord]:
        if task_id == "epic-1" and next(failures, False):
            fake.calls[task_id] += 1
            raise RuntimeError("timeout")
        return await original(task_id, **kwargs)

    fake.task_children = flaky  # type: ignore[method-assign]
    strip = asyncio.run(
        load_epic_rollups(fake, EPICS, selected="", visible_ids=None, cache=cache)
    )
    assert strip.failed
    assert "epic-1" not in [r.task.id for r in strip.rollups]

    _strip(fake, cache)

    assert fake.calls["epic-1"] == 2


# ── config ──────────────────────────────────────────────────────────────


def _load(tmp_path: Path, body: str) -> int:
    config_path = tmp_path / "lithos-lens.toml"
    config_path.write_text(
        '[lithos-lens]\nenvironment = "test"\n[lithos-lens.tasks]\n' + body
    )
    return load_config(config_path).tasks.epic_cache_ttl_s


def test_the_ttl_defaults_to_ten_minutes(tmp_path: Path) -> None:
    assert _load(tmp_path, "") == 600


def test_a_ttl_of_zero_is_accepted_as_cache_off(tmp_path: Path) -> None:
    assert _load(tmp_path, "epic_cache_ttl_s = 0\n") == 0


def test_a_negative_ttl_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="epic_cache_ttl_s"):
        _load(tmp_path, "epic_cache_ttl_s = -1\n")


def test_the_env_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITHOS_LENS_TASKS_EPIC_CACHE_TTL_S", "30")

    assert _load(tmp_path, "epic_cache_ttl_s = 900\n") == 30
