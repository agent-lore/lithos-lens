"""Vendored Lithos contract guardrail (issue #31).

Three pipeline PRs in a row (#23/#26/#30) invented a Lithos payload shape and
passed green because the client, the fake, and the tests were authored against
each other. The vendored contracts under ``tests/contracts/`` break that
self-reference, and this module enforces them:

1. **Coverage** (static, mirrors ``test_config_env_prefix.py``): every tool
   name the client passes to ``_call_tool`` has a contract file, every
   contract file names a tool the client actually calls, and every
   ``_call_tool`` invocation uses a string-literal name (a dynamic name would
   be invisible to this guardrail, so it is rejected outright).
2. **Round-trip, both directions of the wire**: each contract's canonical
   request is bound to a real client call whose recorded outbound arguments
   must equal ``request.canonical`` exactly (an invented request argument —
   PR #26's phantom ``agent_id`` — fails here), and the canonical success
   payload fed back through that call must normalize into the full expected
   records, field for field.
3. **Coded errors**: every error envelope a contract documents surfaces as a
   ``LithosToolError`` carrying that envelope's code.

Scope boundary: the round-trip guarantee covers every field the Lens records
expose. Payload fields Lens deliberately does not model (e.g. ``lithos_read``'s
``links`` / ``truncated`` / ``retrieval_count``) are outside it — the contract
still documents them for authoring, but no Lens record carries them.

``health()`` is out of scope: it probes the plain HTTP ``/health`` endpoint,
not an MCP tool. Underscore-prefixed files in the contracts dir (e.g. the
advisory ``_tools_snapshot.json``) are not contracts.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from lithos_lens.config import LithosConfig
from lithos_lens.fake_lithos import FakeLithosClient
from lithos_lens.knowledge import RelatedNeighborhood, RelatedRef
from lithos_lens.knowledge_edge_evidence import EdgeEvidence, EdgeWhy, provenance_label
from lithos_lens.knowledge_edge_types import EdgeDirection, direction_of
from lithos_lens.knowledge_edges import KnowledgeEdge
from lithos_lens.knowledge_search import SearchResult
from lithos_lens.knowledge_tags import TagCount
from lithos_lens.lithos_client import (
    LithosClient,
    LithosClientProtocol,
    LithosToolError,
)
from lithos_lens.note_writes import NoteUpdateResult
from lithos_lens.task_graph import BlockedTaskRecord, BlockerRecord, EdgeRecord
from lithos_lens.task_writes import (
    TaskCancelResult,
    TaskCompleteResult,
    TaskCreateResult,
    TaskEdgeUpsertResult,
    TaskReopenResult,
    normalize_task_create,
)
from lithos_lens.tasks import (
    AgentRecord,
    ClaimRecord,
    FindingRecord,
    NoteRecord,
    NoteSummary,
    TaskRecord,
    TaskStatusRecord,
)
from tests.conftest import CONTRACTS_DIR, load_contract

REPO_ROOT = Path(__file__).resolve().parents[1]
#: Every module whose ``self._call_tool(...)`` calls make up the client's tool
#: surface: the typed methods, the five writes mixed into them (T3), and the
#: knowledge-graph reads (K2).
CLIENT_SOURCES = tuple(
    REPO_ROOT / "src" / "lithos_lens" / name
    for name in ("lithos_client.py", "lithos_writes.py", "lithos_graph_reads.py")
)

#: The ONE ``(tool, response variant)`` whose vendored payload is a bare JSON
#: ``null``: ``lithos_agent_info`` answers an unknown id with ``None`` instead
#: of an error envelope (PRD clarification 2). Named as a pair so the
#: exemption cannot spread to a contract that merely has a variant called
#: "absent".
NULL_RESPONSE_VARIANT = ("lithos_agent_info", "absent")


def _call_tool_name_nodes() -> list[ast.expr | None]:
    """The name argument node of every ``self._call_tool(...)`` invocation."""
    nodes: list[ast.expr | None] = []
    for node in (
        node
        for path in CLIENT_SOURCES
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
    ):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_call_tool"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        ):
            if node.args:
                nodes.append(node.args[0])
            else:
                keyword = next((k for k in node.keywords if k.arg == "name"), None)
                nodes.append(keyword.value if keyword else None)
    return nodes


def _client_tool_names() -> set[str]:
    """Tool-name string literals passed to ``self._call_tool(...)``."""
    return {
        node.value
        for node in _call_tool_name_nodes()
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def _contract_tools() -> set[str]:
    return {
        path.stem
        for path in CONTRACTS_DIR.glob("*.json")
        if not path.name.startswith("_")
    }


# ── coverage: client ↔ contracts, both directions ───────────────────────


def test_every_call_tool_name_is_a_string_literal() -> None:
    """A dynamic tool name would be invisible to this guardrail — forbid it."""
    dynamic = [
        ast.dump(node) if node is not None else "<missing name argument>"
        for node in _call_tool_name_nodes()
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str))
    ]
    assert not dynamic, (
        f"_call_tool must be invoked with a string-literal tool name so the "
        f"contract coverage check can see it; found: {dynamic}"
    )


def test_every_client_tool_has_a_contract() -> None:
    missing = _client_tool_names() - _contract_tools()
    assert not missing, (
        f"Lithos tools called by the client without a vendored contract: "
        f"{sorted(missing)}. Add tests/contracts/<tool>.json (transcribed from "
        f"the Lithos source — see tests/contracts/README.md) in the same PR."
    )


def test_every_contract_names_a_called_tool() -> None:
    orphans = _contract_tools() - _client_tool_names()
    assert not orphans, (
        f"Contract files without a matching _call_tool user: {sorted(orphans)}. "
        f"Remove them or wire up the client method."
    )


@pytest.mark.parametrize("tool", sorted(_contract_tools()))
def test_contract_file_is_well_formed(tool: str) -> None:
    """Every field documented in tests/contracts/README.md, with its type."""
    contract = load_contract(tool)
    assert contract["tool"] == tool, "tool field must equal the filename stem"

    version = contract["lithos_version"]
    assert isinstance(version, str) and version, "lithos_version pin is required"

    source = contract["source"]
    assert isinstance(source, list) and source, "source citation list is required"
    assert all(isinstance(entry, str) and entry for entry in source)

    request = contract["request"]
    assert isinstance(request["canonical"], dict)
    assert isinstance(request.get("notes", ""), str)
    request_variants = request.get("variants", {})
    assert isinstance(request_variants, dict)
    assert all(isinstance(args, dict) for args in request_variants.values())

    responses = contract["responses"]
    assert isinstance(responses["success"], dict)
    response_variants = responses.get("variants", {})
    assert isinstance(response_variants, dict)
    # A variant is an object, with ONE exemption, named by tool AND variant:
    # ``lithos_agent_info``'s absent answer is a bare JSON ``null`` rather than
    # an error envelope, and that wire shape is exactly what the client has to
    # map (PRD clarification 2). Vendoring it as ``null`` is the point;
    # wrapping it in an object would record a payload the server never sends.
    # Scoped rather than global so a null that lands in any OTHER contract —
    # where most variants are never round-tripped — is still caught here.
    for name, payload in response_variants.items():
        if (tool, name) == NULL_RESPONSE_VARIANT:
            assert payload is None, (
                f"{tool}.responses.variants.{name} is the vendored null wire "
                f"shape; it must stay null"
            )
            continue
        assert isinstance(payload, dict), (
            f"{tool}.responses.variants.{name} must be an object "
            f"(only {NULL_RESPONSE_VARIANT} may be null)"
        )
    errors = responses.get("errors", [])
    assert isinstance(errors, list)
    for envelope in errors:
        assert envelope.get("status") == "error"
        assert isinstance(envelope.get("code"), str) and envelope["code"]
        assert isinstance(envelope.get("message"), str) and envelope["message"]

    assert isinstance(contract["observed_divergences"], str)


# ── the inventory: what each contract must CONTAIN, stated here ─────────
#
# `test_contract_file_is_well_formed` only checks the SHAPE of whatever a file
# happens to carry, and `_error_cases()` sweeps exactly the envelopes present —
# so deleting edge `cycle`, or create's `task_not_found`, would leave the suite
# green. These tables are the independent expectation that closes that: the
# required legs are written HERE, from the slice's acceptance criteria and the
# live-probed envelopes, and a contract that loses one fails.
#
# Deliberately not exhaustive: a contract may document MORE than its row (an
# extra variant, a second message for one code). The rows are the floor.
REQUIRED_ENVELOPES: dict[str, set[tuple[str, str]]] = {
    # Each entry is (code, a phrase from that envelope's message) — one entry
    # per distinct SCENARIO, because several scenarios share a code. Checking
    # codes alone let four of create's five `invalid_input` legs be deleted
    # with the table still satisfied.
    "lithos_task_complete": {
        # One code for "missing" AND "not open" (T3 D6) …
        ("task_not_found", "not in an open state"),
        # Raised only for a `receipt_id`, which Lens never sends — vendored
        # because the tool can raise it.
        ("receipt_not_found", "not found or does not belong to task"),
        # … and the three the shared id resolver owns.
        ("invalid_input", "is too short"),
        ("task_not_found", "No task matches id prefix"),
        ("ambiguous_id_prefix", "is ambiguous"),
    },
    "lithos_task_reopen": {
        ("task_not_found", "not found."),
        ("task_not_resolved", "is already open; nothing to reopen"),
        ("invalid_input", "is too short"),
        ("task_not_found", "No task matches id prefix"),
        ("ambiguous_id_prefix", "is ambiguous"),
    },
    "lithos_task_cancel": {
        ("task_not_found", "already closed"),
        ("invalid_input", "is too short"),
        ("task_not_found", "No task matches id prefix"),
        ("ambiguous_id_prefix", "is ambiguous"),
    },
    "lithos_task_create": {
        # Two codes of their own, which earlier passes of this slice both
        # mis-recorded as `invalid_input`.
        ("invalid_task_type", "is not accepted in this phase"),
        ("invalid_metadata_key", "['depends_on']"),
        ("invalid_metadata_key", "['blocked_on']"),
        # The gate rules, which really are `invalid_input`.
        ("invalid_input", "requires metadata.gate_type"),
        ("invalid_input", "metadata.ready_at (ISO datetime), got None"),
        ("invalid_input", "metadata.ready_at (ISO datetime), got 'soon'"),
        ("invalid_input", "is too short"),
        ("task_not_found", "No task matches id prefix"),
        ("ambiguous_id_prefix", "is ambiguous"),
        # A FULL id the resolver hands through reaches create's own existence
        # check, which words it per argument.
        ("task_not_found", "depends_on references nonexistent task(s): ["),
        ("task_not_found", "parent_task_id references nonexistent task: "),
    },
    "lithos_task_edge_upsert": {
        ("invalid_edge_type", "is not accepted in this phase"),
        ("self_edge", "cannot connect a task to itself"),
        # One per endpoint, both ways a resolver can refuse one.
        ("invalid_input", "from_task_id"),
        ("invalid_input", "to_task_id"),
        ("task_not_found", "No task matches id prefix 'influx-nope' (from_task_id)"),
        ("task_not_found", "No task matches id prefix 'influx-nope' (to_task_id)"),
        ("task_not_found", "edge references nonexistent task(s)"),
        ("ambiguous_id_prefix", "is ambiguous"),
        ("not_a_gate", "requires the from_task"),
        ("cycle", "would create a dependency cycle: "),
        ("cycle", "would create a hierarchy cycle: "),
        # The a4d2d62 wording, which names no removal tool — a newer server's
        # does (`observed_divergences`), and must not replace it here.
        (
            "parent_exists",
            "a task may have at most one parent. Remove the existing parent_child "
            "edge before re-parenting.",
        ),
    },
    # The read side, so its legs cannot quietly vanish either. `task_get`
    # resolves a prefix through the shared resolver (T3-W8's confirm step
    # types one), so it documents the resolver's three refusals too.
    "lithos_task_get": {
        ("task_not_found", "not found."),
        ("invalid_input", "task_id 'infl' is too short"),
        ("task_not_found", "No task matches id prefix 'influx-nope' (task_id)"),
        ("ambiguous_id_prefix", "(task_id) is ambiguous"),
    },
    "lithos_task_ready": {("invalid_input", "")},
    "lithos_task_blocked": {("invalid_input", "")},
    "lithos_task_edge_list": {("invalid_input", "")},
    "lithos_read": {("doc_not_found", "")},
    "lithos_related": {("doc_not_found", "")},
    # The id filters resolve a note prefix leniently: an unmatched one filters
    # literally, an AMBIGUOUS one is refused (resolve_id_lenient).
    "lithos_edge_list": {("ambiguous_id_prefix", "is ambiguous")},
    "lithos_finding_list": {("invalid_input", "")},
    # The feedback write (K4). Two not-found messages under one code: the
    # resolver's for an id that matches nothing, and the update's own for a
    # note deleted between that resolution and the write.
    "lithos_note_update": {
        ("note_not_found", "Document not found: "),
        ("note_not_found", " not found"),
        ("invalid_input", "is too short"),
        ("invalid_input", "At least one of title, tags, status, or metadata"),
        ("ambiguous_id_prefix", "is ambiguous"),
    },
}

#: Response variants a contract must keep, by name — each one is a payload
#: shape a slice reasons about (an empty release list, a cancelled reopen that
#: re-blocks nobody, a create with no links). Each is ROUND-TRIPPED below, not
#: merely present.
REQUIRED_RESPONSE_VARIANTS: dict[str, set[str]] = {
    # The over-bound table's filtered read, and a filter matching nothing.
    "lithos_edge_list": {"filtered", "empty"},
    "lithos_task_complete": {"nothing_released"},
    "lithos_task_reopen": {"cancelled_reopen"},
    "lithos_task_create": {"no_links"},
    # An ingested note: a string source_url and Influx's archive-outcome tags,
    # which the note page's source line and archive notice are built from.
    "lithos_read": {"influx_archive_terminal"},
    # A stale expected_version: an ANSWER with its own top-level status, not
    # an error envelope — the feedback write re-reads and retries on it.
    "lithos_note_update": {"version_conflict"},
}

#: The EXACT key set of each canonical success payload. Exact rather than a
#: subset, so an invented field fails here too — the round-trip below cannot
#: catch one, because it builds its expectation from this same JSON.
REQUIRED_SUCCESS_KEYS: dict[str, set[str]] = {
    "lithos_task_complete": {"success", "task_id", "title", "updated_at", "unblocked"},
    "lithos_task_reopen": {"success", "task_id", "title", "updated_at", "reblocked"},
    "lithos_task_cancel": {"success", "task_id", "title", "updated_at"},
    # NO `success`: create does not send one (the minted id is the signal).
    "lithos_task_create": {
        "task_id",
        "title",
        "updated_at",
        "depends_on",
        "parent_task_id",
    },
    "lithos_task_edge_upsert": {
        "success",
        "from_task_id",
        "from_title",
        "to_task_id",
        "to_title",
    },  # The one container key; a tag map is its only content.
    "lithos_tags": {"tags"},
    # The one container key: no limit, offset, order or total beside it.
    "lithos_edge_list": {"results"},
    # `status` is the success signal ("updated"); no `success` flag.
    "lithos_note_update": {"status", "id", "title", "path", "version", "warnings"},
}


@pytest.mark.parametrize("tool", sorted(REQUIRED_ENVELOPES))
def test_contract_documents_every_required_error_envelope(tool: str) -> None:
    documented = [
        (envelope["code"], envelope["message"])
        for envelope in load_contract(tool)["responses"]["errors"]
    ]
    missing = [
        required
        for required in sorted(REQUIRED_ENVELOPES[tool])
        if not any(
            code == required[0] and required[1] in message
            for code, message in documented
        )
    ]
    assert not missing, (
        f"{tool}.json no longer documents {missing}. Every scenario the tool can "
        f"refuse must be vendored — the error mapper has a row for each, and a "
        f"deleted envelope silently removes its leg from the sweep below."
    )


@pytest.mark.parametrize("tool", sorted(REQUIRED_RESPONSE_VARIANTS))
def test_contract_keeps_every_required_response_variant(tool: str) -> None:
    documented = set(load_contract(tool)["responses"].get("variants", {}))
    missing = REQUIRED_RESPONSE_VARIANTS[tool] - documented
    assert not missing, f"{tool}.json lost response variant(s) {sorted(missing)}"


@pytest.mark.parametrize("tool", sorted(REQUIRED_SUCCESS_KEYS))
def test_contract_success_payload_has_exactly_the_expected_keys(tool: str) -> None:
    payload = load_contract(tool)["responses"]["success"]
    assert set(payload) == REQUIRED_SUCCESS_KEYS[tool]


def test_create_success_payload_carries_no_success_flag() -> None:
    """Named on its own because it is a transcription bug this slice MADE.

    `lithos_task_create` answers "Dict with task_id, title, updated_at, and the
    resolved depends_on / parent_task_id when supplied" — no `success`. The
    first pass vendored one anyway, and `bool(payload["success"])` then made
    every successful create normalize to success=False.
    """
    payload = load_contract("lithos_task_create")["responses"]["success"]
    assert "success" not in payload
    result = normalize_task_create(payload)
    assert result.success is True
    assert result.task_id == payload["task_id"]


def _ambiguous_envelopes() -> list[tuple[str, dict[str, Any]]]:
    """Every vendored `ambiguous_id_prefix` envelope, whichever tool raises it."""
    return [
        (tool, envelope)
        for tool in sorted(_contract_tools())
        for envelope in load_contract(tool)["responses"].get("errors", [])
        if envelope["code"] == "ambiguous_id_prefix"
    ]


def test_every_tool_that_resolves_an_id_vendors_an_ambiguous_envelope() -> None:
    """All five writes share the resolver, so all five document its refusal —
    and so does ``lithos_task_get``, which the relation confirm step resolves
    a typed prefix with (T3-W8, D8). ``lithos_edge_list`` resolves its
    ``from_id`` / ``to_id`` filters through the note resolver, which refuses
    an ambiguous prefix the same way (K2 S1), and so does
    ``lithos_note_update`` (K4), whose ``id`` goes through the same resolver."""
    assert {tool for tool, _ in _ambiguous_envelopes()} == {
        "lithos_edge_list",
        "lithos_note_update",
        "lithos_task_get",
        "lithos_task_complete",
        "lithos_task_reopen",
        "lithos_task_cancel",
        "lithos_task_create",
        "lithos_task_edge_upsert",
    }


@pytest.mark.parametrize(
    ("tool", "envelope"),
    _ambiguous_envelopes(),
    ids=[tool for tool, _ in _ambiguous_envelopes()],
)
def test_ambiguous_prefix_candidates_are_id_title_records(
    tool: str, envelope: dict[str, Any]
) -> None:
    """The candidate SHAPE, stated here rather than taken from the file.

    Upstream answers `{id, title}` records (probed live); a list of bare id
    strings — what the first pass of this slice vendored — would render a
    chooser with no titles in it. Swept over EVERY tool that documents the
    code, so removing `candidates` from any one of them fails.
    """
    assert envelope["candidates"], "an ambiguous prefix names its candidates"
    assert len(envelope["candidates"]) <= 5, "upstream caps the candidate list at 5"
    for candidate in envelope["candidates"]:
        assert isinstance(candidate, dict), "candidates are records, not id strings"
        assert set(candidate) == {"id", "title"}
        assert all(isinstance(value, str) and value for value in candidate.values())


# ── round-trip: canonical requests out, canonical payloads back ─────────


class _RecordingStubClient(LithosClient):
    """Real client with the transport stubbed: records every outbound
    ``(tool, arguments)`` pair and serves one canned payload back."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(LithosConfig(agent_id="lithos-lens"))
        self._payload = payload
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call_tool(  # type: ignore[override]
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((name, arguments))
        return self._payload


def _run(
    payload: dict[str, Any], call: Callable[[LithosClient], Awaitable[Any]]
) -> tuple[Any, list[tuple[str, dict[str, Any]]]]:
    client = _RecordingStubClient(payload)

    async def _driver() -> Any:
        try:
            return await call(client)
        finally:
            await client.close()

    return asyncio.run(_driver()), client.calls


# Expected records built field-by-field from the contract JSON. The explicit
# None→"" conversions document the client's normalization policy; a normalizer
# dropping a field (or reading an invented alias) breaks full equality.


def _expected_task(raw: dict[str, Any]) -> TaskRecord:
    claims = None
    if "claims" in raw:
        claims = tuple(
            ClaimRecord(
                agent=claim["agent"],
                aspect=claim["aspect"],
                expires_at=claim["expires_at"],
            )
            for claim in raw["claims"]
        )
    return TaskRecord(
        id=raw["id"],
        title=raw["title"],
        description=raw["description"],
        status=raw["status"],
        created_by=raw["created_by"],
        created_at=raw["created_at"],
        tags=tuple(raw["tags"]),
        metadata=raw["metadata"],
        outcome=raw["outcome"] or "",
        task_type=raw["task_type"],
        resolved_at=raw["resolved_at"] or "",
        claims=claims,
    )


def _check_task_list(result: Any, success: dict[str, Any]) -> None:
    assert result == [_expected_task(raw) for raw in success["tasks"]]


def _check_blocked(result: Any, success: dict[str, Any]) -> None:
    assert result == [
        BlockedTaskRecord(
            task=_expected_task(raw),
            blockers=tuple(
                BlockerRecord(
                    kind=blocker["kind"],
                    task_id=blocker["task_id"],
                    type=blocker["type"],
                    status=blocker["status"],
                    message=blocker["message"],
                )
                for blocker in raw["blockers"]
            ),
        )
        for raw in success["tasks"]
    ]


def _check_task_get(result: Any, success: dict[str, Any]) -> None:
    assert result == _expected_task(success["task"])


def _check_edges(result: Any, success: dict[str, Any]) -> None:
    assert result == [
        EdgeRecord(
            from_task_id=raw["from_task_id"],
            to_task_id=raw["to_task_id"],
            type=raw["type"],
            direction=raw["direction"],
            metadata=raw["metadata"],
            created_by=raw["created_by"],
            created_at=raw["created_at"],
        )
        for raw in success["edges"]
    ]


def _check_task_status(result: Any, success: dict[str, Any]) -> None:
    raw = success["tasks"][0]
    assert result == TaskStatusRecord(
        id=raw["id"],
        title=raw["title"],
        status=raw["status"],
        claims=tuple(
            ClaimRecord(
                agent=claim["agent"],
                aspect=claim["aspect"],
                expires_at=claim["expires_at"],
            )
            for claim in raw["claims"]
        ),
        metadata=raw["metadata"],
    )


def _check_findings(result: Any, success: dict[str, Any]) -> None:
    # task_id is not in the wire payload; the client stamps the requested id.
    assert result == [
        FindingRecord(
            id=raw["id"],
            task_id="influx-ingest-cutover",
            agent=raw["agent"],
            summary=raw["summary"],
            knowledge_id=raw["knowledge_id"],
            created_at=raw["created_at"],
        )
        for raw in success["findings"]
    ]


def _check_agents(result: Any, success: dict[str, Any]) -> None:
    assert result == [
        AgentRecord(
            id=raw["id"],
            name=raw["name"],
            type=raw["type"],
            last_seen_at=raw["last_seen_at"],
        )
        for raw in success["agents"]
    ]


def _expected_note(success: dict[str, Any]) -> NoteRecord:
    # NoteRecord's tags come from metadata.tags (no top-level tags on reads);
    # links/truncated/retrieval_count are deliberately not modeled by Lens.
    return NoteRecord(
        id=success["id"],
        title=success["title"],
        content=success["content"],
        tags=tuple(success["metadata"]["tags"]),
        metadata=success["metadata"],
        frontmatter_title=success["title"],
    )


def _check_note(result: Any, success: dict[str, Any]) -> None:
    assert result == _expected_note(success)


def _check_related(result: Any, success: dict[str, Any]) -> None:
    def _refs(entries: list[dict[str, Any]]) -> tuple[RelatedRef, ...]:
        return tuple(RelatedRef(id=raw["id"], title=raw["title"]) for raw in entries)

    def _why(raw: dict[str, Any]) -> EdgeWhy:
        # `evidence` is a JSON string (an inferred edge's three keys) or null.
        evidence = None
        if raw["evidence"] is not None:
            parsed = json.loads(raw["evidence"])
            evidence = EdgeEvidence(
                rationale=parsed["rationale"],
                model=parsed["model"],
                confidence=parsed["confidence"],
            )
        return EdgeWhy(
            provenance=provenance_label(
                raw["provenance_type"], raw["provenance_actor"]
            ),
            evidence=evidence,
        )

    def _edge_ref(raw: dict[str, Any], direction: str) -> RelatedRef:
        # The ref keeps the OPPOSITE endpoint by direction (§6.5); a null
        # conflict_state reads as "none".
        return RelatedRef(
            id=raw["to_id"] if direction == "outgoing" else raw["from_id"],
            edge_type=raw["type"],
            weight=raw["weight"],
            direction=direction,
            conflict_state=raw["conflict_state"] or "",
            why=_why(raw),
            edge_id=raw["edge_id"],
        )

    assert result == RelatedNeighborhood(
        links=_refs(success["links"]["outgoing"]),
        backlinks=_refs(success["links"]["incoming"]),
        sources=_refs(success["provenance"]["sources"]),
        derived=_refs(success["provenance"]["derived"]),
        unresolved=tuple(success["provenance"]["unresolved_sources"]),
        edges=tuple(_edge_ref(raw, "outgoing") for raw in success["edges"]["outgoing"])
        + tuple(_edge_ref(raw, "incoming") for raw in success["edges"]["incoming"]),
    )


def _expected_knowledge_edges(payload: dict[str, Any]) -> tuple[KnowledgeEdge, ...]:
    # Every one of the twelve columns, NULLs kept as None (not ""): a None
    # conflict_state is how an unresolved contradiction is told apart.
    return tuple(
        KnowledgeEdge(
            edge_id=raw["edge_id"],
            from_id=raw["from_id"],
            to_id=raw["to_id"],
            type=raw["type"],
            weight=raw["weight"],
            namespace=raw["namespace"],
            created_at=raw["created_at"],
            updated_at=raw["updated_at"],
            provenance_actor=raw["provenance_actor"],
            provenance_type=raw["provenance_type"],
            evidence=raw["evidence"],
            conflict_state=raw["conflict_state"],
        )
        for raw in payload["results"]
    )


def _check_edge_list(result: Any, success: dict[str, Any]) -> None:
    assert result == _expected_knowledge_edges(success)


def _check_note_summaries(result: Any, success: dict[str, Any]) -> None:
    assert result == [
        NoteSummary(
            id=raw["id"],
            title=raw["title"],
            path=raw["path"],
            updated=raw["updated"],
            tags=tuple(raw["tags"]),
        )
        for raw in success["items"]
    ]


def _check_search_results(result: Any, success: dict[str, Any]) -> None:
    assert result == [
        SearchResult(
            id=raw["id"],
            title=raw["title"],
            path=raw["path"],
            snippet=raw["snippet"],
            updated=raw["updated_at"],
            score=raw["score"],
        )
        for raw in success["results"]
    ]


def _expected_tags(payload: dict[str, Any]) -> tuple[TagCount, ...]:
    # Most notes first, ties by name: the vendored map is deliberately in
    # neither order and carries a tie (12/12), so passing the map through
    # unsorted — or sorting by one key — fails.
    return tuple(
        TagCount(tag=tag, count=count)
        for tag, count in sorted(
            payload["tags"].items(), key=lambda item: (-item[1], item[0])
        )
    )


def _check_tags(result: Any, success: dict[str, Any]) -> None:
    assert result == _expected_tags(success)


# ── write results ───────────────────────────────────────────────────────
#
# `unblocked` / `reblocked` / `depends_on` are lists of task IDS upstream, so
# the expected records carry ids: a normalizer that invented records (or
# dropped the list) fails here.


def _check_complete(result: Any, success: dict[str, Any]) -> None:
    assert result == TaskCompleteResult(
        success=success["success"],
        task_id=success["task_id"],
        title=success["title"],
        updated_at=success["updated_at"],
        unblocked=tuple(success["unblocked"]),
    )


def _check_reopen(result: Any, success: dict[str, Any]) -> None:
    assert result == TaskReopenResult(
        success=success["success"],
        task_id=success["task_id"],
        title=success["title"],
        updated_at=success["updated_at"],
        reblocked=tuple(success["reblocked"]),
    )


def _check_cancel(result: Any, success: dict[str, Any]) -> None:
    assert result == TaskCancelResult(
        success=success["success"],
        task_id=success["task_id"],
        title=success["title"],
        updated_at=success["updated_at"],
    )


def _check_create(result: Any, success: dict[str, Any]) -> None:
    assert result == TaskCreateResult(
        # DERIVED, not read: create's payload carries no `success` key.
        success=True,
        task_id=success["task_id"],
        title=success["title"],
        updated_at=success["updated_at"],
        depends_on=tuple(success["depends_on"]),
        parent_task_id=success["parent_task_id"],
    )


def _check_note_update(result: Any, success: dict[str, Any]) -> None:
    assert result == NoteUpdateResult(
        status=success["status"],
        note_id=success["id"],
        title=success["title"],
        path=success["path"],
        version=success["version"],
        current_version=None,
        message="",
    )


#: The feedback write's canonical request, as vendored: the Influx note's tags
#: with the verdict appended, sent with the version the read returned.
_NOTE_UPDATE_REQUEST = load_contract("lithos_note_update")["request"]["canonical"]


def _check_edge_upsert(result: Any, success: dict[str, Any]) -> None:
    assert result == TaskEdgeUpsertResult(
        success=success["success"],
        from_task_id=success["from_task_id"],
        from_title=success["from_title"],
        to_task_id=success["to_task_id"],
        to_title=success["to_title"],
    )


def _check_agent_info(result: Any, success: dict[str, Any]) -> None:
    # Fed the WHOLE canonical payload (first_seen_at, archived_at and metadata
    # included), and expected to normalize into the subset Lens models — the
    # documented round-trip scope boundary (tests/contracts/README.md). The
    # unmodelled fields must neither appear on the record nor break the parse.
    assert set(success) == {
        "id",
        "name",
        "type",
        "first_seen_at",
        "last_seen_at",
        "archived_at",
        "metadata",
    }, "the vendored success payload must stay the tool's full response"
    assert result == AgentRecord(
        id=success["id"],
        name=success["name"],
        type=success["type"],
        last_seen_at=success["last_seen_at"],
    )


def _check_register(result: Any, success: dict[str, Any]) -> None:
    assert result is True


def _check_stats(result: Any, success: dict[str, Any]) -> None:
    assert result == success


# tool → (client call, full-field normalization check). Each call is written
# so its OUTBOUND arguments equal the contract's request.canonical exactly —
# test_canonical_request_and_payload_round_trip asserts both directions.
# test_round_trip_table_covers_every_contract forces a new entry here
# whenever a contract (and hence a client tool) is added.
TOOL_SPECS: dict[
    str,
    tuple[
        Callable[[LithosClient], Awaitable[Any]],
        Callable[[Any, dict[str, Any]], None],
    ],
] = {
    "lithos_agent_register": (lambda c: c.register_agent(), _check_register),
    "lithos_task_list": (
        lambda c: c.list_tasks(
            agent="planner",
            status="open",
            tags=["project:influx"],
            since="2026-08-01T00:00:00+00:00",
        ),
        _check_task_list,
    ),
    "lithos_task_ready": (
        lambda c: c.task_ready(limit=500, project="influx", tags=["area:data"]),
        _check_task_list,
    ),
    "lithos_task_blocked": (
        lambda c: c.task_blocked(limit=500, project="influx", tags=["area:data"]),
        _check_blocked,
    ),
    "lithos_task_get": (
        lambda c: c.task_get("influx-ingest-cutover"),
        _check_task_get,
    ),
    "lithos_task_children": (
        lambda c: c.task_children("influx-epic", recursive=True, include_closed=True),
        _check_task_list,
    ),
    "lithos_task_edge_list": (
        lambda c: c.task_edge_list("influx-ingest-cutover", types=["blocks"]),
        _check_edges,
    ),
    "lithos_task_status": (
        lambda c: c.task_status("influx-ingest-cutover"),
        _check_task_status,
    ),
    "lithos_finding_list": (
        lambda c: c.list_findings(
            "influx-ingest-cutover", since="2026-08-01T00:00:00+00:00"
        ),
        _check_findings,
    ),
    "lithos_task_complete": (
        lambda c: c.task_complete(
            "influx-gate-human", agent="dave", outcome="Completed via Lens by dave"
        ),
        _check_complete,
    ),
    "lithos_task_reopen": (
        lambda c: c.task_reopen("influx-gate-human", agent="dave"),
        _check_reopen,
    ),
    "lithos_task_cancel": (
        lambda c: c.task_cancel(
            "influx-backfill",
            agent="dave",
            reason="superseded by the new ingest path",
        ),
        _check_cancel,
    ),
    "lithos_task_create": (
        lambda c: c.task_create(
            title="Swap reads onto the new store",
            agent="dave",
            description="Dual-write first, then swap.",
            tags=["project:influx", "area:data"],
            metadata={"project": "influx", "lens_request_id": "r-8f14e45f"},
            task_type="task",
            depends_on=["influx-ingest-cutover"],
            parent_task_id="influx-epic",
        ),
        _check_create,
    ),
    "lithos_task_edge_upsert": (
        lambda c: c.task_edge_upsert(
            from_task_id="influx-ingest-cutover",
            to_task_id="influx-backfill",
            edge_type="blocks",
            agent="dave",
            metadata={"added_via": "lithos-lens"},
        ),
        _check_edge_upsert,
    ),
    "lithos_note_update": (
        lambda c: c.note_update(
            _NOTE_UPDATE_REQUEST["id"],
            agent="dave",
            tags=list(_NOTE_UPDATE_REQUEST["tags"]),
            expected_version=_NOTE_UPDATE_REQUEST["expected_version"],
        ),
        _check_note_update,
    ),
    "lithos_stats": (lambda c: c.stats(), _check_stats),
    "lithos_agent_list": (lambda c: c.list_agents(), _check_agents),
    "lithos_agent_info": (lambda c: c.agent_info("dave"), _check_agent_info),
    "lithos_read": (
        lambda c: c.read_note("11111111-1111-4111-8111-111111111111"),
        _check_note,
    ),
    "lithos_related": (lambda c: c.related("root"), _check_related),
    "lithos_list": (
        lambda c: c.list_notes(
            title_contains="influx", tags=["project:influx"], limit=20
        ),
        _check_note_summaries,
    ),
    "lithos_search": (
        lambda c: c.search_notes("influx", tags=["project:influx"], limit=20),
        _check_search_results,
    ),
    "lithos_tags": (lambda c: c.list_tags(), _check_tags),
    "lithos_edge_list": (lambda c: c.edge_list(), _check_edge_list),
}


def test_round_trip_table_covers_every_contract() -> None:
    assert set(TOOL_SPECS) == _contract_tools(), (
        "TOOL_SPECS must have exactly one round-trip entry per contract file — "
        "a new client tool needs its contract AND its round-trip spec."
    )


@pytest.mark.parametrize("tool", sorted(TOOL_SPECS))
def test_canonical_request_and_payload_round_trip(tool: str) -> None:
    call, check = TOOL_SPECS[tool]
    contract = load_contract(tool)
    result, calls = _run(contract["responses"]["success"], lambda c: call(c))
    # Outbound: exactly one call, arguments exactly the vendored canonical
    # request — a phantom or missing argument fails here.
    assert calls == [(tool, contract["request"]["canonical"])]
    # Inbound: the canonical payload normalized into the full expected records.
    check(result, contract["responses"]["success"])


#: Each required response variant, and the record its payload must normalize
#: into. Presence in the file is not enough: these are the EMPTY shapes a slice
#: reasons about ("released nobody", "re-blocked nobody", "no links"), and a
#: normalizer that fabricated a value for an absent key would pass every
#: happy-path assertion above.
RESPONSE_VARIANT_SPECS: dict[
    tuple[str, str],
    tuple[
        Callable[[LithosClient], Awaitable[Any]],
        Callable[[Any, dict[str, Any]], None],
    ],
] = {
    ("lithos_task_complete", "nothing_released"): (
        lambda c: c.task_complete("influx-gate-human", agent="dave", outcome="done"),
        lambda result, payload: _assert_equal(
            result,
            TaskCompleteResult(
                success=True,
                task_id=payload["task_id"],
                title=payload["title"],
                updated_at=payload["updated_at"],
                unblocked=(),
            ),
        ),
    ),
    ("lithos_task_reopen", "cancelled_reopen"): (
        lambda c: c.task_reopen("influx-backfill", agent="dave"),
        lambda result, payload: _assert_equal(
            result,
            TaskReopenResult(
                success=True,
                task_id=payload["task_id"],
                title=payload["title"],
                updated_at=payload["updated_at"],
                reblocked=(),
            ),
        ),
    ),
    ("lithos_task_create", "no_links"): (
        lambda c: c.task_create(title="Swap reads onto the new store", agent="dave"),
        lambda result, payload: _assert_equal(
            result,
            TaskCreateResult(
                success=True,
                task_id=payload["task_id"],
                title=payload["title"],
                updated_at=payload["updated_at"],
                depends_on=(),
                parent_task_id="",
            ),
        ),
    ),
}


RESPONSE_VARIANT_SPECS[("lithos_edge_list", "filtered")] = (
    lambda c: c.edge_list(type="contradicts", namespace="influx"),
    _check_edge_list,
)
RESPONSE_VARIANT_SPECS[("lithos_edge_list", "empty")] = (
    lambda c: c.edge_list(type="no-such-type"),
    lambda result, payload: _assert_equal(result, ()),
)
RESPONSE_VARIANT_SPECS[("lithos_note_update", "version_conflict")] = (
    TOOL_SPECS["lithos_note_update"][0],
    # Returned, not raised, with the version the note is at now and no
    # post-write fields — nothing was written.
    lambda result, payload: _assert_equal(
        result,
        NoteUpdateResult(
            status="version_conflict",
            current_version=payload["current_version"],
            message=payload["message"],
        ),
    ),
)
RESPONSE_VARIANT_SPECS[("lithos_read", "influx_archive_terminal")] = (
    lambda c: c.read_note("22222222-2222-4222-8222-222222222222"),
    _check_note,
)


def _assert_equal(result: Any, expected: Any) -> None:
    assert result == expected


def test_variant_round_trip_table_covers_every_required_variant() -> None:
    assert set(RESPONSE_VARIANT_SPECS) == {
        (tool, variant)
        for tool, variants in REQUIRED_RESPONSE_VARIANTS.items()
        for variant in variants
    }, "every required response variant needs a round-trip spec"


@pytest.mark.parametrize(
    ("tool", "variant"),
    sorted(RESPONSE_VARIANT_SPECS),
    ids=[f"{tool}-{variant}" for tool, variant in sorted(RESPONSE_VARIANT_SPECS)],
)
def test_response_variants_round_trip_into_their_records(
    tool: str, variant: str
) -> None:
    """The empty shapes, through the real client.

    `nothing_released` must give `unblocked=()`, `cancelled_reopen`
    `reblocked=()`, and `no_links` an empty `depends_on` with no parent — each
    with every OTHER field still carried.
    """
    call, check = RESPONSE_VARIANT_SPECS[(tool, variant)]
    payload = load_contract(tool)["responses"]["variants"][variant]
    result, calls = _run(payload, lambda c: call(c))
    assert [name for name, _ in calls] == [tool]
    check(result, payload)


# ── the protocol surface AC-1 names ─────────────────────────────────────

WRITE_METHODS = (
    "task_complete",
    "task_reopen",
    "task_cancel",
    "task_create",
    "task_edge_upsert",
    "note_update",
)


def test_the_client_protocol_declares_every_write_method() -> None:
    """AC-1 puts the five writes on the PROTOCOL, so the protocol is asserted.

    Nothing else here would notice their removal: the round-trip lambdas are
    typed against the concrete client, and the live matrix cannot call
    `task_create` at all (it would mutate a real store). Signatures are
    compared, not just names, so a protocol entry that drifts from the client's
    — a renamed keyword, a changed default, a different result record — fails
    too.
    """
    for name in WRITE_METHODS:
        declared = getattr(LithosClientProtocol, name, None)
        assert declared is not None, f"LithosClientProtocol is missing {name}"
        assert inspect.signature(declared) == inspect.signature(
            getattr(LithosClient, name)
        ), f"{name} on the protocol does not match the client's signature"


def test_the_fake_satisfies_the_protocol_it_claims() -> None:
    """The in-memory fake is a `LithosClientProtocol` too — checked statically
    by pyright through this annotation, and at runtime for the five writes."""
    client: LithosClientProtocol = FakeLithosClient()
    for name in WRITE_METHODS:
        assert inspect.signature(getattr(type(client), name)) == inspect.signature(
            getattr(LithosClient, name)
        ), f"the fake's {name} does not match the client's signature"


def test_list_tasks_resolved_window_sends_the_vendored_variant_request() -> None:
    """The dashboard's Completed/Cancelled window is lithos_task_list's second
    request shape (the ``resolved_window`` variant): resolved_since instead of
    since, so terminal rows are windowed by resolution time."""
    contract = load_contract("lithos_task_list")
    payload = contract["responses"]["success"]
    result, calls = _run(
        payload,
        lambda c: c.list_tasks(
            agent="planner",
            status="completed",
            tags=["project:influx"],
            resolved_since="2026-07-01T00:00:00+00:00",
        ),
    )
    assert calls == [
        ("lithos_task_list", contract["request"]["variants"]["resolved_window"])
    ]
    _check_task_list(result, payload)


def test_register_operator_sends_the_vendored_human_variant_request() -> None:
    """The operator-identity registration (§5C.5) is ``lithos_agent_register``'s
    second request shape, vendored as the ``human_operator`` variant: the id and
    ``type="human"``, with no display name. A phantom argument — or a name
    invented for the person — fails here."""
    contract = load_contract("lithos_agent_register")
    result, calls = _run(
        contract["responses"]["success"],
        lambda c: c.register_operator("dave"),
    )
    assert calls == [
        ("lithos_agent_register", contract["request"]["variants"]["human_operator"])
    ]
    assert result is True


def _register_refusals() -> list[dict[str, Any]]:
    return load_contract("lithos_agent_register")["responses"]["errors"]


@pytest.mark.parametrize(
    "envelope", _register_refusals(), ids=lambda envelope: envelope["code"]
)
@pytest.mark.parametrize("call", ["register_agent", "register_operator"])
def test_a_refused_registration_reports_failure(
    envelope: dict[str, Any], call: str
) -> None:
    """Lithos refuses a registration with an error ENVELOPE, not an exception
    (``invalid_agent_id``, ``agent_id_case_mismatch``). Both registration
    calls must read it as a failure: the startup one so it is not logged as
    done, the operator one so the write behind it is refused, and the
    contract suite's own registration so it fails before its writes do."""
    result, _ = _run(
        envelope,
        lambda c: (
            c.register_agent()
            if call == "register_agent"
            else c.register_operator("dave")
        ),
    )
    assert result is False


def test_an_already_registered_service_agent_still_reports_success() -> None:
    """``created: false`` is the ordinary answer after a restart."""
    contract = load_contract("lithos_agent_register")
    result, _ = _run(
        contract["responses"]["variants"]["already_registered"],
        lambda c: c.register_agent(),
    )
    assert result is True


def test_an_already_registered_operator_still_reports_success() -> None:
    """Registering an id that exists is the ordinary case after a restart (the
    in-memory ledger is gone, the upstream row is not): the vendored
    ``already_registered`` response — ``created: false`` — must not read as a
    failed registration, which would refuse the write behind it."""
    contract = load_contract("lithos_agent_register")
    result, _ = _run(
        contract["responses"]["variants"]["already_registered"],
        lambda c: c.register_operator("dave"),
    )
    assert result is True


def _mcp_result(
    text: str | None = None,
    *,
    is_error: bool = False,
    structured: dict[str, Any] | None = None,
) -> Any:
    """An MCP ``CallToolResult`` of the pinned SDK's own type. ``text=None``
    means NO content block at all — the SDK's spelling of a ``None`` return."""
    from mcp.types import CallToolResult, ContentBlock, TextContent

    content: list[ContentBlock] = (
        [] if text is None else [TextContent(type="text", text=text)]
    )
    return CallToolResult(
        content=content, isError=is_error, structuredContent=structured
    )


class _ScriptedClient(LithosClient):
    """Client whose tool calls answer a scripted MCP RESULT per tool.

    Substituted at the transport's oneshot seam, so every answer goes through
    the real gate, deadline and decoder, and then the real client method —
    which is the point: the absent mapping and the registration
    acknowledgement have to be decided by the concrete client on the wire
    shape, not by a fake that returns whatever the caller expects. A script
    entry that is an exception is raised at the seam (a transport failure).
    """

    def __init__(self, script: dict[str, Any]) -> None:
        super().__init__(LithosConfig(agent_id="lithos-lens"))
        self.script = script
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call_tool_oneshot(  # type: ignore[override]
        self, name: str, arguments: dict[str, Any]
    ) -> Any:
        self.calls.append((name, dict(arguments)))
        answer = self.script[name]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _drive(client: LithosClient, call: Callable[[LithosClient], Awaitable[Any]]):
    async def _driver() -> Any:
        try:
            return await call(client)
        finally:
            await client.close()

    return asyncio.run(_driver())


def _lookup(result: Any) -> Any:
    client = _ScriptedClient({"lithos_agent_info": result})
    return _drive(client, lambda c: c.agent_info("nobody"))


@pytest.mark.parametrize(
    "result",
    [
        # The pinned SDK's FastMCP, `-> dict | None` returning None: no
        # content, the wrapped null as structured content (measured; and
        # generated for real in the next test).
        pytest.param(_mcp_result(structured={"result": None}), id="sdk-structured"),
        # The same wrapper serialised as text.
        pytest.param(_mcp_result('{"result": null}'), id="wrapped-text"),
        # The bare value serialised as text.
        pytest.param(_mcp_result("null"), id="bare-text"),
    ],
)
def test_every_spelling_of_an_unknown_agent_reads_back_as_absent(result: Any) -> None:
    """``lithos_agent_info``'s absent answer is the tool returning ``None`` —
    the ``null`` the contract vendors — not an error envelope, and Lens's
    decoder rejects any result that is not a JSON object. So the mapping is
    asserted through the REAL decoder on each wire spelling of that ``None``:
    if any were treated like an unparseable body, every unknown id would look
    like a failed lookup and the impersonation guard would refuse every new
    identity (PRD clarification 2)."""
    contract = load_contract("lithos_agent_info")
    assert contract["responses"]["variants"]["absent"] is None

    assert _lookup(result) is None


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(_mcp_result("not json at all"), id="unparseable"),
        pytest.param(_mcp_result("[1, 2]"), id="non-object"),
        pytest.param(_mcp_result("boom", is_error=True), id="mcp-error"),
        # The isError flag wins even over a structured null.
        pytest.param(
            _mcp_result("boom", is_error=True, structured={"result": None}),
            id="mcp-error-with-structured-null",
        ),
        # Empty, with no null anywhere: nothing says "absent", so it is not.
        pytest.param(_mcp_result(), id="empty-no-structured"),
        pytest.param(_mcp_result(structured={}), id="empty-structured-object"),
        # An object that is not an agent.
        pytest.param(_mcp_result("{}"), id="empty-object"),
        pytest.param(
            _mcp_result('{"status": "error", "code": "boom", "message": "no"}'),
            id="error-envelope",
        ),
        pytest.param(ConnectionError("lithos unreachable"), id="transport"),
    ],
)
def test_a_genuine_agent_lookup_failure_stays_a_failure(result: Any) -> None:
    """The other half of that mapping: only a null means absent. Anything else
    the decoder or client refuses still raises, because the guard accepts an
    absent id and must REFUSE an unreadable one."""
    with pytest.raises((LithosToolError, ConnectionError)):
        _lookup(result)


