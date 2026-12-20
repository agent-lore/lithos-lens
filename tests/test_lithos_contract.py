"""Fake↔real Lithos client contract matrix (issue #28).

The fake's contract fidelity used to be maintained by hand, finding by
finding (``task_not_found``, ``doc_not_found`` for reads AND related,
``with_claims`` semantics, edge scoping…). This suite runs the same
assertions against both :class:`FakeLithosClient` and the real
:class:`LithosClient`, so a whole class of drift fails here as a matrix red
instead of being re-fixed instance by instance.

The real leg is guarded on ``LITHOS_CONTRACT_URL`` (host/CI only, per the
hermetic-gate rule), which ``make contracts-verify`` sets to staging. Without
it the leg skips and the unit run stays fully hermetic; a generic
``LITHOS_URL`` does not arm it, and production is refused before any client is
built (``tests.conftest.live_contract_url``). With it, the suite dials that
server, so only contracts that hold regardless of server data are asserted
here — coded not-found envelopes for ids nothing should ever create,
claims-presence semantics, limit bounds, and shape invariants over whatever
rows come back. Anything pinned to specific demo fixture rows lives in
``test_fake_lithos.py``.

Lithos refuses a write whose ``agent`` is not registered (``agent_not_registered``,
Lithos task 75167417), and checks that BEFORE the task id. So the real leg
registers :data:`CONTRACT_AGENT` before its first test, or every refused-write
contract below would see that code instead of ``task_not_found``. The id
carries the ``test-`` prefix the Lithos skill asks probes to use, so a sweep
can find it.

Behavior sources for the encoded contracts: lithos ``tools/tasks.py``
(task_get task_not_found; task_status empty-tasks-on-missing; task_children
empty-on-missing; task_edge_list invalid_input on a bad direction) and
``tools/read_search.py`` (lithos_read / lithos_related doc_not_found).
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

# The tools/list pagination helper lives with the snapshot script (scripts/ is
# not a package; same import pattern as test_metrics_history.py).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from lithos_lens.config import LithosConfig
from lithos_lens.fake_lithos import FakeLithosClient
from lithos_lens.lithos_client import (
    LithosClient,
    LithosClientProtocol,
    LithosToolError,
)
from lithos_lens.task_graph import BlockedTaskRecord
from lithos_lens.tasks import note_updated_sort_key
from tests.conftest import (
    CONTRACT_URL_ENV,
    CONTRACTS_DIR,
    live_contract_url,
    load_contract,
)

pytestmark = pytest.mark.anyio

# An id no real deployment should ever hold — the not-found legs of the
# matrix depend on it being absent on the live server too.
MISSING_ID = "lithos-lens-contract-suite-no-such-id"

# The agent every write below is attributed to. Registered on the real server
# before the first real-leg test (see the module docstring).
CONTRACT_AGENT = "test-lithos-lens-contract"

# The servers CONTRACT_AGENT has been registered on in this run, so it is
# registered once per run rather than once per test.
_registered_on: set[str] = set()


@pytest.fixture(params=["fake", "real"])
async def client(request: pytest.FixtureRequest) -> AsyncIterator[LithosClientProtocol]:
    """One client per matrix leg; the real leg skips unless LITHOS_CONTRACT_URL
    is set."""
    if request.param == "real":
        url = live_contract_url()
        if not url:
            pytest.skip(
                f"real-Lithos contract leg needs {CONTRACT_URL_ENV} "
                "(make contracts-verify; unit runs stay hermetic)"
            )
        # The client's own startup registration, under the suite's id: the
        # canonical lithos_agent_register request (tests/contracts/).
        real = LithosClient(LithosConfig(url=url, agent_id=CONTRACT_AGENT))
        await real.startup()
        try:
            if url not in _registered_on:
                assert await real.register_agent(), (
                    f"could not register {CONTRACT_AGENT} on {url}"
                )
                _registered_on.add(url)
            yield real
        finally:
            await real.close()
    else:
        fake = FakeLithosClient()
        try:
            yield fake
        finally:
            await fake.close()


# ── coded error envelopes ───────────────────────────────────────────────


async def test_task_get_missing_raises_coded_task_not_found(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_get(MISSING_ID)
    assert excinfo.value.code == "task_not_found"


async def test_read_note_missing_raises_coded_doc_not_found(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.read_note(MISSING_ID)
    assert excinfo.value.code == "doc_not_found"


async def test_related_missing_raises_coded_doc_not_found(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.related(MISSING_ID)
    assert excinfo.value.code == "doc_not_found"


async def test_task_edge_list_invalid_direction_raises_coded_invalid_input(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_edge_list(MISSING_ID, direction="sideways")
    assert excinfo.value.code == "invalid_input"


async def test_list_findings_malformed_since_raises_a_coded_error(
    client: LithosClientProtocol,
) -> None:
    """A malformed `since` answers a coded error, never data.

    Upstream intends invalid_input (the datetime.fromisoformat guard in
    lithos_finding_list, checked before the task id) and the fake speaks it.
    The running server, however, trips FastMCP's output-schema validation
    before that envelope can leave — lithos_finding_list's return annotation
    (dict[str, list[...]]) forbids the envelope's string fields — which the
    client surfaces as code="tool_error". Until that upstream bug is fixed,
    the strongest matrix-wide contract is: one of the two codes, and never a
    silent full/empty findings list (or a leaked JSONDecodeError)."""
    with pytest.raises(LithosToolError) as excinfo:
        await client.list_findings(MISSING_ID, since="not-a-timestamp")
    assert excinfo.value.code in {"invalid_input", "tool_error"}


# ── refused writes (T3) ─────────────────────────────────────────────────
#
# Refusals only, and only for an id nothing should ever hold: the real leg
# dials a LIVE server, so a leg that succeeded would change somebody's task
# store. A refused write changes nothing by definition, which is what makes
# these the only write contracts this matrix can state.


async def test_completing_a_missing_task_is_task_not_found_on_both_legs(
    client: LithosClientProtocol,
) -> None:
    """Complete applies only to an OPEN task and answers one code for both
    "no such task" and "not open" — the fact the write funnel's re-read
    exists to disambiguate."""
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_complete(MISSING_ID, agent=CONTRACT_AGENT)
    assert excinfo.value.code == "task_not_found"


async def test_cancelling_a_missing_task_is_task_not_found_on_both_legs(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_cancel(MISSING_ID, agent=CONTRACT_AGENT)
    assert excinfo.value.code == "task_not_found"


async def test_reopening_a_missing_task_is_task_not_found_on_both_legs(
    client: LithosClientProtocol,
) -> None:
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_reopen(MISSING_ID, agent=CONTRACT_AGENT)
    assert excinfo.value.code == "task_not_found"


async def test_an_edge_between_missing_tasks_is_task_not_found_on_both_legs(
    client: LithosClientProtocol,
) -> None:
    """A VALID edge type between two ids that do not exist: the refusal is the
    id resolution's, so both legs agree on it regardless of the order the rest
    of the validation runs in."""
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_edge_upsert(
            from_task_id=MISSING_ID,
            to_task_id=f"{MISSING_ID}-other",
            edge_type="blocks",
            agent=CONTRACT_AGENT,
        )
    assert excinfo.value.code == "task_not_found"


async def test_an_edge_write_resolves_both_ids_before_checking_the_edge(
    client: LithosClientProtocol,
) -> None:
    """A too-short self edge is the resolver's `invalid_input`, not `self_edge`:
    upstream resolves both endpoints before its type and self-edge checks, and
    the fake must refuse it the same way."""
    with pytest.raises(LithosToolError) as excinfo:
        await client.task_edge_upsert(
            from_task_id="x",
            to_task_id="x",
            edge_type="blocks",
            agent=CONTRACT_AGENT,
        )
    assert excinfo.value.code == "invalid_input"
    assert "from_task_id 'x' is too short" in str(excinfo.value)


# ── soft-missing reads (no envelope upstream) ───────────────────────────


async def test_task_status_missing_returns_none(
    client: LithosClientProtocol,
) -> None:
    """Upstream lithos_task_status answers a missing task with an empty tasks
    list (historical behaviour), which both clients surface as None."""
    assert await client.task_status(MISSING_ID) is None


async def test_task_children_missing_returns_empty(
    client: LithosClientProtocol,
) -> None:
    assert await client.task_children(MISSING_ID) == []


async def test_task_edge_list_missing_returns_empty(
    client: LithosClientProtocol,
) -> None:
    assert await client.task_edge_list(MISSING_ID) == []


async def test_list_findings_missing_returns_empty(
    client: LithosClientProtocol,
) -> None:
    assert await client.list_findings(MISSING_ID) == []


async def test_agent_info_missing_returns_none(
    client: LithosClientProtocol,
) -> None:
    """Upstream ``lithos_agent_info`` answers an unknown id with ``None`` — a
    null result over MCP, not an error envelope (unlike
    ``lithos_agent_archive``'s ``agent_not_found``). Both legs must surface it
    as ``None``: the operator-identity guard ACCEPTS an absent id and REFUSES
    an unreadable one, so a client that read this as a failure would refuse
    every new identity (§5C.5)."""
    assert await client.agent_info(MISSING_ID) is None


# ── with_claims semantics ───────────────────────────────────────────────


async def test_list_tasks_claims_presence_follows_with_claims(
    client: LithosClientProtocol,
) -> None:
    """claims is None iff claims were not requested; a tuple (possibly empty)
    when with_claims=True. The silent-default-inversion class of bug (PR #23,
    issue #24) turns exactly this contract red."""
    with_claims = await client.list_tasks(with_claims=True)
    _require_rows_on_fake_leg(client, with_claims)
    assert all(task.claims is not None for task in with_claims)
    without = await client.list_tasks()
    assert all(task.claims is None for task in without)


async def test_task_ready_claims_presence_follows_with_claims(
    client: LithosClientProtocol,
) -> None:
    with_claims = await client.task_ready(with_claims=True)
    _require_rows_on_fake_leg(client, with_claims)
    assert all(task.claims is not None for task in with_claims)
    # Lens's deliberate False default (divergent from upstream's True) must
    # hold on both legs.
    without = await client.task_ready()
    assert all(task.claims is None for task in without)


# ── shape invariants over whatever rows exist ───────────────────────────


async def test_task_ready_limit_returns_the_unlimited_prefix(
    client: LithosClientProtocol,
) -> None:
    unlimited = await client.task_ready()
    limited = await client.task_ready(limit=1)
    assert [task.id for task in limited] == [task.id for task in unlimited][:1]


async def test_task_blocked_limit_and_rows_carry_blockers(
    client: LithosClientProtocol,
) -> None:
    """Blocked means "open but not ready for a stated reason": every row is a
    BlockedTaskRecord pairing an open task with at least one blocker."""
    blocked = await client.task_blocked()
    _require_rows_on_fake_leg(client, blocked)
    for row in blocked:
        assert isinstance(row, BlockedTaskRecord)
        assert row.task.status == "open"
        assert len(row.blockers) >= 1
    limited = await client.task_blocked(limit=1)
    assert [row.task.id for row in limited] == [row.task.id for row in blocked][:1]


async def test_ready_frontier_rows_are_open(client: LithosClientProtocol) -> None:
    ready = await client.task_ready()
    _require_rows_on_fake_leg(client, ready)
    assert all(task.status == "open" for task in ready)


async def test_recent_notes_rows_are_newest_first(
    client: LithosClientProtocol,
) -> None:
    """recent_notes owns the newest-first ordering lithos_list cannot provide
    (no ordering parameter upstream — Lithos task e0e31654), so the ordering is
    a client-side contract both legs must honour over whatever rows exist."""
    rows = await client.recent_notes()
    _require_rows_on_fake_leg(client, rows)
    keys = [note_updated_sort_key(row.updated) for row in rows]
    assert keys == sorted(keys, reverse=True)
    limited = await client.recent_notes(limit=1)
    assert [row.id for row in limited] == [row.id for row in rows][:1]


async def test_list_tags_ranks_counts_and_prefix_narrows_case_insensitively(
    client: LithosClientProtocol,
) -> None:
    """lithos_tags answers every tag with a positive note count; the client
    ranks them most notes first, ties by name. A ``prefix`` keeps exactly the
    tags whose lowercased name starts with it, counts unchanged — so the
    landing's exact-key read of the active tag sees the full map's figure."""
    rows = await client.list_tags()
    _require_rows_on_fake_leg(client, list(rows))
    assert all(row.count > 0 for row in rows)
    assert list(rows) == sorted(rows, key=lambda row: (-row.count, row.tag))
    if not rows:
        return  # an empty but healthy real server: nothing to narrow
    head = rows[0].tag[:3].upper()
    narrowed = await client.list_tags(prefix=head)
    assert set(narrowed) == {
        row for row in rows if row.tag.lower().startswith(head.lower())
    }


async def test_edge_list_rows_carry_their_identity_and_honour_filters(
    client: LithosClientProtocol,
) -> None:
    """lithos_edge_list unfiltered answers the whole edge table (no limit);
    each row keeps an ``edge_<12hex>`` id, and a type + namespace filter
    answers only rows with exactly those values. Endpoint ORDER is not part
    of the contract: the inference and reinforcement writers canonicalise
    symmetric types ``from_id <= to_id``, but ``lithos_edge_upsert`` stores
    the endpoints as given, so a valid symmetric row may arrive reversed."""
    rows = await client.edge_list()
    _require_rows_on_fake_leg(client, list(rows))
    assert all(row.edge_id.startswith("edge_") for row in rows)
    if not rows:
        return  # an empty but healthy real server: nothing to filter
    probe = rows[0]
    narrowed = await client.edge_list(type=probe.type, namespace=probe.namespace)
    assert narrowed
    assert all(
        (row.type, row.namespace) == (probe.type, probe.namespace) for row in narrowed
    )
    assert await client.edge_list(type=MISSING_ID) == ()


# ── vendored-contract verification (issue #31) ──────────────────────────


async def test_vendored_contracts_match_live_tool_schemas() -> None:
    """Verify the vendored contracts themselves against the live server.

    The contracts under tests/contracts/ are the authoring-time reference for
    hermetic agents, so they need their own truth check: every contract tool
    must exist on the live server, every vendored request (canonical + named
    variants) must use only arguments the live inputSchema declares, and must
    supply everything the schema marks required. Response-shape-vs-live is
    data-dependent and deferred to the seeded-instance run (Lithos task
    c144b363).
    """
    url = live_contract_url()
    if not url:
        pytest.skip(
            f"vendored-contract verification needs {CONTRACT_URL_ENV} "
            "(make contracts-verify; unit runs stay hermetic)"
        )

    from dump_lithos_tools import (  # pyright: ignore[reportMissingImports]
        list_all_tools,
    )
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    config = LithosConfig(url=url)
    endpoint = f"{config.url.rstrip('/')}/{config.mcp_sse_path.strip('/')}"
    async with (
        sse_client(endpoint) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = await list_all_tools(session)
    live_tools = {tool.name: tool for tool in tools}  # type: ignore[attr-defined]

    problems: list[str] = []
    for path in sorted(CONTRACTS_DIR.glob("*.json")):
        if path.name.startswith("_"):
            continue
        contract = load_contract(path.stem)
        tool = contract["tool"]
        if tool not in live_tools:
            problems.append(f"{tool}: not present on the live server")
            continue
        schema = live_tools[tool].inputSchema or {}
        properties = set(schema.get("properties", {}))
        required = set(schema.get("required", []))
        requests = {
            "canonical": contract["request"]["canonical"],
            **contract["request"].get("variants", {}),
        }
        for name, args in requests.items():
            unknown = set(args) - properties
            if unknown:
                problems.append(
                    f"{tool}[{name}]: args not in live inputSchema: {sorted(unknown)}"
                )
            missing = required - set(args)
            if missing:
                problems.append(
                    f"{tool}[{name}]: live-required args missing: {sorted(missing)}"
                )
    assert not problems, (
        "vendored contracts diverge from live tools/list:\n" + "\n".join(problems)
    )


def _require_rows_on_fake_leg(client: LithosClientProtocol, rows: object) -> None:
    """Fail a for-all assertion that would pass vacuously on the fake leg.

    The fake leg always serves the demo dataset, which stocks every surface
    these tests sweep — an empty read there means the assertion exercised
    nothing. The real leg has no such guarantee (an empty but healthy server
    is a legitimate state), so it may run the for-alls over zero rows."""
    if isinstance(client, FakeLithosClient):
        assert rows, "demo dataset should make this assertion non-vacuous"
