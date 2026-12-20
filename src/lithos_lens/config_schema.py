"""Typed configuration schema: the in-memory shape of ``lithos-lens.toml``.

The frozen dataclasses one per ``[lithos-lens.*]`` table, their built-in
defaults, and the hard ceilings a value may not exceed. Loading lives next
door in :mod:`lithos_lens.config` (discovery, TOML parsing, env overrides),
which re-exports every name here — import from ``lithos_lens.config`` as
before.

Keeping the schema separate from the loader is what stops this pair from
growing into one god module: config.py sat at the guardrail's 800-line
stop-loss, and every new operator knob adds to both halves.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from lithos_lens.agent_picker import DEFAULT_AGENT_INACTIVE_DAYS
from lithos_lens.errors import ConfigError
from lithos_lens.tasks import (
    DEFAULT_PROJECT_CONVENTION,
    DEFAULT_PROJECT_TAG_KEY,
    MAX_SINCE_LOOKBACK_DAYS,
    TASK_STATUSES,
    ProjectConvention,
    TaskStatusName,
)

# ── Literal types + validators ─────────────────────────────────────────

LogLevel = Literal["debug", "info", "warning", "error"]

_VALID_LOG_LEVEL: set[str] = {"debug", "info", "warning", "error"}


# ── Defaults ───────────────────────────────────────────────────────────

DEFAULT_DATA_DIR = Path.home() / ".lithos-lens" / "data"
DEFAULT_ENVIRONMENT = "dev"
DEFAULT_GREETING = "Hello"
DEFAULT_LOG_LEVEL: LogLevel = "info"
DEFAULT_LITHOS_URL = "http://localhost:8765"
DEFAULT_LITHOS_MCP_SSE_PATH = "/sse"
DEFAULT_LITHOS_SSE_EVENTS_PATH = "/events"
DEFAULT_LENS_AGENT_ID = "lithos-lens"
DEFAULT_TASKS_AUTO_REFRESH_INTERVAL_S = 120
DEFAULT_TASKS_VISIBLE_CAP = 50
DEFAULT_TASKS_FRONTIER_LIMIT = 500
DEFAULT_TASKS_DEFAULT_TIME_RANGE_DAYS = 30
# How much of a task description a BOARD row shows (§5.3): the budget the
# block-boundary cut in ``knowledge.description_preview`` spends, with a
# "see more" link to the detail page for whatever it drops. 0 is the documented
# opt-out — every description in full, on every row — which is why this knob's
# minimum is 0 and not 1 (MIN_TASKS_INT_KNOBS). The detail page never truncates
# whatever this says: it is the canonical full view.
DEFAULT_TASKS_DESCRIPTION_PREVIEW_CHARS = 600
# How long the epic strip may reuse an epic's subtree (§5.2.1). Task events
# evict an entry sooner, so this bounds only what emits no event: a child
# re-parented by an edge upsert. 0 turns the cache off.
DEFAULT_TASKS_EPIC_CACHE_TTL_S = 600
# Needs-attention rule thresholds (REQUIREMENTS §5.2.2 rules 3-6). Rules 1
# (unsatisfiable blocker) and 2 (cycle) are intrinsic and have no knob.
DEFAULT_TASKS_GATE_WAITING_ATTENTION_HOURS = 24
DEFAULT_TASKS_CLAIM_EXPIRING_SOON_MINUTES = 10
DEFAULT_TASKS_STALE_OPEN_AGE_DAYS = 7
DEFAULT_TASKS_UNCLAIMED_READY_AGE_MINUTES = 60
# Rule 6 judges only work a fleet is EXPECTED to pick up: a ready task carrying
# a tag with one of these prefixes (loom dispatches on `trigger:story-develop`).
# An EMPTY list opts out — every ready task is judged again, the pre-2026-09
# behaviour — which is why the knob is a list and not a bool.
DEFAULT_TASKS_DISPATCH_TRIGGER_TAG_PREFIXES: tuple[str, ...] = ("trigger:",)
# How long a registered agent may do nothing before the Agent picker stops
# offering it by default (§5.4). Re-exported from ``agent_picker``, which owns
# the behaviour and its own Config-free default, so the shipped value and the
# module default cannot drift apart.
DEFAULT_TASKS_AGENT_INACTIVE_DAYS = DEFAULT_AGENT_INACTIVE_DAYS
# Ceilings for every [lithos-lens.tasks] knob that reaches ``timedelta()`` —
# the four Needs-attention thresholds, the agent-picker window and the
# resolved-window size — in their own units. A value beyond
# these is a misconfiguration (the rule it governs could never fire), and an
# UNBOUNDED one is worse than useless: a large enough int makes ``timedelta()``
# raise OverflowError at render time and 500s every /tasks request. Bounding it
# here fails the load instead, with a ConfigError naming the key (the same
# treatment MAX_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP gives the read fan-out).
#
# Membership is the timedelta reachability test, not a category: add a key here
# the moment its value starts feeding a duration.
# Floors for the [lithos-lens.tasks] knobs that are not positive integers.
# Every knob not listed here has to be >= 1 (0 would disable the rule it
# governs by accident); a knob listed here declares the floor it really has.
MIN_TASKS_INT_KNOBS: dict[str, int] = {
    # 0 = never truncate a description, the documented opt-out.
    "description_preview_chars": 0,
    # 0 = no epic subtree cache: every render re-reads every subtree.
    "epic_cache_ttl_s": 0,
}
MAX_TASKS_INT_KNOBS: dict[str, int] = {
    "gate_waiting_attention_hours": 8760,
    "claim_expiring_soon_minutes": 10080,
    "stale_open_age_days": 3650,
    "unclaimed_ready_age_minutes": 10080,
    # -> agent_picker.agent_options -> timedelta(days=...) once per /tasks.
    "agent_inactive_days": 3650,
    # -> tasks.default_since(days) -> timedelta(days=...), twice per /tasks.
    # Bounded by T1-S10's window ceiling rather than the overflow-safe 3650:
    # ``lithos_task_list`` takes no row limit, so this window is the ONLY bound
    # on the two terminal reads, and terminal history only ever grows.
    "default_time_range_days": MAX_SINCE_LOOKBACK_DAYS,
}
DEFAULT_LLM_MAX_TOKENS = 2048
DEFAULT_HEALTH_REFRESH_INTERVAL_S = 30
DEFAULT_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP = 20
MAX_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP = 100
DEFAULT_KNOWLEDGE_SEARCH_LIMIT = 20
DEFAULT_KNOWLEDGE_RECENT_LIMIT = 20
DEFAULT_KNOWLEDGE_LIST_CHIP_FANOUT_CAP = 40
# Paths the intake pipelines write under (§7.1): a note there is "intake" on the
# /knowledge landing even without an ``ingested-by:*`` tag.
DEFAULT_KNOWLEDGE_INTAKE_PATH_PREFIXES: tuple[str, ...] = (
    "articles/",
    "papers/",
    "digests/",
)
# Ceiling on the /knowledge result/recent limits: a misconfigured limit must not
# let one landing-page request materialize an unbounded lithos_search /
# lithos_list result set (the same bound the related-panel fan-out cap enforces).
MAX_KNOWLEDGE_LANDING_LIMIT = 200
# /knowledge/tags renders at most this many tags ("N more — narrow the
# filter"). One lithos_tags call answers every tag whatever the cap, so the
# ceiling bounds only the rendered page, not a Lithos read.
DEFAULT_KNOWLEDGE_TAGS_PAGE_LIMIT = 500
MAX_KNOWLEDGE_TAGS_PAGE_LIMIT = 5000
# The knowledge graph's edge-table snapshot (K2 D2): one unfiltered
# lithos_edge_list call, held for the TTL, refused above the edge bound. The
# TTL is the staleness bound the page states — changes that emit no event
# converge only on it — so its ceiling is an hour, past which "may be up to N
# stale" stops being a bound worth stating. The edge bound is a memory and
# parse-time bound on one unpaginated read (9,442 rows / 4.9 MB on
# 2026-10-05); its ceiling is ten times the default, beyond which the answer
# is a paginated upstream read (ROADMAP ledger #13), not a bigger number.
DEFAULT_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S = 300
MAX_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S = 3600
DEFAULT_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES = 50_000
MAX_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES = 500_000
# The focus (ego) graph (K2 D3, D4): its node cap — over it the scope is refused
# with a remedy, never drawn unreadably — the depth a focus opens at (1 or 2;
# there is no depth 3), and the note facts cache behind every node: its TTL,
# and how many lithos_read(max_length=1) calls one render may spend. The cap's
# ceiling matches the task graph's (MAX_GRAPH_INT_KNOBS["max_tasks"]); the
# facts TTL's is a day, past which events alone would be keeping titles
# honest; the read cap's is the node ceiling, since a render reads at most
# one note per node.
DEFAULT_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES = 250
MAX_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES = 2000
DEFAULT_KNOWLEDGE_GRAPH_DEFAULT_DEPTH = 1
MAX_KNOWLEDGE_GRAPH_DEFAULT_DEPTH = 2
DEFAULT_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S = 3600
MAX_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S = 86_400
DEFAULT_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP = 300
MAX_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP = 2000
# The scoped-global graph (K2 D11): ``type=`` / ``namespace=`` scopes are
# refused above this many notes, with the same ceiling as the focus cap; and
# the weight below which typed edges are hidden by default (D6) — a weight is
# in [0, 1], so those are its bounds.
DEFAULT_KNOWLEDGE_GRAPH_GLOBAL_MAX_NODES = 500
MAX_KNOWLEDGE_GRAPH_GLOBAL_MAX_NODES = 2000
DEFAULT_KNOWLEDGE_GRAPH_MIN_WEIGHT_DEFAULT = 0.1
MIN_KNOWLEDGE_GRAPH_MIN_WEIGHT = 0.0
MAX_KNOWLEDGE_GRAPH_MIN_WEIGHT = 1.0

# ── [lithos-lens.graph] — task dependency graph pages (§5.7) ───────────
DEFAULT_GRAPH_CACHE_TTL_S = 30
DEFAULT_GRAPH_MAX_TASKS = 300
DEFAULT_GRAPH_FETCH_CONCURRENCY = 16
DEFAULT_GRAPH_MINI_GRAPH_MAX_NODES = 40
# Ceilings for the two [lithos-lens.graph] knobs that size the per-request
# ``lithos_task_edge_list`` fan-out. There is no bulk graph fetch upstream, so
# ONE graph page issues one edge read per node, and these two knobs are the
# only thing bounding that: ``max_tasks`` bounds the TOTAL reads a page may
# make (above it the page is refused, not degraded) and ``fetch_concurrency``
# bounds how many of them contend for the shared MCP session at once. Left
# unbounded, a mistyped value turns one request into an unbounded burst
# against a session every other page render shares -- the same hazard
# MAX_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP bounds for the related panel.
#
# ``cache_ttl_s`` and ``mini_graph_max_nodes`` are deliberately NOT here:
# neither sizes a fan-out. A long TTL buys staleness, which the page states
# as its ``as_of`` time rather than hiding, and the mini-graph cap only
# selects from nodes already fetched.
MAX_GRAPH_INT_KNOBS: dict[str, int] = {
    "max_tasks": 2000,
    "fetch_concurrency": 64,
}


# ── [lithos-lens.writes] — curated write actions (§5C) ─────────────────
# Two knobs and deliberately no third: there is NO `enabled` flag and no
# read-only mode (REQUIREMENTS §5C.1, PRD D2). Write routes are registered like
# every other route group, and what decides whether an affordance renders is
# the task's state and whether an operator identity resolves — never config.
DEFAULT_WRITES_DEFAULT_OPERATOR = ""
DEFAULT_WRITES_CONFIRM_CANCEL = True


def parse_log_level(value: str) -> LogLevel:
    """Validate and narrow a string to a ``LogLevel`` literal."""
    if value not in _VALID_LOG_LEVEL:
        raise ConfigError(
            f"Invalid log level {value!r}. Valid values: {sorted(_VALID_LOG_LEVEL)}"
        )
    return cast(LogLevel, value)


# ── Dataclasses ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class StorageConfig:
    data_dir: Path = DEFAULT_DATA_DIR


@dataclass(frozen=True)
class LoggingConfig:
    level: LogLevel = DEFAULT_LOG_LEVEL


@dataclass(frozen=True)
class LithosConfig:
    url: str = DEFAULT_LITHOS_URL
    mcp_sse_path: str = DEFAULT_LITHOS_MCP_SSE_PATH
    sse_events_path: str = DEFAULT_LITHOS_SSE_EVENTS_PATH
    agent_id: str = DEFAULT_LENS_AGENT_ID


@dataclass(frozen=True)
class TasksConfig:
    auto_refresh_interval_s: int = DEFAULT_TASKS_AUTO_REFRESH_INTERVAL_S
    # Deprecated with the graph-native dashboard (T1): the per-row claim fan-out
    # it capped is gone (claims arrive inline). Parsed for backward-compat but
    # unused; ``frontier_limit`` is the live scale dial.
    visible_cap: int = DEFAULT_TASKS_VISIBLE_CAP
    # Cap sent to lithos_task_ready / lithos_task_blocked. Sized to clear the
    # production frontier with headroom; truncation is survivable (a
    # Not-classified tail) but should be rare.
    frontier_limit: int = DEFAULT_TASKS_FRONTIER_LIMIT
    default_time_range_days: int = DEFAULT_TASKS_DEFAULT_TIME_RANGE_DAYS
    # Board-row description budget (§5.3); 0 never truncates.
    description_preview_chars: int = DEFAULT_TASKS_DESCRIPTION_PREVIEW_CHARS
    # Epic-strip subtree cache TTL, in seconds; 0 turns the cache off.
    epic_cache_ttl_s: int = DEFAULT_TASKS_EPIC_CACHE_TTL_S
    # Needs-attention thresholds; ``frontier.AttentionPolicy`` consumes them.
    gate_waiting_attention_hours: int = DEFAULT_TASKS_GATE_WAITING_ATTENTION_HOURS
    claim_expiring_soon_minutes: int = DEFAULT_TASKS_CLAIM_EXPIRING_SOON_MINUTES
    stale_open_age_days: int = DEFAULT_TASKS_STALE_OPEN_AGE_DAYS
    unclaimed_ready_age_minutes: int = DEFAULT_TASKS_UNCLAIMED_READY_AGE_MINUTES
    # Agent-picker window: a registration with no task, claim or registration
    # touch inside it is kept out of the default datalist (?all_agents=1 shows
    # it). Not a Needs-attention threshold — it hides no row.
    agent_inactive_days: int = DEFAULT_TASKS_AGENT_INACTIVE_DAYS
    # Tag prefixes that mark a ready task as fleet-dispatched (rule 6 scope).
    dispatch_trigger_tag_prefixes: tuple[str, ...] = (
        DEFAULT_TASKS_DISPATCH_TRIGGER_TAG_PREFIXES
    )
    default_status_groups: tuple[TaskStatusName, ...] = TASK_STATUSES
    # DEPRECATED (§4.4): parsed and ignored. It once selected which §5B.1
    # convention ?project= honoured, which let every control that OFFERS a
    # project hand the operator a slug the filter refused; membership now
    # reads both conventions unconditionally. Kept so the Settings view can
    # list it as parsed-and-ignored.
    project_convention: ProjectConvention = DEFAULT_PROJECT_CONVENTION
    # Tag key reserved for the tag convention, per deployment (§5B.9).
    project_tag_key: str = DEFAULT_PROJECT_TAG_KEY


@dataclass(frozen=True)
class EventsConfig:
    enabled: bool = True
    reconnect_backoff_ms: tuple[int, ...] = (500, 1000, 2000, 5000, 10000)


@dataclass(frozen=True)
class LLMConfig:
    enabled: bool = False
    provider: str = ""
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    extra_headers_json: str = ""
    max_tokens: int = DEFAULT_LLM_MAX_TOKENS


@dataclass(frozen=True)
class TelemetryConfig:
    # ON by default: the OTEL packages are required dependencies, so there is
    # no install to be missing and nothing to opt into. `enabled` governs
    # EXPORT, not whether the instrumentation exists -- with no endpoint and no
    # console fallback, spans are created and dropped, which still puts
    # trace_id on every log line. Set false only to switch the providers off
    # entirely.
    enabled: bool = True
    # Base OTLP/HTTP collector URL, e.g. "http://localhost:4318". The per-signal
    # /v1/traces, /v1/metrics and /v1/logs paths are derived from it. Empty
    # falls back to the standard OTEL_EXPORTER_OTLP_ENDPOINT env var.
    endpoint: str = ""
    console_fallback: bool = False
    service_name: str = "lithos-lens"
    export_interval_ms: int = 30000


@dataclass(frozen=True)
class UIConfig:
    default_view: str = "tasks"


@dataclass(frozen=True)
class HealthConfig:
    refresh_interval_s: int = DEFAULT_HEALTH_REFRESH_INTERVAL_S


@dataclass(frozen=True)
class KnowledgeConfig:
    # The related-panel render bound (RELATED_RENDER_CAP) is an internal
    # constant in lithos_lens.knowledge, not public config: the PRD only
    # specifies related_title_fanout_cap.
    related_title_fanout_cap: int = DEFAULT_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP
    # /knowledge landing dials: hybrid-search result count and the
    # recently-updated browse list length (K1-S6).
    search_limit: int = DEFAULT_KNOWLEDGE_SEARCH_LIMIT
    recent_limit: int = DEFAULT_KNOWLEDGE_RECENT_LIMIT
    # How many landing rows get metadata chips: one lithos_read per distinct
    # row, since neither lithos_search nor lithos_list carries the fields.
    list_chip_fanout_cap: int = DEFAULT_KNOWLEDGE_LIST_CHIP_FANOUT_CAP
    # Path prefixes that make a note intake (with any ``ingested-by:*`` tag),
    # splitting the landing into "Your notes" and "Recent intake" (§7.1).
    intake_path_prefixes: tuple[str, ...] = DEFAULT_KNOWLEDGE_INTAKE_PATH_PREFIXES
    # How many tags /knowledge/tags renders before "N more — narrow the filter".
    tags_page_limit: int = DEFAULT_KNOWLEDGE_TAGS_PAGE_LIMIT
    # Seconds the knowledge graph's edge-table snapshot is served before the
    # next read refetches it (K2 D2).
    graph_edge_table_ttl_s: int = DEFAULT_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S
    # A fetched edge table with more rows than this is not held; only
    # type=/namespace=-filtered reads are served (K2 D2).
    graph_edge_table_max_edges: int = DEFAULT_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES
    # A focus graph with more nodes than this is refused, naming the depth or
    # weight filter that would bring it under (K2 D3).
    graph_focus_max_nodes: int = DEFAULT_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES
    # The depth a focus graph opens at: 1 or 2 hops of typed edges (K2 D3).
    graph_default_depth: int = DEFAULT_KNOWLEDGE_GRAPH_DEFAULT_DEPTH
    # Seconds a note's graph facts (title, type, status, namespace,
    # confidence, lede) are served before the next draw re-reads them (K2 D4).
    graph_note_facts_ttl_s: int = DEFAULT_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S
    # lithos_read(max_length=1) calls one graph render may spend (K2 D4).
    graph_title_fanout_cap: int = DEFAULT_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP
    # A type=/namespace= graph with more nodes than this is refused, naming
    # the weight filter that would bring it under (K2 D11).
    graph_global_max_nodes: int = DEFAULT_KNOWLEDGE_GRAPH_GLOBAL_MAX_NODES
    # Typed edges below this weight are hidden unless min_weight= says
    # otherwise; the page states how many (K2 D6).
    graph_min_weight_default: float = DEFAULT_KNOWLEDGE_GRAPH_MIN_WEIGHT_DEFAULT


@dataclass(frozen=True)
class GraphConfig:
    """Task dependency graph pages (§5.7) — the four knobs T2 introduces.

    ``cache_ttl_s`` is the staleness bound on the per-task edge cache, and it
    is a real bound rather than a formality: edge upserts emit no event
    upstream (ROADMAP ledger #1), so an edge another agent adds is invisible
    until this expires or a task event lands on one of its endpoints.
    ``max_tasks`` counts ghosts, and a page scope above it is refused rather
    than rendered unreadably.
    """

    cache_ttl_s: int = DEFAULT_GRAPH_CACHE_TTL_S
    max_tasks: int = DEFAULT_GRAPH_MAX_TASKS
    fetch_concurrency: int = DEFAULT_GRAPH_FETCH_CONCURRENCY
    mini_graph_max_nodes: int = DEFAULT_GRAPH_MINI_GRAPH_MAX_NODES


@dataclass(frozen=True)
class WritesConfig:
    """Curated write actions (§5C) — the identity fallback and the cancel step.

    ``default_operator`` is the identity a browser with no ``lens_operator``
    cookie acts under (§5C.5), so a single-operator install has no ceremony;
    empty means "none", and every write affordance then resolves to the
    "choose an operator to act" link instead. It is validated at load against
    the SAME rule as the cookie (``operator.valid_operator_id``), because an
    id no surface can render is a deployment mistake worth failing on rather
    than a write attributed to junk.

    ``confirm_cancel`` keeps the consequence-aware confirm page in front of a
    cancel (REQUIREMENTS §5C.2); with it false the same facts appear on the
    receipt instead. Read by W6 — the knob ships here so the config surface
    is complete in one slice rather than growing per action.
    """

    default_operator: str = DEFAULT_WRITES_DEFAULT_OPERATOR
    confirm_cancel: bool = DEFAULT_WRITES_CONFIRM_CANCEL


@dataclass(frozen=True)
class LithosLensConfig:
    environment: str
    greeting: str
    storage: StorageConfig
    logging: LoggingConfig
    lithos: LithosConfig
    tasks: TasksConfig
    events: EventsConfig
    llm: LLMConfig
    telemetry: TelemetryConfig
    ui: UIConfig
    health: HealthConfig
    knowledge: KnowledgeConfig
    graph: GraphConfig
    writes: WritesConfig