def _sdk_results() -> dict[str, Any]:
    """Real MCP results from the PINNED SDK, generated in memory.

    A FastMCP server whose ``lithos_agent_info`` is annotated as upstream
    documents it ("Agent info dict or None if not found") and answers the
    contract's own payloads, called through the SDK's real ``ClientSession``.
    Nothing about the result's shape is written by hand here: whatever the
    SDK serialises a ``None`` return as is what the Lens client receives.
    """
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session

    info = load_contract("lithos_agent_info")
    register = load_contract("lithos_agent_register")
    known = info["responses"]["success"]
    server = FastMCP("lithos-contract-double")

    @server.tool(name="lithos_agent_info")
    async def _agent_info(id: str) -> dict[str, Any] | None:  # noqa: A002
        return dict(known) if id == known["id"] else None

    @server.tool(name="lithos_agent_register")
    async def _agent_register(id: str, type: str) -> dict[str, Any]:  # noqa: A002
        return dict(register["responses"]["success"])

    async def _collect() -> dict[str, Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as session:
            return {
                "absent": await session.call_tool(
                    "lithos_agent_info", {"id": "nobody"}
                ),
                "known": await session.call_tool(
                    "lithos_agent_info", {"id": known["id"]}
                ),
                "register": await session.call_tool(
                    "lithos_agent_register", {"id": "nobody", "type": "human"}
                ),
            }

    return asyncio.run(_collect())


def test_an_unknown_operator_is_accepted_on_the_sdks_own_absent_result() -> None:
    """The end-to-end form of clarification 2, with no hand-built wire shape:
    the SDK's own result for a ``None`` return goes through the real decoder
    and the real client into the identity seam W4 calls, and an unknown id is
    ACCEPTED and registered — while the SDK's result for a known agent still
    reads back as that agent."""
    from lithos_lens.operator import OperatorRegistry

    results = _sdk_results()
    # What the pinned SDK actually sends for "not found" — the shape the decoder
    # must recognise. Asserted so an SDK upgrade that changes it is noticed here.
    assert results["absent"].content == []
    assert results["absent"].structuredContent == {"result": None}
    assert results["absent"].isError is False

    client = _ScriptedClient(
        {
            "lithos_agent_info": results["absent"],
            "lithos_agent_register": results["register"],
        }
    )
    registry = OperatorRegistry(service_agent_id="lithos-lens")
    checked = _drive(client, lambda c: registry.ensure_registered(c, "nobody"))

    assert checked.ok, checked
    assert client.calls == [
        ("lithos_agent_info", {"id": "nobody"}),
        ("lithos_agent_register", {"id": "nobody", "type": "human"}),
    ]

    known = _ScriptedClient({"lithos_agent_info": results["known"]})
    record = _drive(known, lambda c: c.agent_info("dave"))
    assert record is not None
    assert (record.id, record.type) == ("dave", "human")


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(ConnectionError("lithos unreachable"), id="transport"),
        pytest.param(_mcp_result("boom", is_error=True), id="mcp-error"),
        pytest.param(_mcp_result("not json"), id="unparseable"),
        pytest.param(
            _mcp_result('{"status": "error", "code": "boom", "message": "no"}'),
            id="error-envelope",
        ),
        # Answered, but not acknowledged: the vendored ack is `success: true`.
        pytest.param(
            _mcp_result('{"success": false, "created": false}'), id="success-false"
        ),
        pytest.param(_mcp_result("{}"), id="empty-object"),
        pytest.param(_mcp_result(), id="no-content"),
        pytest.param(_mcp_result('{"created": true}'), id="no-success-field"),
    ],
)
def test_an_unacknowledged_registration_refuses_and_is_not_remembered(
    answer: Any,
) -> None:
    """The CONCRETE client decides whether a registration landed — not the
    fake. Each answer short of the vendored acknowledgement goes through the
    real decoder and ``register_operator`` into the seam W4 calls, which must
    refuse with §5C.5's sentence and remember nothing: the retry after Lithos
    acknowledges looks up and registers again rather than riding a cached
    success."""
    from lithos_lens.operator import OperatorRegistry

    # The lookup answers "absent" in its simplest spelling, so this test is
    # about the registration answer alone.
    absent = _mcp_result("null")
    client = _ScriptedClient(
        {"lithos_agent_info": absent, "lithos_agent_register": answer}
    )
    registry = OperatorRegistry(service_agent_id="lithos-lens")

    async def _twice(c: LithosClient) -> tuple[Any, Any]:
        first = await registry.ensure_registered(c, "newcomer")
        c.script["lithos_agent_register"] = _mcp_result(  # type: ignore[attr-defined]
            '{"success": true, "created": false}'
        )
        second = await registry.ensure_registered(c, "newcomer")
        return first, second

    first, second = _drive(client, _twice)

    assert not first.ok
    assert first.code == "registration_failed"
    assert (
        first.reason.lower()
        == "could not register the operator identity; nothing was changed."
    )
    assert second.ok
    # The retry made its own lookup AND its own registration.
    assert [name for name, _ in client.calls] == [
        "lithos_agent_info",
        "lithos_agent_register",
        "lithos_agent_info",
        "lithos_agent_register",
    ]


@pytest.mark.parametrize(
    ("variant", "expected_type"),
    [
        ("untyped", ""),
        ("other_type", "claude-code"),
        ("archived_other_type", "claude-code"),
        ("archived_human", "human"),
    ],
)
def test_each_agent_info_variant_round_trips_into_its_type(
    variant: str, expected_type: str
) -> None:
    """The guard's whole question is the agent's TYPE, so every vendored
    variant is round-tripped for it — including ``type: null`` (an id Lithos
    auto-registered untyped, which normalizes to ``""`` and is refused) and the
    two archived rows this tool returns and ``lithos_agent_list`` hides."""
    contract = load_contract("lithos_agent_info")
    payload = contract["responses"]["variants"][variant]
    result, calls = _run(payload, lambda c: c.agent_info(payload["id"]))

    assert calls == [("lithos_agent_info", {"id": payload["id"]})]
    assert result is not None
    assert result.id == payload["id"]
    assert result.type == expected_type


def test_read_note_by_path_sends_the_vendored_variant_request() -> None:
    """The by-path probe (wiki-link resolver) is a distinct request shape,
    vendored as lithos_read's ``by_path`` request variant."""
    contract = load_contract("lithos_read")
    result, calls = _run(
        contract["responses"]["success"],
        lambda c: c.read_note_by_path("plans/influx-migration.md"),
    )
    assert calls == [("lithos_read", contract["request"]["variants"]["by_path"])]
    assert result == _expected_note(contract["responses"]["success"])


def test_a_truncated_read_by_id_sends_the_vendored_variant_request() -> None:
    """The feedback write's pre-check (§10.2) is lithos_read's
    ``by_id_truncated`` request variant: the tags and version, not the body."""
    contract = load_contract("lithos_read")
    variant = contract["request"]["variants"]["by_id_truncated"]
    _, calls = _run(
        contract["responses"]["variants"]["influx_archive_terminal"],
        lambda c: c.read_note(variant["id"], max_length=1),
    )
    assert calls == [("lithos_read", variant)]


def test_recent_notes_sends_the_recent_variant_and_sorts_newest_first() -> None:
    """``recent_notes`` is ``lithos_list``'s second request shape (the
    ``recent``/``recent_tagged`` variants): pages walked via ``offset``,
    because the tool has no ordering parameter (upstream task e0e31654). The
    fixture's ``total`` fits one page, so exactly one request goes out. The
    ``insertion_ordered_recent`` response variant's rows are deliberately out
    of updated-order — the client must sort newest-first and truncate."""
    contract = load_contract("lithos_list")
    payload = contract["responses"]["variants"]["insertion_ordered_recent"]

    result, calls = _run(payload, lambda c: c.recent_notes())
    assert calls == [("lithos_list", contract["request"]["variants"]["recent"])]
    assert [row.id for row in result] == [
        "44444444-4444-4444-8444-444444444444",  # 2026-08-09
        "55555555-5555-4555-8555-555555555555",  # 2026-08-02
        "33333333-3333-4333-8333-333333333333",  # 2026-07-01
    ]

    limited, tagged_calls = _run(
        payload,
        lambda c: c.recent_notes(tags=["project:influx"], limit=1),
    )
    assert tagged_calls == [
        ("lithos_list", contract["request"]["variants"]["recent_tagged"])
    ]
    # The limit truncates AFTER the newest-first sort — never before.
    assert [row.id for row in limited] == ["44444444-4444-4444-8444-444444444444"]


class _PagedStubClient(LithosClient):
    """Recording stub serving a distinct canned payload per request offset."""

    def __init__(self, pages: dict[int, dict[str, Any]]) -> None:
        super().__init__(LithosConfig(agent_id="lithos-lens"))
        self._pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call_tool(  # type: ignore[override]
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((name, arguments))
        return self._pages[arguments["offset"]]


def test_recent_notes_paginates_until_total_so_late_rows_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The PR #39 review scenario: the corpus exceeds one fetch page and the
    GLOBALLY newest note sits beyond it. recent_notes must keep walking
    ``offset`` until the response's ``total`` is exhausted, so that note wins
    even with ``limit=1`` — "newest of the first page" is exactly the bug this
    pins out. Rows are the vendored ``insertion_ordered_recent`` fixtures,
    re-paged with a shrunken page size (the wire shape per page is identical;
    only the walk is under test)."""
    import lithos_lens.lithos_client as lithos_client_module

    monkeypatch.setattr(lithos_client_module, "RECENT_NOTES_FETCH_PAGE", 2)
    contract = load_contract("lithos_list")
    fixture_rows = contract["responses"]["variants"]["insertion_ordered_recent"][
        "items"
    ]
    oldest, newest, middle = fixture_rows
    pages = {
        # Page one: older rows only; total says more exist.
        0: {"items": [oldest, middle], "total": 3},
        # Page two: the globally newest row.
        2: {"items": [newest], "total": 3},
    }
    client = _PagedStubClient(pages)

    async def _driver() -> list[Any]:
        try:
            return await client.recent_notes(limit=1)
        finally:
            await client.close()

    result = asyncio.run(_driver())

    assert [(name, args["offset"]) for name, args in client.calls] == [
        ("lithos_list", 0),
        ("lithos_list", 2),
    ]
    assert [row.id for row in result] == [newest["id"]]


def test_recent_notes_without_limit_returns_the_whole_walk_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The landing's call (§7.1): no ``limit``, because its intake split and
    namespace counts are over every row. Every page's rows come back — none
    truncated away between pages — sorted newest-first across the pages."""
    import lithos_lens.lithos_client as lithos_client_module

    monkeypatch.setattr(lithos_client_module, "RECENT_NOTES_FETCH_PAGE", 2)
    contract = load_contract("lithos_list")
    fixture_rows = contract["responses"]["variants"]["insertion_ordered_recent"][
        "items"
    ]
    oldest, newest, middle = fixture_rows
    client = _PagedStubClient(
        {
            0: {"items": [oldest, middle], "total": 3},
            2: {"items": [newest], "total": 3},
        }
    )

    async def _driver() -> list[Any]:
        try:
            return await client.recent_notes()
        finally:
            await client.close()

    result = asyncio.run(_driver())

    assert [row.id for row in result] == [newest["id"], middle["id"], oldest["id"]]


def test_list_tags_prefix_sends_the_vendored_variant_request() -> None:
    """The landing's "Filtered by <tag>" count is ``lithos_tags``'s second
    request shape: the active tag as ``prefix`` (the ``prefix`` variant). The
    prefix answer also carries longer tags, and normalizes like the full one."""
    contract = load_contract("lithos_tags")
    payload = contract["responses"]["variants"]["prefix_match"]
    result, calls = _run(payload, lambda c: c.list_tags(prefix="project:influx"))
    assert calls == [("lithos_tags", contract["request"]["variants"]["prefix"])]
    assert result == _expected_tags(payload)


def test_list_tags_empty_map_is_no_rows() -> None:
    payload = load_contract("lithos_tags")["responses"]["variants"]["empty"]
    result, _ = _run(payload, lambda c: c.list_tags())
    assert result == ()


def test_search_notes_namespace_sends_the_scoped_variant() -> None:
    """``?namespace=`` on a search is ``lithos_search``'s ``path_prefix``,
    vendored as the ``namespace_scoped`` request variant (§7.1)."""
    contract = load_contract("lithos_search")
    result, calls = _run(
        contract["responses"]["success"],
        lambda c: c.search_notes(
            "influx", tags=["project:influx"], path_prefix="plans/", limit=20
        ),
    )
    assert calls == [
        ("lithos_search", contract["request"]["variants"]["namespace_scoped"])
    ]
    assert [row.id for row in result] == [
        row["id"] for row in contract["responses"]["success"]["results"]
    ]


def test_recent_notes_advances_past_short_pages_by_page_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream slices matching ids ``offset:offset+limit`` BEFORE reading
    documents, then skips unreadable ones — so a page can come back short while
    having consumed a full window. The cursor must advance by the requested
    span (offset 0 → 2 with page size 2, never 1), or the next page re-reads
    the overlap. Page two also re-serves a row page one already delivered (a
    concurrent-mutation shift): it must appear exactly once."""
    import lithos_lens.lithos_client as lithos_client_module

    monkeypatch.setattr(lithos_client_module, "RECENT_NOTES_FETCH_PAGE", 2)
    contract = load_contract("lithos_list")
    fixture_rows = contract["responses"]["variants"]["insertion_ordered_recent"][
        "items"
    ]
    oldest, newest, middle = fixture_rows
    pages = {
        # A two-slot window where one document was unreadable: ONE row back,
        # total still counts the full match set.
        0: {"items": [middle], "total": 3},
        # The wrongly-advanced offset 1 is not served: hitting it fails loudly.
        2: {"items": [newest, middle], "total": 3},
    }
    client = _PagedStubClient(pages)

    async def _driver() -> list[Any]:
        try:
            return await client.recent_notes()
        finally:
            await client.close()

    result = asyncio.run(_driver())

    assert [(name, args["offset"]) for name, args in client.calls] == [
        ("lithos_list", 0),
        ("lithos_list", 2),
    ]
    assert [row.id for row in result] == [newest["id"], middle["id"]]


def test_recent_notes_continues_past_an_all_unreadable_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entirely unreadable page returns zero items while ``total`` says more
    matches exist — the walk must continue to the next window, not stop early
    with later pages unread."""
    import lithos_lens.lithos_client as lithos_client_module

    monkeypatch.setattr(lithos_client_module, "RECENT_NOTES_FETCH_PAGE", 2)
    contract = load_contract("lithos_list")
    fixture_rows = contract["responses"]["variants"]["insertion_ordered_recent"][
        "items"
    ]
    _oldest, newest, _middle = fixture_rows
    pages = {
        0: {"items": [], "total": 3},
        2: {"items": [newest], "total": 3},
    }
    client = _PagedStubClient(pages)

    async def _driver() -> list[Any]:
        try:
            return await client.recent_notes(limit=1)
        finally:
            await client.close()

    result = asyncio.run(_driver())

    assert [args["offset"] for _, args in client.calls] == [0, 2]
    assert [row.id for row in result] == [newest["id"]]


def _error_cases() -> list[tuple[str, dict[str, Any]]]:
    cases = []
    for tool in sorted(_contract_tools()):
        # register_agent deliberately swallows envelopes (returns False).
        if tool == "lithos_agent_register":
            continue
        for envelope in load_contract(tool)["responses"].get("errors", []):
            cases.append((tool, envelope))
    return cases


@pytest.mark.parametrize(
    ("tool", "envelope"),
    _error_cases(),
    ids=[f"{tool}-{envelope['code']}" for tool, envelope in _error_cases()],
)
def test_error_envelopes_surface_as_coded_errors(
    tool: str, envelope: dict[str, Any]
) -> None:
    """The code AND every other field the envelope carried.

    The whole envelope, not just the code and the message: a code can say more
    than its message does — ``ambiguous_id_prefix`` names its ``candidates``,
    which the write funnel's error mapper offers the operator as choices — and
    keeping only two fields silently dropped them (T3 D6/D12).
    """
    call, _ = TOOL_SPECS[tool]
    with pytest.raises(LithosToolError) as excinfo:
        _run(envelope, lambda c: call(c))
    assert excinfo.value.code == envelope["code"]
    assert str(excinfo.value) == envelope["message"]
    assert dict(excinfo.value.envelope) == envelope


def test_ambiguous_prefix_error_exposes_its_candidates() -> None:
    """The named case the envelope-carrying error exists for.

    Written out rather than left to the sweep above, because this is the field
    an action slice reads by name: a mapper rendering "which of these did you
    mean?" needs the list, and before T3-W3 it never arrived.
    """
    contract = load_contract("lithos_task_create")
    envelope = next(
        row
        for row in contract["responses"]["errors"]
        if row["code"] == "ambiguous_id_prefix"
    )
    call, _ = TOOL_SPECS["lithos_task_create"]
    with pytest.raises(LithosToolError) as excinfo:
        _run(envelope, lambda c: call(c))
    assert excinfo.value.envelope["candidates"] == envelope["candidates"]


def test_an_error_lens_raises_itself_has_an_empty_envelope() -> None:
    """No envelope behind it, so nothing is invented: an empty mapping.

    ``task_get`` raising ``invalid_response`` on a malformed success payload is
    Lens's own verdict, not the server's, and a caller that reads
    ``envelope`` must be able to tell the two apart.
    """
    with pytest.raises(LithosToolError) as excinfo:
        _run({"task": {}}, lambda c: c.task_get("influx-ingest-cutover"))
    assert excinfo.value.code == "invalid_response"
    assert dict(excinfo.value.envelope) == {}


# ── lithos_edge_list (K2 S1) ────────────────────────────────────────────


def test_edge_list_filters_send_the_vendored_variant_request() -> None:
    """The over-bound table's filtered read is ``lithos_edge_list``'s second
    request shape: exactly the filters given, nothing for the ones not."""
    contract = load_contract("lithos_edge_list")
    payload = contract["responses"]["variants"]["filtered"]
    result, calls = _run(
        payload, lambda c: c.edge_list(type="contradicts", namespace="influx")
    )
    assert calls == [("lithos_edge_list", contract["request"]["variants"]["filtered"])]
    assert result == _expected_knowledge_edges(payload)


def test_edge_list_contract_rows_carry_nulls_and_both_contradiction_states() -> None:
    """The canonical rows are the cases the snapshot reasons about: NULL
    columns as null (never ""), an unresolved ``contradicts`` (NULL
    ``conflict_state``) beside a resolved one, and ``edge_<12hex>`` ids."""
    rows = load_contract("lithos_edge_list")["responses"]["success"]["results"]
    assert all(len(row) == 12 for row in rows)
    assert all(
        row["edge_id"].startswith("edge_") and len(row["edge_id"]) == 17 for row in rows
    )
    assert "" not in {value for row in rows for value in row.values()}
    states = {row["conflict_state"] for row in rows if row["type"] == "contradicts"}
    assert None in states and states - {None}
    assert any(row["evidence"] is None for row in rows)


def test_edge_list_symmetry_comes_from_the_type_not_the_endpoint_order() -> None:
    """Endpoint order is not a storage contract: the inference and
    reinforcement writers canonicalise symmetric types ``from_id <= to_id``,
    but ``lithos_edge_upsert`` stores a caller's endpoints as given. The
    contract vendors both, and a reversed symmetric row round-trips through
    the real client with its endpoints untouched and still reads symmetric —
    no arrowhead, whichever way round it was stored."""
    payload = load_contract("lithos_edge_list")["responses"]["success"]
    result, _ = _run(payload, lambda c: c.edge_list())
    symmetric = [row for row in result if direction_of(row) is EdgeDirection.SYMMETRIC]
    assert any(row.from_id <= row.to_id for row in symmetric)
    reversed_rows = [row for row in symmetric if row.from_id > row.to_id]
    assert reversed_rows, "the contract should carry a reversed symmetric row"
    raw = {row["edge_id"]: row for row in payload["results"]}
    for row in reversed_rows:
        assert (row.from_id, row.to_id) == (
            raw[row.edge_id]["from_id"],
            raw[row.edge_id]["to_id"],
        )
        assert not direction_of(row).has_arrowhead


def test_edge_list_is_declared_alike_on_protocol_client_and_fake() -> None:
    """The snapshot is handed the client's ``edge_list`` as its fetch; the
    protocol, the real client and the fake must agree on its signature."""
    declared = inspect.signature(LithosClientProtocol.edge_list)
    assert declared == inspect.signature(LithosClient.edge_list)
    assert declared == inspect.signature(FakeLithosClient.edge_list)


@pytest.mark.parametrize(
    "filters",
    [
        {"from_id": "1f0c2a9e-7b41-4c3d-9e58-0a6b2d4f8c11"},
        {"to_id": "5e7d3b10-2c94-4f6a-8b1e-93c0d5a7e2f4"},
        {"to_id": "5e7d3b10-2c94-4f6a-8b1e-93c0d5a7e2f4", "type": "supports"},
        {
            "from_id": "1f0c2a9e-7b41-4c3d-9e58-0a6b2d4f8c11",
            "to_id": "9a4e6c22-d815-4b7f-a3c0-6e2f1b8d4a97",
            "type": "contradicts",
            "namespace": "influx",
        },
    ],
    ids=["from_id", "to_id", "to_id+type", "all_four"],
)
def test_edge_list_forwards_each_given_filter_and_omits_the_rest(
    filters: dict[str, str],
) -> None:
    """The real client, not the fake: every filter given — endpoint filters
    included — reaches ``lithos_edge_list`` under its own name, and no filter
    left unset is sent (not even as ``null``)."""
    payload = load_contract("lithos_edge_list")["responses"]["variants"]["empty"]
    result, calls = _run(payload, lambda c: c.edge_list(**filters))
    assert calls == [("lithos_edge_list", filters)]
    assert result == ()
