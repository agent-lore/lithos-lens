---
title: Lithos Lens — Requirements Document
version: 0.8.0
date: 2026-07-07
status: draft
tags: [lithos-lens, requirements, design, architecture]
---

# Lithos Lens — Requirements Document

> [!abstract] Project Summary
> **Lithos Lens** is a local web UI for observing and steering the Lithos coordination layer and for browsing and curating a Lithos knowledge base. It hosts two first-class views inside a single FastAPI app:
> - **Tasks View** — a **graph-native** dashboard over the Lithos task graph (typed edges, epics, gates, computed ready/blocked frontiers), with a small set of **curated write actions** (complete gates, reopen, cancel, create, add dependencies).
> - **Knowledge Browser** — real note rendering with wiki-links, search, related/back-link panels, an interactive typed-edge graph (Cytoscape.js), cognitive search backed by `lithos_retrieve`, feedback via frontmatter patches, and conflict resolution.
>
> Lens is a pure Lithos MCP client by default — zero runtime dependency on the Influx ingestion container; all data is sourced from Lithos. Lens may optionally call an LLM directly **when explicitly enabled** (`LITHOS_LENS_LLM_ENABLED=true`) for findings curation and synthesis; with the flag off Lens remains a pure MCP client.
>
> This document holds **durable product requirements only**. Milestone sequencing, status, and the upstream-Lithos dependency ledger live in [`docs/ROADMAP.md`](./ROADMAP.md); shipped behaviour is described by [`docs/SPECIFICATION.md`](./SPECIFICATION.md); execution detail for in-flight milestones lives in the just-in-time PRDs under [`docs/prd/`](./prd/).

> [!note] v0.8 changelog
> v0.8 rewrites the Tasks surface around **Lithos 0.4.0's task graph**: typed task edges (`blocks`, `parent_child`, `discovered_from`, `waits_on_gate`), task types (`task`/`epic`/`gate` — gates: human/timer/ci/pr/external_task), computed ready/blocked frontiers with classified blockers, spawn/reopen lifecycle, `lithos_task_get`, `resolved_since` filtering, and the `task.updated`/`task.reopened` events. The Operator View is restructured (Epic strip → Needs attention → Gates → In progress → Ready → Blocked), the attention model is rebuilt graph-aware (the old `expired-claim` rule was unobservable and is removed), the Planning View is rebased on the frontier, and a new **Curated Write Actions** contract (§5C) replaces every "strictly read-only" statement. Part C is reordered around a real Note View (server-rendered markdown, wiki-links, related panel) followed by search, graph, and later surfaces. The legacy `claimed_state` filter and `visible_cap` claim fan-out are deprecated (§4.4). The old §17 implementation plan is deleted — sequencing now lives exclusively in `docs/ROADMAP.md`. Scale posture is updated to observed production reality: **hundreds of open tasks, thousands of notes**.

> [!note] Earlier changelogs (condensed)
> v0.5 incorporated Paperlens-review ideas (synthesis, comparison, reading paths, centrality overlay). v0.6 promoted the document into four parts and added the Tasks View as a peer of the Knowledge Browser. v0.7 split the Tasks surface into Operator (`/tasks`) and Planning (`/tasks/plan`) routes, made project tagging normative, and added the recent-findings drawer, agent role chips, and title-badge notifications — all of which survive in this version.

---

## Table of Contents

### Part A — Common Core
- [[#1. Goals & Non-Goals]]
- [[#2. Architecture Overview]]
- [[#3. Infrastructure & Deployment]]
- [[#4. Configuration]]

### Part B — Tasks View
- [[#5. Tasks View — Operator View]]
- [[#5A. Tasks View — Planning View]]
- [[#5B. Project Tracking Conventions]]
- [[#5C. Curated Write Actions]]

### Part C — Knowledge Browser
- [[#6. Note View]]
- [[#7. Knowledge Search]]
- [[#8. Knowledge Graph View]]
- [[#9. Feed View]]
- [[#10. Feedback Mechanism]]
- [[#11. Conflict Resolution UI]]
- [[#12. Deferred Surfaces — Comparison & Reading Paths]]

### Part D — Reference
- [[#13. Settings View]]
- [[#14. Resilience & Error Handling]]
- [[#15. Observability]]
- [[#16. API Reference]]

---

# Part A — Common Core

The common-core sections describe behaviour, infrastructure, and configuration shared by every view (Tasks View, Knowledge Browser, and any future view). View-specific behaviour lives in Parts B and C.

---

## 1. Goals & Non-Goals

### Goals

#### Common
- Provide a low-latency local browser UI over the Lithos coordination layer and a Lithos knowledge base
- Two first-class roles — a **task dashboard** (observe the task graph, act on it through a curated write set) and a **knowledge browser** — sharing one FastAPI app, one MCP client, and one `base.html` shell with a top-nav view switcher
- Operate purely as a Lithos MCP client when `LITHOS_LENS_LLM_ENABLED=false` — no dependency on the Influx runtime
- Subscribe to the Lithos SSE event stream once (a shared events module) and let any view consume the events it cares about
- **Curated writes, not CRUD**: Lens exposes a small, deliberate set of operator actions (§5C) and nothing beyond it. The actions are always available — there is no read-only mode (§5C.1).
- Scale posture: the production deployment Lens observes today runs **~330 open tasks (311 `task`, 21 `epic`) across ~20 projects and ~2,900 knowledge notes**. Lens MUST be designed for *hundreds of open tasks and thousands of notes* — not tens — and SHOULD remain usable into the low thousands of open tasks before requiring upstream bulk-fetch support (see the ROADMAP dependency ledger).
- Optional LLM-backed features ("most significant findings" curation, answer synthesis, complexity slider) behind a single config flag, gracefully degrading when disabled (sequencing: ROADMAP X1)
- Minimal stack: FastAPI + HTMX + Cytoscape.js + markdown-it-py; no heavy JS framework, no build step. Every graph surface has a **no-JS text baseline**; Cytoscape is progressive enhancement.

#### Tasks View
- Two co-equal routes sharing the same data, MCP client, and SSE subscription:
  - **Operator View (`/tasks`)** — "what can actually happen next, and what needs me?" Live dashboard structured by the computed ready/blocked frontier. Primary surface.
  - **Planning View (`/tasks/plan`)** — "what should happen next?" Human-actionable queue (gates first), starvation/bottleneck/stalled signals, throughput.
- Section structure is derived from **Lithos-computed graph state** (`lithos_task_ready` / `lithos_task_blocked`), never from Lens-side inference. Lens MUST NOT re-implement the readiness predicate.
- Gates — the part of the graph that is explicitly the operator's job — get a first-class section, with human gates surfaced above all other gate types.
- Epics roll up (progress chips) instead of polluting open-task counts.
- A dependency graph page (`/tasks/graph`) and a task-detail mini-graph make `blocks` chains, gates, and hierarchy visually legible.
- Curated write actions (§5C): complete gates (human and external-task gates directly; timer, CI and PR gates behind a "proceed anyway" confirm step), reopen, cancel with consequence preview, create task/epic/gate, add dependency edges — attributed to a named human operator identity distinct from the Lens service agent.
- Auto-update via the shared SSE event subscription, with `Last-Event-ID` replay on reconnect and a polling fallback.
- Findings link to the Knowledge Browser via explicit `finding.knowledge_id` (no inference, no heuristics).

#### Knowledge Browser
- A real **Note View**: server-rendered markdown (safe by default), clickable wiki-links via a Lens-side resolver, metadata chips, related/back-links panel, "produced by task" chip
- Search at `/knowledge`: `lithos_search` first, evolving to `lithos_retrieve` as the default engine with graceful fallback
- Interactive graph view with Cytoscape.js rendering typed LCMA edges, wiki-links, and provenance — ego-graph (focus) mode first
- Feedback controls that patch note frontmatter via `lithos_note_update` (never round-tripping the note body)
- Conflict resolution UI for LCMA `contradicts` edges
- Feed, note comparison, and reading paths are preserved as requirements but deferred (see ROADMAP)

### Non-Goals

- Editing note content inline (that's Obsidian's job — or direct MCP tools)
- Running its own ingestion — Lens never writes source research notes from scratch. It may write narrow Lens-authored operational data only where explicitly specified; feedback is written as frontmatter patches on existing notes.
- Hosting an external collaboration surface — single-operator, trusted local network only (see §5C.1 for the explicit security boundary)
- **Arbitrary task CRUD or claim management** — Lens's writes are limited to the curated action set in §5C. Lens never claims, renews, or releases task claims on behalf of agents, and never edits task titles/descriptions/tags. Agents doing work talk to the Lithos MCP API directly, not through Lens.
- Running its own task scheduler, cron, or worker — Lens observes and nudges; it does not orchestrate
- Quiz / flashcard generation
- Hosting embeddings or running its own vector index — semantic projections are deferred and depend on Lithos exposing embeddings via a future MCP tool

---

## 2. Architecture Overview

```
┌──────────────────────────────────────────────────────────────────┐
│                         DOCKER NETWORK                            │
│                                                                   │
│  ┌──────────────┐     ┌──────────────┐     ┌─────────────────┐   │
│  │    LITHOS    │◀────│    INFLUX    │     │  LITHOS-LENS    │   │
│  │              │     │  (optional   │     │   (web UI)      │   │
│  │  knowledge   │     │  ingestion)  │     │                 │   │
│  │  store +     │     │              │     │  stateless      │   │
│  │  task graph  │     │  scheduled   │     │  HTTP server    │   │
│  │  MCP API +   │     │  batch job   │     │                 │   │
│  │  SSE events  │     │              │     │                 │   │
│  └──────────────┘     └──────────────┘     └────────┬────────┘   │
│          ▲       ▲                                   │            │
│          │       └─── SSE event stream ──────────────┤            │
│          └─────────── MCP API (reads + writes) ───── │            │
│                                                       ▼            │
│                                                ┌──────────────┐    │
│                                                │   BROWSER    │    │
│                                                │  (human UI)  │    │
│                                                └──────────────┘    │
└──────────────────────────────────────────────────────────────────┘
                                                       │
                            (LLM API, optional) ───────┤
                                                       ▼
                                                (Anthropic / OpenAI / Ollama)
```

> [!important] Lens is Influx-independent
> **Lithos Lens has zero runtime dependency on the Influx ingestion container.** It is a pure Lithos MCP client. All knowledge and coordination data — notes, feedback, graph edges, tasks, claims, and findings — comes from Lithos. Lens MAY optionally mount the `influx-archive` volume read-only to serve archived PDFs/HTMLs and the `influx-config` volume to display Influx settings; **both mounts are optional** and every Lens feature except archive serving and Influx-config display works without them.

> [!note] Optional LLM client
> When `LITHOS_LENS_LLM_ENABLED=true`, Lens additionally talks to an LLM provider (Anthropic / OpenAI / Ollama via LiteLLM) for "most significant findings" curation in the Tasks view and synthesis in the Knowledge Browser. With the flag off, all LLM-dependent UI surfaces are hidden and Lens remains a pure MCP client. When Lithos exposes a synthesis tool (`lithos_synthesize` or equivalent), Lens prefers the MCP path and treats the local LLM as a fallback. Sequencing: ROADMAP X1.

> [!note] Single SSE subscription
> Lens opens **one** SSE connection to Lithos at app start. Each view registers for the event types it cares about; the connection is shared. Browser tabs never connect to Lithos directly — they connect to Lens's own `/tasks/events` re-broadcast endpoint. See §5.8.

### Key Design Decisions

| Decision | Choice | Rationale |
|----------|--------|-----------|
| Deployment | Single Docker container hosting both views | Independent restartability vs Lithos / Influx; one app, one process, one SSE connection |
| App structure | Single FastAPI app with view-specific routers sharing a `base.html` shell | Lets views share session state, the MCP client, and the event stream without coordination overhead |
| Lithos communication | Lithos MCP API (single shared MCP-over-SSE session for tool calls) + Lithos `GET /events` SSE stream (push) | One MCP transport for request/response, one SSE stream for push events; both supplied by Lithos |
| Task/knowledge partitioning | Section membership and readiness come from Lithos (`task_ready`/`task_blocked`); Lens joins id-sets, never re-derives | Timer gates and NULL-safe gate handling are evaluated inside Lithos at query time; re-deriving readiness from edges in Lens is a correctness trap |
| Graph rendering | Cytoscape.js as progressive enhancement over a text baseline | Handles typed edges and DAG layouts; the no-JS baseline keeps every graph surface usable without scripting |
| Markdown rendering | Server-side `markdown-it-py`, safe by default (§6.2) | No client-side rendering of untrusted note content; no sanitizer dependency needed when raw HTML is never emitted |
| Writes | Curated action set through one write funnel, form-encoded POSTs, refresh-after-write | Small blast radius, no optimistic state, one audited path to Lithos |
| Frontend | FastAPI + HTMX + Cytoscape.js | No build step; minimal stack; HTMX SSE extension drives live updates |
| Styling/assets | Vendored, pinned static assets (`static/`) with app CSS | Local-first/offline behaviour; no CDN supply-chain or runtime dependency |
| Config format | TOML + env overrides | Consistent with Lithos conventions |
| OTEL | Required packages, on by default, exercised in CI | Lens joins the shared `lithos-observability` stack. Deliberately NOT the sibling services' optional-`otel`-extra posture: an enabled-path test that skips when a package is absent is not a test. `telemetry.enabled` governs export, not whether instrumentation exists |
| LLM access | Optional, env-gated LiteLLM client (`LITHOS_LENS_LLM_*`) | Provider-agnostic across OpenAI, Anthropic, OpenRouter, Ollama; prefers MCP synthesis when Lithos ships it |
| Centrality computation | Client-side in Cytoscape | Lithos exposes edges but no centrality scores; computing in the browser operates on the already-loaded graph |
| SSE event handling | Single shared subscription, fan-out via in-process pub/sub | Avoids N independent SSE connections; scope-aware normalization (§5.8.2) |

### Shared Application Surface

The following concerns are shared by every view and constitute the "common core": the FastAPI app and top-nav shell, the typed TOML+env config loader, the Lithos MCP client (one shared session), the shared events subscription and in-process hub, the optional LiteLLM wrapper, OTEL setup (providers, the FastAPI/httpx instrumentation, and the trace context stamped onto every log record), and the base template. The authoritative module layout is documented in [`docs/SPECIFICATION.md`](./SPECIFICATION.md) and enforced by `docs/architecture.toml` guardrail tests; this document does not duplicate it.

---

## 3. Infrastructure & Deployment

### Container

| Container | Base image | Purpose |
|-----------|-----------|--------|
| `lithos-lens` | `python:3.12-slim` | Web UI hosting both Tasks View and Knowledge Browser |

### Volumes

| Volume | Lens mount | Purpose |
|--------|------------|---------|
| config/data | `/data` | Holds `lithos-lens.toml` (`LITHOS_LENS_CONFIG=/data/lithos-lens.toml`) and the Lens data dir (`LITHOS_LENS_DATA_DIR=/data`). This is the mount the shipped `docker/docker-compose.yml` uses. |
| `influx-archive` *(optional, future)* | `/archive` (ro) | Serve archived PDFs/HTMLs inline (Knowledge Browser). When absent, archive links are hidden. |
| `influx-config` *(optional, future)* | `/etc/influx` (ro) | Display the Influx TOML config in the settings view. When absent, that settings section is hidden. |

### Environment Files

Every TOML knob in §4 has a `LITHOS_LENS_*` environment override following the shipped naming convention (`[tasks].frontier_limit` → `LITHOS_LENS_TASKS_FRONTIER_LIMIT`; verify names against `config.py`, which is authoritative). Overrides for knobs whose milestone has not shipped yet (all `[tasks]` graph knobs, `[graph]`, `[writes]`, `[knowledge]`) land with that milestone's code — the convention below is the contract, not a promise that every name is wired today. The env files list the operationally interesting subset:

**`.env.dev`:**
```env
LITHOS_LENS_ENVIRONMENT=dev
LITHOS_LENS_HOST_PORT=7843
LITHOS_LENS_CONTAINER_NAME=lithos-lens
# Telemetry is on by default; unset endpoints simply export nothing.
OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:4318

# Lithos transport
LITHOS_LENS_LITHOS_URL=http://host.docker.internal:8765
LITHOS_LENS_SSE_EVENTS_PATH=/events            # default; SSE event stream endpoint
LITHOS_LENS_AGENT_ID=lithos-lens

# Tasks view — graph-native dashboard
LITHOS_LENS_TASKS_AUTO_REFRESH_INTERVAL_S=30     # polling fallback when SSE disconnects
LITHOS_LENS_TASKS_FRONTIER_LIMIT=500             # limit for task_ready / task_blocked
LITHOS_LENS_TASKS_EPIC_CACHE_TTL_S=600           # epic-strip subtree cache TTL; task events evict, 0 = off
LITHOS_LENS_TASKS_DEFAULT_TIME_RANGE_DAYS=30     # resolved_since window for Completed/Cancelled
LITHOS_LENS_TASKS_GATE_WAITING_ATTENTION_HOURS=24
LITHOS_LENS_TASKS_CLAIM_EXPIRING_SOON_MINUTES=10
LITHOS_LENS_TASKS_UNCLAIMED_READY_AGE_MINUTES=60
LITHOS_LENS_TASKS_DISPATCH_TRIGGER_TAG_PREFIXES=trigger:   # comma-separated; scopes rule 6 (empty = every ready task)
LITHOS_LENS_TASKS_STALE_OPEN_AGE_DAYS=7
LITHOS_LENS_TASKS_METRICS_DEBOUNCE_MS=2000       # client-side reconcile debounce
LITHOS_LENS_TASKS_RECENT_FINDINGS_DRAWER_SIZE=50
LITHOS_LENS_TASKS_STALLED_NO_FINDINGS_HOURS=24
LITHOS_LENS_TASKS_THROUGHPUT_WINDOW_DAYS=30
LITHOS_LENS_TASKS_BOTTLENECK_MIN_INFLIGHT=3
LITHOS_LENS_TASKS_BOTTLENECK_CONCENTRATION=0.7
LITHOS_LENS_TASKS_HUMAN_ACTIONABLE_TAG=human
# LITHOS_LENS_TASKS_HUMAN_AGENTS=dave,human      # agent IDs treated as human, unioned with registry type="human"

# Task graph pages
LITHOS_LENS_GRAPH_CACHE_TTL_S=30                 # per-task edge cache TTL
LITHOS_LENS_GRAPH_MAX_TASKS=300                  # page-scope size guard (ghosts count)
LITHOS_LENS_GRAPH_CORPUS_MAX_TASKS=1000          # internal corpus-scope bound (planning metrics)
LITHOS_LENS_GRAPH_FETCH_CONCURRENCY=16

# Curated writes (§5C)
# LITHOS_LENS_WRITES_DEFAULT_OPERATOR=dave
LITHOS_LENS_WRITES_CONFIRM_CANCEL=true

# Knowledge browser
LITHOS_LENS_KNOWLEDGE_SEARCH_LIMIT=20
LITHOS_LENS_KNOWLEDGE_RECENT_LIMIT=20
LITHOS_LENS_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP=30
LITHOS_LENS_KNOWLEDGE_INTAKE_PATH_PREFIXES=articles/,papers/,digests/   # comma-separated; empty = only the ingested-by:* tag
LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S=300         # knowledge graph edge-table snapshot TTL (K2 §8.2)
LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES=50000  # snapshot refused above this (K2 §8.2)
LITHOS_LENS_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES=250          # focus graph refused above this (K2 §8.2)
LITHOS_LENS_KNOWLEDGE_GRAPH_DEFAULT_DEPTH=1              # 1 or 2
LITHOS_LENS_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S=3600        # note facts cache TTL (K2 §8.2)
LITHOS_LENS_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP=300         # facts reads per graph render (K2 §8.2)

# Optional LLM client — disabled by default
LITHOS_LENS_LLM_ENABLED=false
# LITHOS_LENS_LLM_PROVIDER=anthropic             # LiteLLM provider prefix
# LITHOS_LENS_LLM_MODEL=anthropic/claude-haiku-4-5-20251001
# LITHOS_LENS_LLM_API_KEY=
# LITHOS_LENS_LLM_BASE_URL=
# LITHOS_LENS_LLM_EXTRA_HEADERS_JSON=
# LITHOS_LENS_LLM_MAX_TOKENS=2048
```

**`.env.prod`:** same keys with production values (`LITHOS_LENS_LITHOS_URL=http://lithos:8765`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318`). Production sets `LITHOS_LENS_WRITES_DEFAULT_OPERATOR` so the single operator is not prompted for an identity (§5C.5).

### `docker-compose.yml`

The authoritative Compose file is the checked-in `docker/docker-compose.yml`
(built from `docker/Dockerfile`); this section states the requirements it must
satisfy rather than duplicating it. The shipped shape:

```yaml
# docker/docker-compose.yml — the checked-in file is authoritative
services:
  lithos-lens:
    image: ${LITHOS_LENS_IMAGE:-lithos-lens:dev}
    pull_policy: never
    build:
      context: ..
      dockerfile: docker/Dockerfile
    container_name: ${LITHOS_LENS_CONTAINER_NAME:-lithos-lens}
    user: "${LITHOS_LENS_UID:-1000}:${LITHOS_LENS_GID:-1000}"
    ports:
      - "${LITHOS_LENS_HOST_PORT:-8000}:8000"
    extra_hosts:
      - "host.docker.internal:host-gateway"   # reach a host-run Lithos in dev
    volumes:
      - ${LITHOS_LENS_DATA_PATH:-./data}:/data
      # optional, future — Knowledge Browser archive/config serving:
      # - ${INFLUX_ARCHIVE_PATH:-./archive}:/archive:ro
      # - ${INFLUX_CONFIG_PATH:-./config}:/etc/influx:ro
    environment:
      - LITHOS_LENS_CONFIG=/data/lithos-lens.toml
      - LITHOS_LENS_DATA_DIR=/data
      - LITHOS_LENS_ENVIRONMENT=${LITHOS_LENS_ENVIRONMENT:-dev}
```

Requirements: a single service on `python:3.12-slim`; a `/health` container
health check; reachability of Lithos over the network (dev via
`host.docker.internal`); config supplied through `LITHOS_LENS_*` env plus the
`/data`-mounted TOML; optional read-only archive/config mounts for the
Knowledge Browser (future). Per-environment values come from
`docker/.env.<env>` (see `docker/.env.example`), applied by `run.sh`.

### `run.sh`

`docker/run.sh <env> <cmd>` wraps Compose with project name `lithos-lens-<env>`
and applies `docker/.env.<env>`. Supports `up | down | restart | logs | status`.

---

## 4. Configuration

Lens has minimal configuration of its own. The main runtime config comes from environment variables layered over a TOML file (see `lithos-lens.example.toml` for the shipped shape; tables are namespaced `[lithos-lens.*]`). This section is the **config reference**; prose elsewhere refers to knobs in `[section].key` shorthand.

```toml
[lithos-lens.ui]
default_view = "tasks"            # tasks | knowledge — landing view

[lithos-lens.lithos]
url = "http://localhost:8765"
mcp_sse_path = "/sse"
sse_events_path = "/events"
agent_id = "lithos-lens"          # the Lens SERVICE agent; operator identity is separate (§5C.5)

[lithos-lens.tasks]
auto_refresh_interval_s = 30      # polling fallback when SSE disconnects
default_time_range_days = 30      # resolved_since window for Completed/Cancelled sections
frontier_limit = 500              # limit passed to task_ready / task_blocked
epic_cache_ttl_s = 600            # epic-strip subtree cache TTL (s); task events evict sooner; 0 = off
gate_waiting_attention_hours = 24 # Needs-attention rule 3: human gate waiting
claim_expiring_soon_minutes = 10  # Needs-attention rule 4: claim expiring soon
unclaimed_ready_age_minutes = 60  # Needs-attention rule 6: ready-but-unclaimed
dispatch_trigger_tag_prefixes = ["trigger:"]  # rule 6 SCOPE: tags a fleet dispatches on; [] judges every ready task
stale_open_age_days = 7           # Needs-attention rule 5: stale open
project_tag_key = "project"       # tag-key reserved for the tag convention
metrics_debounce_ms = 2000        # client-side reconcile debounce on SSE bursts (server-side recompute: ROADMAP X1)
recent_findings_drawer_size = 50  # ring-buffer size for drawer + latest-finding line (warmup covers in-progress tasks only; no window knob)
stalled_no_findings_hours = 24    # Planning View stalled rule (fires on evidence only — see §5A.4)
bottleneck_min_inflight = 3       # Planning View agent-overload rule
bottleneck_concentration = 0.7    # one-agent claim share threshold
throughput_window_days = 30       # Planning View throughput resolved_since window
human_actionable_tag = "human"    # tag identifying tasks needing a human
human_agents = []                 # agent IDs treated as human, unioned with registry type="human" (§5A.3)

[lithos-lens.tasks.notifications]  # the title badge (§5.9) is always on and has no knob
desktop_optin = true              # show "Enable notifications" affordance (wiring: ROADMAP X1)

[lithos-lens.graph]                # task dependency graph pages (§5.7)
cache_ttl_s = 30                  # per-TASK edge cache TTL; task-event-evicted
max_tasks = 300                   # page-scope size guard (ghosts count); refuse and ask to narrow
fetch_concurrency = 16            # semaphore for the per-task edge_list fan-out
mini_graph_max_nodes = 40         # detail mini-graph cap (§5.5.2)
corpus_max_tasks = 1000           # internal corpus-scope bound feeding §5A metrics (lands with ROADMAP T2b); above it keystone is "not computed"

[lithos-lens.writes]               # curated write actions (§5C)
default_operator = ""             # operator identity fallback (§5C.5)
confirm_cancel = true             # consequence-aware cancel confirmation

[lithos-lens.knowledge]            # knowledge browser (Part C)
search_limit = 20                 # lithos_search / lithos_retrieve result limit
recent_limit = 20                 # size of each /knowledge browse section (your notes, recent intake)
related_title_fanout_cap = 20     # cap on cached lithos_read title lookups per related panel
list_chip_fanout_cap = 40         # landing rows given metadata chips (one lithos_read each; §7.1)
intake_path_prefixes = ["articles/", "papers/", "digests/"]  # paths that make a note intake (§7.1); [] = only the ingested-by:* tag
tags_page_limit = 500             # /knowledge/tags rows rendered before "N more — narrow the filter" (§7.1)
graph_focus_max_nodes = 250       # knowledge graph cap, focus (ego) mode
graph_global_max_nodes = 500      # knowledge graph cap, global mode
graph_default_depth = 1           # ego-graph hops, 1 or 2 (ROADMAP K2)
graph_min_weight_default = 0.1    # edges below this weight hidden by default (K2 §8.3)
graph_edge_table_ttl_s = 300      # edge-table snapshot staleness bound (K2 §8.2)
graph_edge_table_max_edges = 50000  # snapshot refused above this; filtered reads only (K2 §8.2)
graph_note_facts_ttl_s = 3600     # note title/facts cache TTL (K2 §8.2)
graph_title_fanout_cap = 300      # lithos_read(max_length=1) reads per graph render (K2 §8.2)

[lithos-lens.events]
enabled = true
reconnect_backoff_ms = [500, 1000, 2000, 5000, 10000]

[lithos-lens.llm]
enabled = false                   # overridden by LITHOS_LENS_LLM_ENABLED
provider = "anthropic"            # LiteLLM provider prefix
model = "anthropic/claude-haiku-4-5-20251001"
default_complexity = 3            # 1=beginner … 5=expert; per-session override allowed
max_tokens = 2048
base_url = ""
extra_headers_json = ""
synthesis_prefer_mcp = true       # use lithos_synthesize when available, else local LLM
findings_curation_enabled = true  # enables "most significant findings" (ROADMAP X1)

[lithos-lens.telemetry]
enabled = true                    # export on/off; overridden by LITHOS_LENS_OTEL_ENABLED
endpoint = ""                     # base OTLP/HTTP URL; falls back to OTEL_EXPORTER_OTLP_ENDPOINT
console_fallback = false
service_name = "lithos-lens"
export_interval_ms = 30000
```

### 4.1 Common Core Startup Contract

At process startup Lens performs the following steps in order:

1. Load TOML config and environment overrides into a typed config object.
2. Configure structured stdout logging.
3. Configure OTEL. The packages are required dependencies, so this always runs; `telemetry.enabled` (env: `LITHOS_LENS_OTEL_ENABLED`) governs whether providers are installed at all, and the configured endpoint governs whether anything is exported. Trace context is stamped onto every log record from here on, so step 2's logging gains `trace_id`/`span_id` for any record written inside a request.
4. Create the Lithos MCP client (one shared MCP-over-SSE session reused across all tool calls).
5. Attempt startup auto-registration of the **service agent**:

```python
lithos_agent_register(
    id=config.lithos.agent_id,  # "lithos-lens"
    name="Lithos Lens",
    type="web-ui",
)
```

6. Start the shared Lithos `/events` subscriber if event streaming is enabled, passing a server-side `types=` filter for the consumed event set (§16.1.1).
7. Start cached health probes for Lithos, events, and LLM.
8. Mount routers and serve HTTP.

Boot must succeed even when Lithos is unreachable. In that case Lens starts in degraded mode, `/health` reports `lithos="unreachable"`, and UI routes render degraded panels rather than crashing.

There is **no graph-feature detection**: Lens targets Lithos ≥ 0.4 and does not probe for the task-graph tools. A server that does not serve them fails the frontier reads, which is an outage as far as Lens is concerned and degrades exactly like one (§14).

### 4.2 LiteLLM Configuration Contract

When `llm.enabled = false`, Lens must not import or initialize LiteLLM eagerly.

When `llm.enabled = true`, Lens validates configuration shape at startup but does not require a paid completion call to pass readiness. Per-feature LLM failures are surfaced as non-blocking UI errors.

| Config | Env | Required when enabled | Notes |
|--------|-----|-----------------------|-------|
| `llm.model` | `LITHOS_LENS_LLM_MODEL` | Yes | LiteLLM model string, e.g. `openai/gpt-4.1-mini`, `anthropic/claude-...`, `ollama/...` |
| `llm.provider` | `LITHOS_LENS_LLM_PROVIDER` | No | Metadata; the model string is authoritative |
| `llm.api_key` | `LITHOS_LENS_LLM_API_KEY` | Provider-dependent | Not required for local Ollama |
| `llm.base_url` | `LITHOS_LENS_LLM_BASE_URL` | No | LiteLLM `api_base` for OpenRouter/local gateways |
| `llm.extra_headers_json` | `LITHOS_LENS_LLM_EXTRA_HEADERS_JSON` | No | JSON object for provider-specific headers |
| `llm.max_tokens` | `LITHOS_LENS_LLM_MAX_TOKENS` | No | Default 2048 |

### 4.3 Static Asset Policy

Production Lens serves frontend dependencies from pinned vendored files under `static/vendor/`; it does not depend on public CDNs at runtime.

Required policy:
- Vendor HTMX, the HTMX SSE extension, Cytoscape.js, and any precompiled CSS bundle into `static/vendor/`
- Record asset names, versions, source URLs, and checksums in `docs/vendor-assets.md`
- Keep `lens.css` app-owned and small
- Do not use Tailwind CDN in production; if utility CSS is desired, check in a precompiled CSS file
- Development may temporarily use CDN assets during prototyping, but committed default templates should reference vendored assets

### 4.4 Deprecated Configuration

The following pre-graph knobs are **deprecated**. For one release Lens MUST parse and ignore them (with a deprecation log line at startup); after that they are removed from the config schema:

| Deprecated | Replacement |
|------------|-------------|
| `[tasks].visible_cap` | Nothing — the per-row claim fan-out it capped is gone. Claims arrive inline via `with_claims=true`; there is no "Unknown claim state" tail. |
| `[tasks].project_convention` (and `LITHOS_LENS_TASKS_PROJECT_CONVENTION`) | Nothing — `?project=` matches a row under **either** convention (§5B.1), so there is no posture to select. Both spellings are still **parsed onto the effective config** and still validated (a value naming no convention is a config error, from either spelling), each logging its own one-time notice; nothing reads the result, and §13 lists it as parsed-and-ignored. `[tasks].project_tag_key` is unaffected: it spells the tag convention, it is not a posture. |
| `?claimed_state=` URL parameter (and its `[tasks].default_status_groups` interaction) | Nothing — section membership is structural (§5.3). Legacy URLs containing `claimed_state` are silently ignored so old bookmarks degrade gracefully. |

---

# Part B — Tasks View

The Tasks View is a **graph-native** surface over the Lithos coordination layer — tasks, typed task edges, epics, gates, claims, and findings — split across two co-equal routes that answer different questions:

- **Operator View (§5)** at `/tasks` — "what can actually happen next, and what needs me?" Live dashboard structured by the computed ready/blocked frontier. Primary surface.
- **Planning View (§5A)** at `/tasks/plan` — "what should happen next?" Human-actionable queue, project health, throughput.

Project tracking conventions (§5B) are normative for both. The curated write actions (§5C) attach to both surfaces when enabled. Switching routes via the top-nav resets view-specific filter state — the views answer different questions and shouldn't co-mingle filters.

**Graph features require Lithos ≥ 0.4** (the task-graph release) — the minimum supported server, not a runtime branch. Lens does not detect the version or carry a pre-0.4 mode; against a server without the frontier tools those reads simply fail, and the dashboard degrades as it does for any failed frontier read (§14).

---

## 5. Tasks View — Operator View

### 5.1 Purpose & Scope

The Operator View is the primary Tasks surface and the default landing route. Its job is to answer **"what can actually happen next, and what needs my attention right now?"** — a glance-able operational dashboard whose structure *is* the task graph.

It surfaces, in priority order:
- **Structural failures and escalations** — unsatisfiable blockers, dependency cycles, long-waiting human gates, claims about to expire, stale or unpicked ready work
- **Gates** — the external waits, human ones first, because resolving them is the operator's job
- **What's actively in flight**, what's **ready to pick up**, and what's **blocked and why**
- Recent completions and cancellations as confirmation, not as primary content

The view consumes (reads):
- `lithos_task_list(status="open", with_claims=true)` — the master open set, including epics and gates, with claims inline
- `lithos_task_ready(limit=frontier_limit, with_claims=true)` — the feasible frontier
- `lithos_task_blocked(limit=frontier_limit)` — blocked tasks with structured blocker reasons (`task` / `gate` / `blocker_unsatisfiable` / `cycle`)
- `lithos_task_list(status="completed"|"cancelled", resolved_since=…)` — recently resolved work
- `lithos_task_children(epic_id, recursive=true, include_closed=true)` — epic rollups
- `lithos_task_get(task_id)` / `lithos_task_status(task_id)` / `lithos_task_edge_list(task_id)` / `lithos_finding_list(task_id)` — detail surfaces
- `lithos_agent_list()`, `lithos_stats()` — filter dropdowns, human identity (§5A.3), summary signals
- `lithos_read(id, max_length=…)` — resolving `finding.knowledge_id` to note titles
- the Lithos SSE event stream (§5.8)

Constraints the UI must respect (documented as such; the asks live in the ROADMAP dependency ledger):
- **Expired claims are unobservable.** Lithos filters expired claims out of every read at query time, so a claim past expiry vanishes silently from `task_status` and `with_claims` payloads. Lens MUST NOT render "expired claim" states or infer that a claim was released; the observable substitute is the *claim expiring soon* attention rule (§5.2.2).
- **Timer-gate resolution emits no event.** A timer gate becomes satisfied by query-time evaluation of `ready_at`; nothing is pushed. Lens self-schedules a refresh (§5.2.3).
- **`lithos_task_edge_upsert` emits no event**, and there is **no bulk graph fetch**. See §5.7 and §5C for the workarounds. (`lithos_task_edge_delete` exists upstream since Lithos 0.6.0; Lens does not use it yet — ROADMAP ledger #2.)

### 5.2 Operator View Structure

The Operator View renders, top-to-bottom, the following sections. Each is rendered server-side at page load and refreshed in place by the debounced client reconcile the SSE pipeline drives (§5.8.4).

```
┌─────────────────────────────────────────────────────────────┐
│  Top-nav: [Tasks] [Tasks · Plan] [Knowledge ▾]   (N) Lens   │
│  Filter bar: project | tag | agent | since   ·  live badge  │
├─────────────────────────────────────────────────────────────┤
│  Epic strip:  auth-rework ▓▓▓░ 5/8   loom-arch ▓░░░ 2/9  …  │
├─────────────────────────────────────────────────────────────┤
│  ⚠ Needs attention  (severity-ordered; reason chips)         │
├─────────────────────────────────────────────────────────────┤
│  ⏸ Gates            (human first w/ waiter counts;           │
│                      timer countdowns)                       │
├─────────────────────────────────────────────────────────────┤
│  ▶ In progress      (open workable, ≥1 active claim)         │
├─────────────────────────────────────────────────────────────┤
│  ● Ready            (the frontier, unclaimed — "next up")    │
├─────────────────────────────────────────────────────────────┤
│  ◼ Blocked          (blocker chips per row)                  │
├─────────────────────────────────────────────────────────────┤
│  ▸ Not classified   (frontier-limit overflow tail)           │
├─────────────────────────────────────────────────────────────┤
│  ▸ Completed (12 in last 30 days)         [collapsed]        │
│  ▸ Cancelled (3 in last 30 days)          [collapsed]        │
└─────────────────────────────────────────────────────────────┘
```

**Single-placement rule.** Every open row appears in **exactly one** section. Epics render only in the strip; gates only in the Gates section; a row promoted into Needs attention is removed from whichever workable section it would otherwise occupy; claimed-but-blocked rows render in In progress with a `blocked` decoration (not in Blocked). Section header counts MUST agree with rendered rows.

#### 5.2.1 Epic strip

- One chip per **open epic that has work on this board**, showing title and a done/total progress fraction computed from `lithos_task_children(epic_id, recursive=true, include_closed=true)` — completed descendants over all descendants.
- Clicking an epic chip scopes the entire dashboard to that epic's descendant set (URL: `?epic=<id>`), composing with the other filters.
- Epics never appear in the workable sections or their counts (Lithos excludes them from both frontiers).

**Scoping rule (2026-09).** A chip's link is *the active filters plus `?epic=<id>`*, so the strip MUST follow those filters or most of it leads to boards that cannot match anything. The rule, stated so the two possible readings cannot be confused:

- An open epic is listed when **at least one of its recursive descendants is among the rows this board renders** under the active tag/project/agent/status filters. Membership is decided by the **descendants**, never by the epic's own tags or `metadata.project` — an epic tagged for the filtered project whose children are not is exactly the dead-end chip this rule exists to remove, and a cross-project epic with children in the filtered project is exactly the chip an operator is looking for. It costs no extra read: the subtree is already in hand for the counts.
- "Rows this board renders" means rows that can be **placed**: open workable tasks and gates (a gate renders in the Gates section, so an epic whose only matching descendant is a gate is a live chip). A descendant that *rolls up* — a nested epic, or any open type the board does not render as a row — is not a row, so a chip resting only on one is the same dead end and is dropped too. Resolved descendants have no such test: every terminal row renders in its section, epics included.
- The rows "this board renders" are computed with the same predicate the sections use, over the statuses actually shown, **without** the `?epic=` scope itself — so the strip is identical whichever chip is selected and the operator can always move between epics.
- On an **unnarrowed** board (no tag/project/agent filter and no status subset — `since` windows the resolved reads and does not narrow, as elsewhere in §5.4.2) the strip is unscoped: one chip per open epic, the whole-corpus summary. A childless open epic keeps its `0/0` chip there.
- The **selected** epic always keeps its chip, even when the other filters leave nothing under it: the chip is the live scope and the way back out.
- The strip MUST NOT shorten silently. The open epics it omitted are counted beside the chips (`N more epics have no tasks on this board`), and that count stands alone when the filters emptied every chip — a strip that simply vanished would read as a corpus with no epics.
- When the board is scoped to an epic and renders no row — the kept selected chip, or a shared `?epic=` URL — the page MUST explain why, **instead of** the per-section "no match" lines, which never mention the epic and blame the filters alone. The two reasons are different and MUST NOT be conflated, because the fix for each is the opposite of the other:
  - **nothing survived the filters** → `No tasks under this epic match these filters`, with a link to the epic without the other filters (widening helps);
  - **matching descendants survived, but none of them is a row this board renders** (they are sub-epics, or a type Lens cannot place) → `Nothing under this epic renders as a row`, naming how many rolled up (widening would not help).
- Every statement above is a claim about the FILTERS, so it stands down exactly when a window **this board displays** failed to load: the strip is **not scoped** (every open epic keeps its chip), nothing is counted as hidden, and neither explanation renders — those rows are unknown, not filtered out, and the load-error banner is the honest account of that board. A read that cannot hide a row (stats, the agent list, another epic's children) is NOT that uncertainty and must not silence an explanation Lens can support.
- The same rule binds the ordinary section lines, per window: a section whose read did not answer MUST say so (`Completed tasks could not be loaded … whether any match these filters is unknown`) rather than `No completed tasks match these filters`, which contradicts the banner directly above it. Only that section — the windows that answered keep the filter wording, and a window that answered with rows still renders them.
- The rolled-up count the empty-open-side panel reports counts **every** open row the board cannot place, epics and unknown future task types alike — a row withheld from every surface must never let the healthy stripe claim an empty board.

The read count follows the number of **open epics** (one recursive children call each), not the number of chips: scoping is applied to the display, after the subtrees are read. Those reads go through a per-epic subtree cache (`[tasks].epic_cache_ttl_s`, default 600 s), evicted by any task event that can change an epic's counts or members and flushed on `task.created` and `lens.refresh`. The cache is used only while Lens's event stream is live, since events are what keep it current: with events disabled or the upstream down, every render reads every subtree, and leaving `live` empties it. While live, a refresh with nothing changed under the epics reads no subtree at all; before the cache, these reads were most of production Lithos's traffic (Lithos task f7b86374). That count is bounded in flight rather than capped — see `epic_strip.EPIC_FANOUT_BATCH` — because a capped strip would drop epics rather than describe them. (This replaces the original "the epic count is expected to stay small (tens)": at ~20 projects the corpus outgrew it, and the strip became a wall of chips most of which matched nothing on the board showing them.)

#### 5.2.2 Needs attention — severity model v2

A **severity-ordered single list** of open rows that trigger any of the following rules, evaluated over the joined dashboard snapshot. Within each severity tier, rows sort oldest-first (most persistent problem first).

| # | Rule | Meaning | Source | Knob (default) |
|---|------|---------|--------|----------------|
| 1 | **Unsatisfiable blocker** | A predecessor or gate was **cancelled** — this task can never become ready without intervention | `task_blocked` blockers, `kind="blocker_unsatisfiable"` | — (intrinsic) |
| 2 | **Dependency cycle** | The blocking chain forms a cycle; the blocker `message` names the members | `task_blocked` blockers, `kind="cycle"` | — (intrinsic) |
| 3 | **Human gate waiting** | An open `gate_type="human"` gate has waited longer than the threshold | gate rows + `created_at` | `gate_waiting_attention_hours` (24) |
| 3b | **PR needs a decision** | An open `gate_type="pr"` gate whose loom-written `reconciliation_state` is `needs_human` (**immediately** — no wait), or has been `gate_failed` for longer than the threshold | gate rows + `reconciliation_state` / `reconciliation_since` (§5.2.3) | `gate_waiting_attention_hours` (24), for the `gate_failed` half only |
| 4 | **Claim expiring soon** | An active claim's `expires_at − now` is below the threshold — likely-abandoned work, surfaced *before* the claim silently vanishes | inline claims | `claim_expiring_soon_minutes` (10) |
| 5 | **Stale open** | A workable open task older than the threshold | master list `created_at` | `stale_open_age_days` (7) |
| 6 | **Ready but unclaimed** | A task on the ready frontier, with zero claims, **carrying a dispatch trigger tag**, older than the threshold — a fleet was expected to pick this up and has not | ready join + tags | `unclaimed_ready_age_minutes` (60), `dispatch_trigger_tag_prefixes` (`["trigger:"]`) |

Deliberate changes from the pre-graph model, both forced by observed Lithos semantics:
- The old **`expired-claim` rule is removed** — it can never fire (expired claims are unobservable; see §5.1). Rule 4 is the observable replacement. A Lens-side claim ledger was considered and rejected: it dies on Lens restart and lies after Lithos restarts.
- The old **`unclaimed-old` rule becomes ready-aware** (rule 6). A **blocked** task being unclaimed is *correct behaviour*, not a warning — flagging it was a structural false positive.
Rule 3b (2026-09, T2b) is rule 3 seen through a different gate type: a PR loom can no longer move on its own is a decision waiting on a person. It fires with **no age threshold** on `needs_human` because loom recomputes that state on every sweep and writes it only once it has concluded it cannot proceed alone — the escalation has already happened upstream, and making the operator wait a day to hear about it would be Lens re-deciding a question loom answered. `gate_failed` does wait, on the same knob rule 3 uses, and is dated from `reconciliation_since` (when the state last changed), not from the gate's `created_at`: a long-lived PR gate that failed an hour ago is an hour-old failure. The supporting fact is loom's `reconciliation_detail` verbatim — it names the check, the conflict or the review, which Lens cannot derive. A state whose `reconciliation_pr_url` names a different PR never promotes (§5.2.3). The promoted row carries its **state badge** with it, so single placement costs the operator no information.

- Rule 6 is also **dispatch-aware** (2026-09). It fires only for a ready task carrying a tag with one of the `dispatch_trigger_tag_prefixes` — the tags a fleet dispatches on (loom picks up `trigger:story-develop`). Untagged ready work waits for a human to schedule it, so its age says nothing about a stalled fleet: on the live corpus every ready task tripped the rule, single-placement emptied Ready, and Needs attention became the de-facto Ready list. Rule 5 (stale open) still covers "open too long" for that work. Setting the knob to `[]` restores the every-ready-task behaviour for deployments that want it. Rule 6's supporting fact names the trigger tag: `On the ready frontier with "trigger:story-develop", unclaimed for 3h.`

Chrome requirements (carried over):
- Each row carries one or more **reason chips** naming the rule(s) fired (e.g. `unsatisfiable`, `cycle`, `gate-waiting`, `claim-expiring`, `stale-open`, `ready-unclaimed`). Chips use semantic colour plus text, never colour alone. The rule slug is the stable markup token (class + `data-attention-rule`); the chip's **text** is the rule's wording, which for rule 3b is **`PR needs a decision`**.
- Rows triggering any rule appear **only** here (single-placement rule).
- When the section is empty, render a thin `All systems healthy — 0 issues` stripe (kept visible for reassurance; do not hide entirely by default).
- A header toggle lets the operator hide the section for routine review; persisted via cookie + URL param.
- The task detail surface for a flagged row includes a **"Why this task is here"** block: reason chips with one-line supporting facts (e.g. `Unsatisfiable — blocker "Design schema" was cancelled`, `Claim expiring — agent-zero · ble-recover · 6m remaining`).

#### 5.2.3 Gates

All open `task_type="gate"` tasks, grouped by gate type with **human gates first**, oldest first within each group. Within the `pr` group, rows order by **reconciliation state severity** first (see below) and then by age — the PR that wants a person leads whatever its age.

**Scope (2026-10-09).** Under a filter that narrows the open rows (project / tag / agent / epic scope), an open gate is in scope when it passes the filters itself **or an in-scope task waits on it** — gates do not carry their stories' tags, so the per-row rule alone hid the gates a scoped board's work is waiting on. The same rule decides the Gates section, the Needs-attention gate promotion (rules 3 and 3b), the gates count and the project strip; the waiter count is never narrowed. It costs no extra Lithos call on a healthy render (the blocked frontier names each task's gate blockers); when that read is truncated or failed, Lens falls back to the gates' outgoing `waits_on_gate` edges under the bounded per-render fan-out, and states on the board that the Gates list may be incomplete where that cannot cover every gate. Terminal sections keep the per-row rule.

| Element | Requirement |
|---------|-------------|
| Gate type badge | `human` / `timer` / `ci` / `pr` / `external_task` |
| PR reconciliation badge *(`pr` gates)* | loom's current state for the PR, as a first-class badge with a colour per state and the age of the state beside it (`needs human · 2h`); `reconciliation_detail` is its tooltip **and** text in the gate context (§5.5.4). See the vocabulary below. |
| Waiter count | "blocks N tasks" — from outgoing `waits_on_gate` edges (or the blocked-set blocker entries); clicking expands the waiter list |
| Timer countdown | For `timer` gates, a live countdown to `ready_at` |
| Advisory metadata | Type-specific keys (`approval_required_from`, `provider`, `repo`, `pr_number`, `external_id`, `required_state`, …) summarised on the row, full table on the detail page. These are advisory — Lithos does not read them, and Lens renders them verbatim. |
| Complete action | Human and external-task gates carry **Complete**; timer, CI and PR gates carry **Proceed anyway…** (§5C.2) |

**PR reconciliation state (T2b).** lithos-loom writes four flat scalar metadata keys on every still-open `pr` gate, on every sweep: `reconciliation_state`, `reconciliation_detail` (one line, ≤200 chars — why), `reconciliation_since` (ISO time the state last *changed*) and `reconciliation_pr_url` (the PR the state describes). The state is *derived*, not tracked: it answers "what is this PR doing right now?", so findings remain the history. Contract source: lithos-loom `docs/SPECIFICATION.md` §2.2 "Reconciliation state (PRD S7)" — no new Lithos API, it is task metadata Lens already reads.

The vocabulary is **loom's closed set** and Lens treats it as opaque strings with a known list, rendered through **one mapping in Python** (`pr_reconciliation.py`); the templates read that mapping and never string-match a state. Most severe first — which is also the ordering key for `pr` gates in this section:

| State | Badge | Colour |
|-------|-------|--------|
| `needs_human` | `needs human` | red — and promotes into Needs attention (rule 3b) |
| `gate_failed` | `gate failed` | amber — promotes after `gate_waiting_attention_hours` |
| `behind` | `behind` | amber |
| `reconciling` | `reconciling` | blue — one tier with the next row |
| `resolving_conflict` | `resolving conflict` | blue — same rank as `reconciling`; age alone orders the two |
| `awaiting_review` | `awaiting review` | neutral |
| `ready_to_merge` | `ready to merge` | green |

Four rules keep the badge honest:
- **It must be current.** loom rewrites the four keys on every sweep of every still-**open** `pr` gate and stops as soon as the gate is completed or cancelled, so on a resolved gate they are the last snapshot before it closed. The badge states the present, so it is not rendered there at all — on the panel or the detail page, which (unlike the board) can address a resolved gate by id. The keys stay in the detail page's metadata table, where history belongs.
- **It must be about this PR.** The badge renders only when `reconciliation_pr_url` and the gate's own `pr_url` are **both present and exactly equal** — positive evidence, not the absence of a contradiction, and compared as written (no trimming or other normalisation: deciding that two different strings name the same PR is the judgement this check exists to refuse). A replacement PR on the same gate starts fresh and the gate carries the previous PR's state until loom's next sweep; with either URL missing there is nothing to check the state against, so Lens cannot say which PR it describes and does not badge or promote it. A withheld state is not hidden: its raw keys stay among the advisory chips and in the detail page's metadata table.
- **An unknown state is not an error.** loom owns the vocabulary and may extend it; a value Lens does not recognise renders as its own text — **verbatim: never shortened, never trimmed, never otherwise normalised**, since an edited badge would show a different value than the one upstream holds — in a grey `unknown` tone, and every markup hook built from it collapses to `unknown` whatever its length. The vocabulary is matched **exactly**, so a value that merely resembles a known state (`"needs_human "`) is unknown: it takes the grey badge, sorts with the unknown states, and never escalates. A non-string value renders no badge and stays visible as advisory metadata.
- **Colour is never the only signal** — the badge always carries the state's text, and the age comes from `reconciliation_since` alone (an unreadable stamp yields no age rather than a guessed one).

A gate whose badge renders stops repeating those four keys as advisory chips; the other metadata chips are unchanged. The same badge, with the detail as text beside it, appears in the side panel's gate context and on the detail page (§5.5.4), and travels with a gate promoted into Needs attention.

**Timer self-refresh requirement.** Timer-gate resolution is evaluated at query time and emits **no event**. The dashboard MUST embed `min(ready_at)` over visible open timer gates and self-schedule a one-shot refresh at that instant, so timer expiry moves waiters from Blocked to Ready without manual reload.

A **cancelled** gate is unsatisfiable — its waiters surface under Needs-attention rule 1. "Proceed anyway" is expressed by *completing* the gate (§5C), never by cancelling it.

#### 5.2.4 In progress / Ready / Blocked

- **In progress** — open workable tasks with ≥1 active claim (claims come inline from `with_claims=true`; there is no per-row fan-out). A claimed task that is *also* blocked renders here with a `blocked` decoration — an agent holding a claim on infeasible work is an anomaly that should be legible.
- **Ready** — the frontier: open workable tasks returned by `lithos_task_ready` with zero claims. This is the "next up" queue.
- **Blocked** — open workable tasks returned by `lithos_task_blocked` (excluding rows promoted to Needs attention). Each row carries **blocker chips**: the blocking task's title (with live status) or the gate's name and type, one chip per immediate blocker, sourced from the structured `blockers` array.

#### 5.2.5 Not-classified tail

Open workable tasks present in the master list but absent from both frontier responses. This is only possible when `frontier_limit` truncates `task_ready`/`task_blocked` results. The tail renders with an accuracy banner naming the frontier read that truncated and the limit it hit; Lens MUST NOT silently classify these rows.

The banner is **per side**. `task_ready` and `task_blocked` are capped independently, so one can truncate while the other answers in full — and when the blocked read is complete, a workable open row missing from it is not blocked, so the tail is the ready read's overflow alone. Only the header counters fed by a truncated read are marked approximate (Ready or Blocked, plus Needs attention, which is promoted out of both); a counter Lithos answered completely renders as the exact number it is. A frontier read that ERRORED marks nothing: an outage is reported as the failed read it is (§14), never as "we have too many tasks". With the default `frontier_limit=500` against the current production frontier (~310 workable open tasks) truncation should be rare.

#### 5.2.6 Completed / Cancelled (collapsed by default)

Both groups render as collapsible section headers with counts. Rows are windowed by **`resolved_since`** (`resolved_at >= now − tasks.default_time_range_days`) — *not* by `created_at` — so a task created months ago and finished yesterday shows up as recent work. Click expands; expansion state persists via cookie + URL param. SSE `task.completed` / `task.cancelled` events animate visible rows into these sections and update header counts even while collapsed. Reopened tasks carry a `reopened` marker (§5.5) and move back out live on `task.reopened`.

### 5.3 Data Contract

On `GET /tasks`, Lens issues **five parallel fetch groups** (gathered concurrently on the shared MCP session):

| # | Data | Call |
|---|------|------|
| 1 | Master open set — every open task incl. epics/gates, claims inline | `lithos_task_list(status="open", with_claims=true)` |
| 2 | Ready partition | `lithos_task_ready(limit=frontier_limit, with_claims=true)` |
| 3 | Blocked partition + structured blockers | `lithos_task_blocked(limit=frontier_limit)` |
| 4 | Recently resolved | `lithos_task_list(status="completed", resolved_since=window)` + `lithos_task_list(status="cancelled", resolved_since=window)` |
| 5 | Agent filter dropdown | `lithos_agent_list()` |

Plus one `lithos_task_children(epic_id, recursive=true, include_closed=true)` per open epic for the strip.

**Partition rules** (the join is pure and testable):
- `lithos_task_ready` and `lithos_task_blocked` return only **workable** (`task_type="task"`) rows and evaluate gate/timer state at query time — so the master open set partitions cleanly: epics → strip; gates → Gates section; workable tasks → exactly one of In progress (≥1 claim), Ready (in ready set), Blocked (in blocked set), or Not classified (in neither — truncation only).
- `task_blocked` does not return claims; the master list supplies them (that is what makes the claimed-but-blocked decoration possible).
- **Lens MUST NEVER re-implement the readiness predicate.** Timer-gate evaluation and the NULL-safe gate handling live inside Lithos; readiness re-derived from edges in Lens will be wrong at the worst moments.

Filtering (project / tag / agent / epic scope) applies **client-side in Lens over the joined snapshot** rather than being pushed upstream: one fetch serves all projections, and no single upstream call can express the metadata-OR-tag project match (§5B.1). This is cheap at hundreds of open tasks; beyond low thousands the remedy is the upstream bulk-fetch ask (ROADMAP ledger), not Lens-side caching heroics.

### 5.4 Row Anatomy and Filters

#### 5.4.1 Row anatomy

Every list row renders a compact, scannable line (specific layout left to the implementer; the data-shape contract is fixed):

| Element | Notes |
|---------|-------|
| **Project chip** | The task's project per §5B.1, rendered as a dedicated leftmost chip. Background colour = stable hash of slug. Rows without a project render `(no project)`. Conflicting conventions emit a telemetry warning (§5B.1). |
| **Type badge** | `epic` / `gate:<gate_type>` badges where applicable (workable tasks carry no badge) |
| **Title** | Truncated to one line; full title in tooltip |
| **Status / section decorations** | `blocked` decoration on claimed-but-blocked rows; `reopened` marker; blocker chips on Blocked rows (a chip naming a gate or predecessor task links to that task's detail page); reason chips in Needs attention |
| **Latest finding line** *(open rows)* | One line: `<agent> — <summary>` plus relative timestamp, from the server-side rolling buffer (§5.8.4). Updates on `finding.posted`. |
| **Agent chips (collapsed by role)** | Single chip per agent on the row, with role markers `created` / `claimed` / `latest`. Human agents (registry `type="human"` ∪ `[tasks].human_agents`, §5A.3) render with a person-icon prefix and distinct background; the registry `type` string renders as a role marker, and an unregistered id gets a plain chip, never a guessed role. Clicking an agent chip filters across all roles. |
| **Active claims** | Compact `aspect → agent` list with time-to-expiry, from inline claims |
| **Tags** | Chips for tags other than the reserved project/human keys |
| **Created at** | Relative time; absolute on hover |

> [!note] Ergonomics slotting
> The latest-finding line, recent-findings drawer, agent role chips, title badge and (server-side) debounced metric recompute are requirements of this document; their delivery is sequenced by ROADMAP — the side panel in **T2**, the findings line/drawer, role chips and title badge in **T2b**, server-side recompute in **X1**. Requirements here do not imply a delivery order.

#### 5.4.2 Filters

Filters appear in a sticky filter bar. All filters compose and reflect in the URL for shareability.

| Filter | Behaviour |
|--------|-----------|
| **Project** | Multi-select dropdown. A row matches when its project under **either** §5B.1 convention (`metadata.project` or the `project:<slug>` tag) matches — the same union the dropdown is built from, so every offered value leads to its own rows. URL: `?project=lithos-loom&project=ganglion`. |
| **Tag** | Free-text with `key:value` parsing; excludes the reserved project and human-actionable keys. URL: `?tag=cli`. |
| **Agent** | Dropdown sourced from `lithos_agent_list`; matches **creator OR claimer** by default (role-narrow toggle: `creator` / `claimer` / `poster` / `any`). URL: `?agent=agent-zero&agent_role=any`. |
| **Since** | Created-at lower bound (`lithos_task_list(since=…)` semantics); open sections ignore it by default. |
| **Epic scope** | `?epic=<id>` — set by clicking an epic chip; scopes all sections to the epic's descendants. |
| **Hide Needs attention** | Toggle; cookie + URL param. |

Removed: the **status filter** (sections express status structurally; `?status=` is accepted only as a section-collapse hint) and the legacy **`claimed_state`** parameter (parsed and ignored — see §4.4). Filters preserve section structure even when scoped — an empty section renders a `no rows match current filters` placeholder rather than disappearing, so filtering never hides a warning silently.

### 5.5 Task Detail: Side Panel + Full-Page Route

Clicking a row — or a node on the graph page (§5.7) — opens a **right-side panel**; an **Expand** button navigates to the full-page route (`/tasks/{task_id}`). Both render the same content fragments — single template path, two host pages, **one implementation for rows and nodes** — and **each host has exactly one selection parameter**: the dashboard uses `selected` (`/tasks?selected=<task_id>`; a row click pushes it, closing clears it and preserves list state), the graph page uses `focus` (`/tasks/graph?…&focus=<task_id>`; a node click pushes it, closing clears it and preserves graph state; the panel sits beside the canvas; §5.7's exploration mode). The graph route accepts `selected=` only as a compatibility alias it canonicalises to `focus=`. Both `GET /tasks?selected=<id>` and `GET /tasks/graph?…&focus=<id>` render the panel open server-side (the no-JS baseline); a click fetches the panel fragment and pushes the host's parameter onto the URL.

Data contract: `lithos_task_get(task_id)` + `lithos_task_status(task_id)` (claims) + `lithos_task_edge_list(task_id, direction="both")` + `lithos_finding_list(task_id)`, gathered concurrently. An unknown ID returns the `task_not_found` envelope and MUST render a not-found panel, not HTTP 500.

#### 5.5.1 Panel content

| Section | Content |
|---------|---------|
| Header | Title, status, **type badge** (task / epic / gate + `gate_type`), creating agent, `created_at`, project chip, `reopened` marker when applicable, **Expand** button |
| **Why this task is here** *(Needs attention only)* | Reason chips with one-line supporting facts (§5.2.2) |
| **Why can't this run** *(blocked tasks)* | The blocker chain (§5.5.2) |
| **Blocks** | Level-1 dependents (outgoing `blocks` / `waits_on_gate`) with live status — the downstream half of the relationship the chain shows upstream |
| **Downstream impact** *(open tasks and gates only; when opened from a graph, or with a `scope=` in the URL)* | `frees N in this graph, M immediately` — N = open transitive dependents over the **active** dependency projection (§5.7) within the fetched graph, downstream ghosts included; M = those whose scoped `task_blocked` entry (§5.7 coverage set) names this task as sole unsatisfied blocker. Labelled *within this graph*; N becomes `≥ N` when any contributing edge read failed; M is withheld or stated as "of the K covered" when a dependent's project read truncated, failed, or could not be made. A completed or cancelled task shows no future-tense line ("completed; no pending impact"). Not a corpus-wide keystone — that is §5A.4 (ROADMAP T2b). |
| Hierarchy | Parent breadcrumb + children table (§5.5.3) |
| Gate context *(gates)* | §5.5.4 |
| Provenance | `discovered_from` both directions: "Discovered while working on: X" (incoming) and "Spawned follow-ons: …" (outgoing) |
| Tags / Description / Metadata | Full tag list; markdown-rendered description; `metadata` key-value table |
| Active claims | `aspect / agent / expires_at / time remaining`; refreshed on SSE claim events. The list shows **active claims only** — expired claims are unobservable and Lens must not imply otherwise. |
| Resolution | `resolved_at`, `outcome` (completed), cancellation timestamp. The cancel *reason* is event-only in Lithos — Lens MAY show it live from the event but MUST NOT promise it survives a reload. |
| Findings | Full timeline (§5.6) |
| Actions | The applicable §5C actions for the task's state |

#### 5.5.2 Blocker chain — text baseline + mini-graph

- **Text chain (no-JS baseline, required):** one line per immediate blocker with live status — e.g. `blocked by "Design schema" (open, claimed by agent-zero)`, `waiting on gate "Human review" (human, waiting 2d)`, `blocker "Old spike" was cancelled — unsatisfiable`, `cycle: A → B → A`. Sourced from the task's `task_blocked` entry when available, else from incoming `blocks`/`waits_on_gate` edges plus per-predecessor `lithos_task_get`.
- **Lazy per-level expansion:** each unfinished blocker line carries an expander that loads *its* blockers one level deeper (HTMX fragment), bounded at **depth ≤ 5**; cycles render an explicit callout instead of recursing.
- **Blocks line (no-JS baseline):** one line listing level-1 dependents with status, beneath the blocker chain, so the text baseline covers both directions.
- **Mini-graph (progressive enhancement):** a Cytoscape neighbourhood rendered above the text chain — incoming `blocks`/`waits_on_gate` to depth **2**, outgoing to depth **1**, the parent epic as one labelled node, no `discovered_from` — capped at `[graph].mini_graph_max_nodes` (40) **total, focal task included**, filled in deterministic priority (focal, parent, depth-1 blockers, depth-1 dependents, depth-2 blockers; (`created_at`, `id`) within a tier) with the remainder through the shared tail, with a link to `/tasks/graph?project=<slug>&focus=<id>`. Same cache, payload shape, and client module as §5.7 (arrowheads, legend, colour/shape vocabulary). The text chain plus the Blocks line remain the accessible baseline. Sequencing: ROADMAP T2.

#### 5.5.3 Hierarchy

- **Parent breadcrumb:** the incoming `parent_child` chain recursed to the root epic. Hierarchy is a single-parent forest (enforced upstream via `parent_exists`), so this is a simple chain, not a DAG walk.
- **Children table:** `lithos_task_children(task_id, recursive=false)` with per-child status and type; a "show full subtree" toggle switches to `recursive=true`.

#### 5.5.4 Gate context

For `task_type="gate"` tasks: the `gate_type` badge; for `pr` gates the **PR reconciliation badge** and its detail line (§5.2.3 — the same badge template the board renders, under the same "is this state about this PR?" rule); a live countdown to `ready_at` for timer gates; the advisory metadata rendered as a key-value table (verbatim — Lithos does not interpret these keys and neither does Lens); and the **waiter list** — tasks blocked by this gate, via `lithos_task_edge_list(task_id, direction="outgoing", types=["waits_on_gate"])`, each with live status. The detail page should make it easy to judge what resolving the gate would unblock.

### 5.6 Findings Timeline

`lithos_finding_list(task_id)` is called when the detail surface opens and refreshed on relevant SSE events for the open task.

- Findings render chronologically. Each entry shows posting agent, timestamp (relative + absolute on hover), and summary text.
- **Knowledge link** *(only when `finding.knowledge_id` is non-null)*: a clickable label opening `/note/{knowledge_id}`. The label is the note title, resolved via `lithos_read(id=knowledge_id, max_length=1)` (truncated reads return complete frontmatter metadata — this is the cheap title fetch), cached per panel. On read failure the label falls back to "View document" with a non-blocking warning.
- Reopen history: the durable `[Reopened]` findings posted by `lithos_task_reopen` render with a distinct marker and drive the row's `reopened` marker.
- No paging controls; very long timelines MAY collapse older findings behind a "Show older findings" disclosure.
- **Most-significant findings** *(LLM, optional; ROADMAP X1)*: when `llm.enabled && llm.findings_curation_enabled`, the timeline header shows an **All findings / Most significant** toggle. "Most significant" passes the findings list to the configured LiteLLM provider and returns the K highest-signal findings (completions, decisions, surprises, contradictions) each with a one-line rationale. Hidden when LLM is disabled.

### 5.7 Task Graph Page

`GET /tasks/graph?project=<slug>` or `GET /tasks/graph?epic=<id>` renders the dependency DAG for exactly one scope (a scope is required; the unscoped route renders a scope picker).

**Data assembly**
- **Node set:** for project scope, the project's tasks per §5B.1 (open tasks always; recently-resolved per the `resolved_since` window, toggleable); for epic scope, `lithos_task_children(epic_id, recursive=true, include_closed=true)` plus the epic itself.
- **Edge set:** there is **no bulk graph fetch upstream** (ROADMAP ledger ask) — Lens fans out `lithos_task_edge_list(task_id, direction="both")` per node, bounded by a semaphore of `[graph].fetch_concurrency` (16), and **dedupes** edges (each edge is returned from both of its endpoints). Edge records are `{from_task_id, to_task_id, type, direction, metadata, created_by, created_at}`.
- **Scope membership:** project scope is **open only by default** (epics and gates included); `include_resolved=1` adds tasks resolved within the dashboard's `resolved_since` window. Epic scope includes closed children by default; `include_resolved=0` hides them (same toggle, opposite default).
- **Active dependency projection:** every claim about *blocking* — the longest blocking chain, focus lighting, downstream impact — is computed over **`active`** dependency edges only (dependent `open`, predecessor `open` or `cancelled`; see the edge-state rule below). `inactive` edges — predecessor completed, or dependent resolved — are drawn faded as history when their endpoints are in scope, labelled with their reason in text. Layers and isolation use all fetched dependency edges, because they describe planned sequence and structure, not what blocks now.
- **Completeness is part of the result:** the scope carries `incomplete` (every node whose `edge_list` read failed — §14 requires the banner; this makes the state flow into every derived claim) and `as_of` = the **oldest** `fetched_at` among contributing cache entries. An incomplete node is never classified isolated (it renders in the layering with `edges unknown`); the longest chain, the focus lit-set and the impact count become labelled lower bounds ("≥"). A ghost whose `task_get` failed — Lens cannot tell a completed (drop) from a cancelled (show) endpoint — is shown with `status unknown` and its dependency edges are the `unknown` class above; hiding a possibly-live blocker is the wrong way to err. The embedded payload carries per-node completeness and per-edge state so the client renders exactly what the server computed.
- **Dependency edges have three states, classified from both endpoints — and only dependency edges carry readiness meaning:** a `blocks` / `waits_on_gate` edge is `active` (dependent `open` **and** predecessor `open` or `cancelled`), `inactive` (predecessor `completed` — reason `satisfied`; or dependent `completed`/`cancelled` — reason `dependent_resolved`; rendered faded and labelled with its reason), or `unknown` (either endpoint is a ghost whose `task_get` failed). Completion resolves a dependency; it does not erase hierarchy or provenance. **An inactive edge to an out-of-scope endpoint is dropped, not ghosted** (a completed predecessor's edge returns, faded, under `include_resolved`). **Unknown edges are visible, excluded from the active computation, and degrade every claim they could affect** — the global longest chain whenever *any* unknown edge exists in the fetched graph (a disconnected one may itself be the longest active component), the focus lit-set when one is reachable from the focused node, impact when one is reachable downstream — to a lower bound; treating them as active would make the result no bound at all, omitting them would hide a possibly-live relationship. **`parent_child` and `discovered_from` are never dropped, and context is added upstream only:** the *immediate* out-of-set *parent* of an included node and the out-of-set *`discovered_from` source* of an included node are resolved as faded, leaf-only *context ghosts* (one hop — `task_get` carries no parent id or edges, and a ghost's edges are never read, so no ancestor walk; the root breadcrumb stays on the detail page, §5.5.3) (one `task_get` each, counted toward `max_tasks`) **on every request and always present in the payload**, hidden on the canvas until their overlay is toggled — overlays are client-only state applied from the static payload, so the data must be there before the toggle. An out-of-set *child* or *follow-on* is never ghosted: what the scope's resolved filter excluded stays excluded, so `include_resolved=0` on an epic really hides its completed children. Result: an open child keeps its completed parent and an open follow-on keeps its provenance. The payload's per-edge `state` is `active | inactive | unknown` with `reason: satisfied | dependent_resolved` required on inactive edges (`satisfied` takes precedence when both apply).
- **Ghost nodes — one hop, leaf-only:** dependency edges whose far endpoint is `open`, `cancelled`, or of unknown status (failed `task_get`) and outside the scope render that endpoint as a dimmed ghost node carrying its project chip, with links to its detail page and to *its* project's graph. Lens **never fetches a ghost's own edges**, so fan-out is bounded by the scope, not the corpus. Ghosts participate in layering and count toward the size guard. Open ghosts take title/status from the master open list; only resolved far endpoints need a `lithos_task_get`.
- **Per-task edge cache (not a per-scope snapshot):** one in-process entry per `task_id` holding its deduped `edge_list` result, TTL `[graph].cache_ttl_s` (30s), single-flight. Every scope — project, epic, the detail mini-graph, and the Planning View's corpus-wide dependency snapshot — is a pure function over the master task list plus this cache, fanning out only for misses. Any consumed task event evicts that task's entry; `lens.refresh` flushes all. **Edge upserts emit no event** (ROADMAP ledger #1), so an edge added by another agent is invisible until the TTL expires or a task event lands on either endpoint; the page states its `as_of` time rather than implying freshness.
- **Size guards:** a *page* scope larger than `[graph].max_tasks` (300, ghosts counted) is refused with a "narrow your scope" panel instead of a degraded render. A page is **also** refused when classifying it would exceed the internal ghost-read budget or its phase deadline — `task_edge_list` caps no edge count, so a scope inside the node guard can still name unboundedly many out-of-set endpoints, and a guard that protects availability must not itself require unbounded work to evaluate. Lens refuses rather than leaving candidates unread, because an unread candidate renders as an `unknown` ghost where D6 requires the edge to be absent. The internal *corpus* scope (never rendered; feeds §5A metrics) is exempt from that guard and bounded by `[graph].corpus_max_tasks` (1000); above it the fan-out is skipped and the dependent metrics render as *not computed* with a banner.

**No-JS baseline (required)**
- **Topological text layers:** Kahn's algorithm over `blocks` + `waits_on_gate` edges of the fetched topology, with every strongly-connected component (Tarjan; size > 1 or a self-loop) **condensed to one node** so cycle members still receive a layer and their dependents are layered below them, marked "blocked via cycle". A cycle renders as a bracketed group inside its layer — members sorted by (`created_at`, `id`) plus one deterministic representative path — and in a "dependency cycle" callout at the top of the page.
- **Cycle authority is Lithos, cycle shape is Lens:** the page also reads `lithos_task_blocked` **scoped**, one read pair per project in the **coverage set** — every distinct §5B.1 project among the in-scope tasks *and the downstream ghosts* (they appear in impact counts, so their sole-blocker fact must be readable; multi-project tasks are supported, §5B.8) — where a read pair is `project=<slug>` plus `tags=["<project_tag_key>:<slug>"]` with the configured `[tasks].project_tag_key`, unioned — **both halves, always**, because membership honours both conventions (§5B.1) and the retired `project_convention` posture selects nothing (§4.4); scoping by one half alone would leave the tasks carrying the other reachable by no read at all; each at `frontier_limit`, with `len == limit` treated as truncation. A task with no project under either convention is reachable by no scoped read: it is marked `cycle status unknown` and excluded from impact's M with the count stated (Lens issues no unscoped read to cover it — that read is global, capped and corpus-size-dependent). Every in-scope task carrying a `kind="cycle"` blocker is marked *in a cycle* with Lithos's message regardless of what SCC finds. A truncated or failed read renders a banner and marks every in-scope task absent from the response (or belonging to a project whose read failed) `cycle status unknown` — never an implied "no cycle". Because ghost edges are never fetched, a cycle passing through two or more out-of-scope tasks is invisible to SCC; such tasks are still marked, listed in the callout under "through tasks outside this scope", condensed alone for layering, and never dropped. The text layers carry the acceptance criteria; Cytoscape below is enhancement over the same embedded JSON payload.
- **Longest blocking chain:** longest path by node count through the **active** `blocks` + `waits_on_gate` projection over the condensed DAG (a cyclic condensation counts once; ghosts count), ties broken by smallest (`created_at`, `id`) at each step so it is deterministic; rendered as one line ("Longest blocking chain (n): A → B → …"), "≥ n, incomplete" when any edge read failed, and labelled *within this graph* — it is not a corpus-wide critical path and Lens does not claim one.
- **Isolated tasks:** a task with no fetched `blocks`/`waits_on_gate` edge in the scope (active, inactive or unknown) is *isolated* — never a task whose edge read failed; rendered in an "N isolated tasks" disclosure — collapsed by default on a project scope, open by default on an epic scope (hiding an epic's edge-less children would misrepresent its progress) — with a toggle (`isolated=1|0`). Isolated tasks still count toward `max_tasks`.
- **Legend:** a persistent plain-language legend, one line per visible edge type ("A ──▶ B means *A blocks B*") plus the ghost and cycle conventions — edge direction is easy to misread without it.
- **Hierarchy tree:** an indented `parent_child` tree for the scope, always rendered regardless of the overlay toggles below.

**Cytoscape rendering (progressive enhancement)**
- Layout: `breadthfirst` from the server-computed layers and explicit `roots` (every in-degree-zero node of the condensed graph plus one representative per cyclic condensation); no physics simulation. The picture and the text cannot disagree because both come from the same embedded payload.
- Node **colour = status** (open, completed, cancelled; blocked tasks tinted; in-progress tasks with a subtle pulse), node **shape = type** (ellipse `task`, round-rect `epic`, diamond `gate`); cycle members inside a compound parent with the §5.2.2 `cycle` styling; ghosts dimmed with a project chip.
- **Arrowheads on every edge.** Edge style per type: **solid** `blocks`, **dashed** `waits_on_gate`. `discovered_from` (dotted) and `parent_child` (thin, light) are **overlays, off by default** — the default view is dependency flow, not hierarchy — toggled in the toolbar and remembered in the URL (`overlays=hierarchy,provenance`).
- The longest blocking chain is traced on the canvas.
- **Exploration mode (`?focus=<id>`):** the node centred, its ancestors and descendants over the active projection (transitive, within the fetched topology) lit, every other node dimmed, nodes with unreadable edges classed `unknown`, the longest chain *through the focused node* traced in place of the scope's, and the side panel opened. `focus` is the graph page's **only** selection parameter (`selected=` on the graph route is treated as `focus=`): load with `focus=A` → A lit + A's panel; node click or search hit on B → `focus=B` via `pushState`; panel close or Escape → `focus` removed, unfocused view; back/forward → `popstate` re-applies `focus` / `overlays` / `isolated` from the static payload without a reload. Focusing a hidden isolate sets `isolated=1` in the same transition, so a deep link never points at an invisible node. A toolbar **search** (title substring or id prefix over the scope) is one way to set `focus=`. A focused URL is shareable.
- Click = side panel (§5.5 — the same implementation as dashboard rows, with the downstream-impact line); double-click = navigate to `/tasks/{task_id}`.
- On task events touching a node on the page, show a **"graph changed — refresh"** pill rather than auto-re-layouting under the operator's cursor.

### 5.8 Live Updates & Event Pipeline

#### 5.8.1 Connection model

Lens holds one server-side subscription to Lithos `GET /events`, passing a server-side `types=` filter for the consumed set. Browser tabs connect to Lens's own `GET /tasks/events` re-broadcast endpoint, which emits normalized events; tabs refetch fragments through the debounced reconcile (§5.8.4).

Consumed upstream event types (tasks surface): `task.created`, `task.claimed`, `task.released`, `task.completed`, `task.cancelled`, `task.updated`, `task.reopened`, `finding.posted`, `agent.registered`. (Knowledge surfaces add `note.*` and `edge.upserted` — §8.5.) Payload gotchas are catalogued in §16.1.1.

#### 5.8.2 Scope-aware normalization

The legacy drop-if-no-`task_id` rule is replaced by a **scope-aware** rule:
- **Task-scoped** types (all `task.*`, `finding.posted`) require `task_id`; events without it are dropped with a warning.
- **System-scoped** types (`agent.registered`) pass through with `task_id=""` and `requires_refresh=false` — they invalidate the agent-dropdown data only and MUST NOT trigger a dashboard refresh.
- The **`lens.*` namespace is reserved for Lens-internal synthetic events** and MUST never collide with upstream types. Current members: `lens.refresh` (reconnect backstop, §5.8.3). Lens's own edge writes publish no synthetic event (§5C.3).

Normalized browser events preserve the Lithos event `id` for dedupe and carry `requires_refresh=true` when the upstream payload is too sparse for a complete UI update (`task.updated` carries only `task_id`, so it always forces a refetch). Browser handlers MUST tolerate duplicates and out-of-order reconciliation.

#### 5.8.3 Reconnection

- On disconnect: exponential backoff per `events.reconnect_backoff_ms`; a `Live updates paused — reconnecting` badge; polling fallback every `tasks.auto_refresh_interval_s` with a transient `Refreshed via fallback` toast per successful poll.
- A browser stream that is closed for good (any non-200: the subscriber-ceiling 503, a proxy error) is dialled again on every poll tick and whenever the tab is shown, so the polling fallback is never permanent.
- A hidden tab renders nothing: the poll, an event's reconcile and the gate timer leave the refresh owed, and showing the tab pays it once.
- On reconnect: Lens sends **`Last-Event-ID`** so Lithos replays its ring buffer from the last received event, **and** broadcasts one synthetic `lens.refresh` to browser subscribers as a correctness backstop (replay beyond the buffer is impossible, so a full refresh is the only guarantee).

#### 5.8.4 Server-side recompute and rolling buffers

- **Recompute is client-driven through T2.** Every task surface (dashboard sections, Planning View fragments, the graph page's "graph changed" pill) refreshes through the browser's debounced reconcile (`tasks.metrics_debounce_ms`, 2000ms). Server-side dirty-marking with one recompute per window pushing OOB fragments to all tabs is sequenced at **ROADMAP X1**, where the server-held *transition* detector desktop notifications need is built (a single-operator deployment with one or two tabs gains nothing from it sooner). Manual refresh, page load, and reconnect bypass the debounce.
- A **recent-findings buffer** (server-side: a latest-finding-per-task map plus a ring buffer of size `tasks.recent_findings_drawer_size`) powers the collapsible **Recent findings drawer**, the per-row latest-finding line, and the Planning View's stalled detection. `finding.posted` carries no summary, so each event triggers a `lithos_finding_list(task_id)` refetch; the newest entry is `max(created_at)` (tie-break `finding_id`) and the ring deduplicates by `finding_id`. **Warmup covers in-progress tasks only** (one `finding_list` per claimed workable task at boot and on `task.claimed`) — there is no corpus-wide findings tool, and in-progress tasks are the only ones the stalled flag needs. The drawer header states "findings since HH:MM" (Lens start) rather than claiming a window. It survives tab refresh and stays consistent across tabs.
- Timer-gate self-refresh (§5.2.3) is scheduled client-side from a server-rendered `min(ready_at)` attribute.

### 5.9 Notifications

- **Title-badge** (always on; no knob): the page `<title>` becomes `(N) Lithos Lens` while there are unseen Needs-attention items; tab focus clears it. Client-side state only.
- **Desktop notifications** (opt-in; wiring sequenced at ROADMAP X1): an "Enable notifications" affordance in the header. Once granted, Lens fires notifications on **transition events only** (never steady-state), retargeted at the graph-native triggers:
  - a row **enters Needs attention** (any rule),
  - a **human gate** enters the waiting state,
  - a task becomes **unblocked** (moves Blocked → Ready, including via a completion's `unblocked[]`).
  Body format: `<task title> — <reason>`; click opens `/tasks?selected=<task_id>`. Grant state lives in `localStorage`; all other preferences live in cookies + URL.

### 5.10 Cross-View Linking

- **Tasks → Knowledge:** findings with non-null `knowledge_id` link to `/note/{knowledge_id}` (§6). Straight UUID passthrough — no inference.
- **Knowledge → Tasks:** notes whose `metadata.source` records a producing task render a "Produced by task" chip linking to `/tasks/{task_id}` (§6.6).

### 5.11 API (reads)

| Endpoint | Purpose |
|----------|---------|
| `GET /tasks` | Operator View dashboard |
| `GET /tasks?selected=<task_id>` | Same page with the side panel pre-opened |
| `GET /tasks/{task_id}` | Full-page detail route (also serves the panel fragment) |
| `GET /tasks/{task_id}/findings` | Findings timeline fragment |
| `GET /tasks/{task_id}/blockers?depth=<n>` | Lazy blocker-chain expansion fragment (depth ≤ 5) |
| `GET /tasks/findings/recent` | Recent-findings drawer fragment (rolling buffer) |
| `GET /tasks/graph?project=<slug>\|epic=<id>` | Dependency graph page (§5.7) |
| `GET /tasks/plan` | Planning View (§5A) |
| `GET /tasks/events` | SSE re-broadcast endpoint for browser tabs |
| `POST /api/tasks/findings/curate` | LLM findings curation (only when `llm.enabled`; ROADMAP X1) |

Write endpoints are specified in §5C.7.

---

## 5A. Tasks View — Planning View

The Planning View answers **"what should happen next?"** across the agent fleet. It lives at `/tasks/plan` and consumes the same data contract and SSE pipeline as the Operator View — it is a different rendering of the same joined snapshot, extended with the dependency-graph machinery from §5.7.

### 5A.1 Purpose & Scope

Three stacked sections answer three sub-questions, top to bottom:

1. **What do I (a human) need to act on?** — Human-actionable section, now led by the human-gate queue.
2. **Where is throughput stuck?** — Project breakdown with starvation, bottleneck, and stalled signals.
3. **What's the overall shape of work?** — Throughput overview on `resolved_since` windows.

### 5A.2 Layout

```
┌─────────────────────────────────────────────────────────────┐
│  Top-nav: [Tasks] [Tasks · Plan] [Knowledge ▾]              │
│  Filter bar: project | window | hide dormant                │
├─────────────────────────────────────────────────────────────┤
│  👤 Human-actionable                                         │
│     1. Human gates awaiting approval (oldest first,          │
│        each with "N tasks wait on it")                       │
│     2. Open tasks tagged `[tasks].human_actionable_tag`      │
│     3. Tasks claimed by a human agent (resume your work)     │
├─────────────────────────────────────────────────────────────┤
│  📊 Project breakdown                                        │
│     per project: ready / in-flight / blocked depths,         │
│     starvation · agent-overload · keystone · stalled flags   │
├─────────────────────────────────────────────────────────────┤
│  📈 Throughput overview                                      │
│     per project over the resolved_since window:              │
│     completed, cancelled, completion ratio,                  │
│     median time-to-resolve, median open-age of ready work    │
└─────────────────────────────────────────────────────────────┘
```

### 5A.3 Human-actionable section

- **Human-gate queue (top):** every open `gate_type="human"` gate, oldest first, each showing its waiter count ("N tasks wait on it" — waiters may have other blockers, so it is not an unblock promise) and the Complete action (§5C.2). This queue is the single most operator-relevant list in the product; it MUST come first.
- **Tagged tasks:** open tasks carrying `[tasks].human_actionable_tag` (default `human`), grouped by project, oldest first.
- **Human-claimed tasks:** open tasks claimed by a **human agent** — one whose `lithos_agent_list` entry has `type="human"` (what T3 registers operators as) **or** whose id is in `[tasks].human_agents`; the union is the one definition of "human" across the Tasks views — so a human can resume their own work.
- Empty state: `Nothing for you to do right now ✓`.

### 5A.4 Project breakdown

For every known project (§5B.1 universe), one row showing ready / in-flight / blocked depths (from the shared frontier join) and flag chips:

| Flag | Rule |
|------|------|
| **Starvation (v2)** | Project has **> 0 open workable tasks but 0 ready-and-unclaimed tasks** — nothing can be picked up. Sub-classified on the chip: `fully-blocked` (nothing is ready) vs `fully-claimed` (ready work exists but every ready task is claimed). The old queue-depth rule is replaced: with a graph, "unclaimed" only matters on the frontier. |
| **Agent overload** | In-flight depth ≥ `bottleneck_min_inflight` (3) AND one **non-human** agent holds ≥ `bottleneck_concentration` (0.7) of those claims. Humans (registry `type="human"` ∪ `[tasks].human_agents`) are excluded — an operator holding five claims is not a fleet bottleneck. Tooltip names the dominant agent. |
| **Keystone task** | The open task **or open gate** in the project with the most open transitive dependents via `blocks`/`waits_on_gate`, counted **across the whole corpus** over the §5.7 per-task cache (epics are not candidates). Rendered as `keystone: "<title>" — N downstream`; the tooltip splits *M become ready immediately* (dependents whose `task_blocked` entry lists this task as their sole unsatisfied blocker) from the rest and names the dependents' projects. A single "unblocks N" is not shown — it would be wrong for most keystones. Ties oldest-first; no chip when no candidate has an open dependent; the chip links to the task detail. |
| **Stalled** | ≥ 1 in-progress task in the project whose latest finding (§5.8.4 map) is older than `stalled_no_findings_hours` (24). **Fires on evidence only.** Two distinct, labelled states are never folded into it: `no findings yet` (the history is known empty — claims expose `expires_at` but no `claimed_at`, so the silence has no observable duration; ROADMAP ledger #12) and `finding status unknown` (the read failed; retried on the next event or reconcile). A failed read is never recorded as an empty history. Stalled rows also get a row decoration on the Operator View but are never promoted into Needs attention. |

Hover on any flag → tooltip with the rule facts (which agent, which task, which chain).

**Degraded semantics.** The ready and blocked frontier reads truncate independently at `frontier_limit`, and the Planning View inherits the dashboard's per-side truncation flag. Per metric: depths render `≥ N` with the approximate marker for a truncated side; **starvation** depends on the ready side only and becomes *unknown* (no chip, tooltip says why) when it is truncated; keystone's `N downstream` comes from edges and is unaffected, while `M immediately` needs a complete blocked frontier and is withheld without one; overload, stalled and throughput read the master list, the findings map and the unlimited resolved lists and are unaffected. Above `[graph].corpus_max_tasks` the keystone renders *not computed* with a banner. Unknown is never rendered as not-fired.

### 5A.5 Throughput overview

For every project, over the last `tasks.throughput_window_days` (30) using **`resolved_since`** filtering (not `created_at` — resolution time is the honest window):

| Field | Value |
|-------|-------|
| Completed / Cancelled counts | Tasks with `resolved_at` in the window, by terminal status |
| Completion ratio | `completed / (completed + cancelled)` (or `—` when both zero) |
| Median time-to-resolve | Median `resolved_at − created_at` over tasks resolved in the window |
| Median open-age of ready work | Median `now − created_at` over the project's currently ready-and-unclaimed tasks, **labelled as open-age**. This is a proxy: `lithos_task_ready` returns `created_at` only, so how long a task has *been ready* is unobservable (an old task whose last blocker just completed reports its full open-age). A readiness timestamp is ROADMAP ledger ask #11; Lens does not fake one with a lifecycle tracker. Marked approximate when the ready read truncated. |

Ordering: completed desc, then ratio desc, then alphabetical. Dormant projects (zero resolved in window) are **hidden by default**; the `Hide dormant` toggle (cookie + URL) reveals them as `0 / 0`. Sparklines remain deferred.

### 5A.6 Project discovery and caching

The project universe is what the loaded snapshot observes under both §5B.1 conventions (open tasks plus the `resolved_since` window), shared with the Operator View. **No `lithos_tags` call**: a project with no open task and no resolution in the window is dormant by §5A.5's own definition and hidden by default, so listing it would cost a contract and a per-request call for a row with nothing to say. The Planning View reuses the Operator View's five-call snapshot plus one corpus-wide dependency scope from the §5.7 cache; it introduces no Lithos tools of its own.

### 5A.7 API

| Endpoint | Purpose |
|----------|---------|
| `GET /tasks/plan` | Server-rendered Planning View |
| `GET /tasks/plan/projects` | Project breakdown fragment (independently refreshable) |
| `GET /tasks/plan/throughput` | Throughput overview fragment |

### 5A.8 OTEL spans

`lens.tasks.plan`, `lens.tasks.plan.projects`, `lens.tasks.plan.throughput` (see §15).

---

## 5B. Project Tracking Conventions

These conventions are **normative for Lens** and assumed across the Tasks views and the Knowledge Browser. Except where Lens itself creates tasks (§5C), they are conventions agents must follow.

### 5B.1 Two live project conventions — reconciliation rules

Two project conventions are in active use in the production corpus, **and their counts disagree** (observed live: lithos-loom has 87 tasks via `metadata.project` and 68 via the `project:lithos-loom` tag):

1. **Metadata convention:** `metadata.project = "<slug>"` — what Lithos itself understands (`lithos_task_ready(project=…)` shorthand, `lithos_task_spawn` project inheritance).
2. **Tag convention:** a `project:<slug>` tag — the original Lens convention, still widespread.

Requirements:
- **Matching honours both.** A `?project=<slug>` value matches a task carrying that slug under EITHER convention, everywhere membership is decided: the Operator View filter, the graph page's project scope, and the graph's coverage reads (§5B.7, which issue both halves of every read pair). `[tasks].project_convention` used to select one convention here; because every control that OFFERS a project enumerates the union (the universe rule below), a single-convention posture made each of them a source of values the filter refused. The knob is deprecated — parsed and ignored (§4.4).
- A task's **project**, where one value is needed (the row chip), is `metadata.project` when present, else the `project:<slug>` tag value.
- When both are present **and disagree**, Lens uses the metadata value and emits a telemetry warning (`lens.tasks.project_convention_conflict`) — never silently drops either.
- The project **universe** (filter dropdowns, the quick-switch strip, the graph scope picker, Planning View rows) is the **union** of both conventions' slugs, so no project is invisible to its own view — and it is the same union matching reads, so no control can offer a slug the filter will not honour.
- Tasks created by Lens (§5C.2) MUST write **both** conventions until upstream unifies them (ROADMAP dependency ledger tracks the unification ask).

### 5B.2 Project documents

All project-related knowledge documents are stored under `projects/<project-slug>/` and tagged `project:<project-slug>` plus relevant category tags. Documents describing a project's overall context also receive the tag `project-context`.

### 5B.3 Project tasks

Tasks must carry their project at creation time — both the tag and the metadata key, since both are read (§5B.1):

```
lithos_task_create(
  title="Implement BLE reconnect logic",
  agent="agent-zero",
  tags=["project:ganglion", ...],
  metadata={"project": "ganglion"},
)
```

### 5B.4 Project slug naming

Slugs are derived from the project title: lowercase, spaces → hyphens, special characters removed or replaced.

| Title | Slug |
|-------|------|
| `Ralph++` | `ralph-plus-plus` |
| `Kindred Code` | `kindred-code` |
| `Restore SGI Indy` | `restore-sgi-indy` |

### 5B.5 Known active projects

Illustrative, not exhaustive — the live universe comes from §5B.1 discovery:

| Project | Slug |
|---------|------|
| Lithos Core | `lithos-core` |
| Lithos Ecosystem | `lithos-ecosystem` |
| Lithos Loom | `lithos-loom` |
| Lithos Lens | `lithos-lens` |
| Ganglion | `ganglion` |
| Influx | `influx` |
| Kindred Code | `kindred-code` |
| Ralph++ | `ralph-plus-plus` |
| Restore SGI Indy | `restore-sgi-indy` |
| NAO bridge | `nao-bridge` |
| Cardinal | `cardinal` |
| … | … |

### 5B.6 Ideas

Speculative items not yet linked to a project live under `ideas/` with the tag `idea`, confidence `0.5–0.7`. If softly related to a project they may carry the `project:<slug>` tag alongside `idea`. When promoted, the document moves to `projects/<slug>/`.

### 5B.7 Lens reading patterns

| Goal | Method |
|------|--------|
| All tasks for a project (tag convention) | `lithos_task_list(tags=["project:<slug>"])` |
| All tasks for a project (metadata convention) | `lithos_task_list(metadata_match={"project": "<slug>"})` |
| Ready tasks for a project | `lithos_task_ready(project="<slug>")` *(metadata shorthand)* |
| Effective project set | Union of the two list queries, deduped by id — both halves always, since membership honours both conventions (§5B.1) — or client-side filtering over the dashboard snapshot (§5.3), which is what Lens does |
| All docs for a project | `lithos_list(path_prefix="projects/<slug>/")` |
| Search within a project | `lithos_search(query="...", path_prefix="projects/<slug>/")` |
| Project context docs | `lithos_list(path_prefix="projects/", tags=["project-context"])` |

### 5B.8 Multi-project tasks

A task carrying multiple `project:*` tags (or a tag conflicting with metadata) is unusual but supported: the Operator View renders one chip per distinct project and emits a telemetry warning; the Planning View shows the task once per group it claims membership of (visible duplication beats hidden behaviour).

### 5B.9 Configurability

`[tasks].project_tag_key` (default `"project"`) makes the tag-key configurable per deployment — it spells the tag convention rather than choosing between the two. There is no posture knob: `[tasks].project_convention` is parsed and ignored (§4.4).

---

## 5C. Curated Write Actions

> [!important] This section replaces every previous "strictly read-only" statement
> Lens is an operator console for a **small curated action set**. This is deliberately neither read-only nor CRUD: the actions are the ones an operator needs while looking at the dashboard, and nothing more. Sequencing: ROADMAP T3; execution plan: [`docs/prd/t3-curated-write-actions.md`](./prd/t3-curated-write-actions.md).

### 5C.1 Posture and security boundary

- **Always on — there is no read-only mode.** Write routes are registered like every other route group, and whether an affordance renders depends on the task's state and on whether an operator identity resolves (5C.5), never on configuration. *(Decided 2026-10-01. Earlier versions of this section specified a `[writes] enabled` flag, default off, with route gating. Lens is a single-operator console whose one deployer is its one operator; a second posture doubled the surface to specify and test in order to protect a deployment that does not exist.)*
- **In scope:** complete gates (split by gate type, 5C.2), reopen, cancel, create task/epic/gate, and add dependency edges. Removing an edge is not in Lens yet (5C.2).
- **Out of scope (permanently, absent new requirements):** completing ordinary tasks (agents finish their own work), claim/renew/release (agents manage their own claims), `lithos_task_update` (editing titles/descriptions/tags), deleting tasks (no such tool exists), general edge management (removing or re-typing arbitrary edges, re-parenting as one action), bulk operations.
- **Security boundary — stated explicitly:** Lens has **no authentication or authorization**. It is designed for a single-operator, trusted local network. Anyone who can reach the Lens port can perform any action in this section. Deployments MUST NOT expose Lens beyond the trusted network, and the operator page (5C.5) MUST state this boundary; the settings view (§13) takes the statement over when it exists. The only request-level protections are the Origin/Referer check and operator attribution (5C.6), which are hygiene, not security.

### 5C.2 Actions

| Action | Lithos tool | Surfaces |
|--------|-------------|----------|
| Complete gate | `lithos_task_complete(task_id, agent=<operator>, outcome=…)` | Gates section rows (and wherever attention promotes them), side panel, gate detail, Planning human-gate queue |
| Reopen | `lithos_task_reopen(task_id, agent=<operator>)` | Detail page of completed/cancelled tasks; the completion receipt |
| Cancel | `lithos_task_cancel(task_id, agent=<operator>, reason=…)` | Detail page and row overflow menu of open tasks |
| Create task / epic / gate | `lithos_task_create(title, agent=<operator>, description?, tags?, metadata?, task_type?, depends_on?, parent_task_id?)` | "New task" affordance on the dashboard; "add child" on epic detail |
| Add dependency edge | `lithos_task_edge_upsert(from_task_id, to_task_id, type, agent=<operator>)` | Task detail "add relation" affordance |

Per-action requirements:

- **Complete gate.** The primary write. Lens deliberately offers **no complete action for ordinary tasks** — the operator's completion surface is gates only — and what it offers on a gate depends on who resolves that gate:

  | Gate type | Resolved by | Lens offers |
  |-----------|-------------|-------------|
  | `human` | a person, by definition | **Complete** — one action |
  | `external_task` | whoever learns the outside wait is over; nothing in Lithos resolves it | **Complete** — one action |
  | `timer` | itself, at `ready_at` | **Proceed anyway…** — confirm page |
  | `ci`, `pr` | whatever watches the check or the PR | **Proceed anyway…** — confirm page |
  | any other value | unknown to Lens | **Proceed anyway…** — the cautious path |

  The action is labelled **Complete**, never "Approve": completing a gate means what its author says it means (for a loom needs-human gate it is the retry gesture), so Lens states what it does and shows the gate's description beside the action. The **proceed-anyway confirm page** (`GET …/approve`) MUST work without JavaScript and states only what Lens can read: what would otherwise resolve the gate (a timer's `ready_at` — and, when that has passed, that the gate no longer blocks anything; a PR gate's PR link; otherwise the gate's description), the waiters completing it releases, and that whatever watches the gate will find it closed. It MUST NOT describe how the gate's author reacts. A POST for a machine-owned gate without the page's confirmation is redirected to the page, not performed. An optional operator note is sent as `outcome`; without one the outcome is `Completed via Lens by <operator>`, or for an override `Completed early via Lens by <operator> — proceed anyway; <gate type> gate had not resolved`, so the record never claims a wait ended that did not. On success, surface the returned **`unblocked[]`** — a list of task **ids**; Lens resolves the titles — as `Unblocked N tasks` with the first few titles, and offer **Reopen gate**, implemented as `lithos_task_reopen` on the gate. It is labelled a reopen, not an undo: it re-blocks the waiters but does not recall anything their agents started in between.
- **Reopen.** On success, surface the returned **`reblocked[]`** (task ids) — `Re-blocked N dependents` — since reopening a *completed* blocker/gate takes previously-ready dependents back off the frontier. Reopening a *cancelled* blocker instead **un-strands** its dependents (`blocker_unsatisfiable` → waiting) and re-blocks nothing, so `reblocked[]` is empty by design; Lens states how many dependents are waiting on it again, from the task's active outgoing dependency edges. The UI copy MUST distinguish the two cases before and after the write, because reopen-the-cancelled-blocker is the standard remediation for Needs-attention rule 1. Lithos records the reopen as a finding and clears the outcome; the copy says the prior outcome is kept in that finding.
- **Cancel — consequence-aware.** When `[writes].confirm_cancel = true` (default), the confirm step states the consequence plainly, from a bounded downstream walk over **active** `blocks`/`waits_on_gate` edges (§5.7's edge states and cache) that crosses project boundaries: how many open tasks the cancel **strands directly** (they become permanently blocked until re-routed) and how many more sit **behind them**, listing the first few; when the walk hits its budget or an edge read fails, both numbers are lower bounds and are rendered "≥ N" with the reason. It also states the active claims the cancel releases (by agent), that a task's open children are **not** cancelled with it, and — for a gate — that its waiters become unsatisfiable and completing it is how they proceed (§5.2.3). The confirmation MUST work without JavaScript (a server-rendered confirm page: `GET …/cancel` → confirm form → `POST`). With `confirm_cancel = false` the same facts appear on the receipt instead. The optional `reason` is sent, but Lithos persists it **only in the event payload** — the UI must not promise it survives a reload.
- **Create.** A single form for `task_type` ∈ `task` / `epic` / `gate`, with `depends_on[]` (one per line) and `parent_task_id` typed or pasted as full or short ids (Lithos resolves prefixes; there is no task datalist and no search endpoint — **Add child** on an open epic pre-fills the parent), tags (one per line, since a comma can be part of a tag), and an optional project (a lowercase slug, with a datalist of the open tasks' projects, written to **both** conventions per §5B.1). For gates, gate metadata is **validated by Lens first** — a person creates only `human`, `external_task` and `timer` gates (a hand-made `ci` or `pr` gate has nothing watching it, and loom creates its own `pr` gates), so every other gate type is refused before any call; `ready_at` is required for `timer` and must parse (a `datetime-local` value read as UTC) — then revalidated by Lithos (`invalid_input`), which re-renders the form with input kept and the message on the field it names. An `ambiguous_id_prefix` lists its candidates (short id and title, as text) under the field the prefix was typed in; the operator corrects the field. The task's metadata is the project, `lens_request_id` and the gate's fields — the form has no input for advisory keys. **Create is de-duplicated on a request id — by Lens, in memory, best effort.** The server mints a random id when it renders the form, and Lens writes it as `metadata.lens_request_id` (provenance; nothing reads it back yet). Lithos enforces nothing about that key (create mints a new id and inserts), so Lens keeps each request id's outcome in a bounded in-process map: (1) submits carrying the same id are serialised — any that arrive while one is in flight wait and receive its outcome, never making a call of their own; (2) a submit whose id already created a task lands on that task and creates nothing; (3) **an unknown outcome is never retried under the same id**: after a transport failure the original call may still be running, and the page MUST say "not visible yet" — never "not created" — linking to the board and offering *Start again* (the form with the input kept and a new request id, the operator's explicit decision); (4) a refused id is forgotten, so a corrected submit may create. A double-click, a resubmit or the back button creates one task; a create whose outcome Lens never learned can still be duplicated if the operator starts again while it lands, and a Lens restart between a submit and its resubmit forgets the request id (closing both needs an upstream idempotency key). Create carries no `expected_status`: §5C.6's pre-check covers forms on an existing task.
- **Add dependency edge.** Offered on an **open** task's detail page as **sentences**, each mapping to one edge — "this task is blocked by ▁" (`blocks`, other → this), "this task blocks ▁" (`blocks`, this → other), and, on a gate's detail page only (`task_type = gate`), "▁ waits on this gate" (`waits_on_gate`, this gate → other). There are no `parent_child` sentences (a parent is set when a task is created) and no `discovered_from` (provenance agents record). The other task is typed as a full id or a prefix of at least six characters; `lithos_task_get` resolves it, and an ambiguous prefix lists its candidates (id and title, as text) under the input for the operator to retype. A **confirm step** (`GET …/edges/new`) restates the relation with both titles and its readiness meaning by the blocker's status — an open blocker holds its dependent until it completes, a completed one is already satisfied, a cancelled one strands it (`blocker_unsatisfiable`), and a waiter waits until its gate resolves (completed, or a timer gate past `ready_at`) — before the one form that writes it, because direction is the mistake this form exists to prevent. The upsert carries no `metadata`: the edge's `created_by` already records the operator. **An existing relation makes no write.** The upstream call is an upsert — on an existing `(from, to, type)` it returns the same success payload as an insert and replaces that edge's metadata — and other agents' edge writes emit no event, so Lens's cached edges can be stale. The confirm step and the POST MUST each re-read the focal task's edges from Lithos (evicting its cache entry first); when the relation already exists Lens says so — "this relation already exists (added by \<agent\>, \<date\>); nothing was written", the parenthesis dropped when the edge carries no stamps — and makes no upsert call. That outcome is a success, not a refusal. **When the POST's re-read fails, nothing is written** (an upsert could replace the metadata of an edge Lens could not see): 503, "Lens couldn't check whether this relation exists — nothing was written". After the write both endpoints leave the edge cache, so the page the redirect lands on renders from fresh reads. **Lens offers no removal**: a mis-drawn edge is removed outside Lens with `lithos_task_edge_delete` (live upstream since Lithos 0.6.0; ROADMAP ledger #2), and Lens can add a delete later. Two concurrent submits of one relation are not serialised: at worst they upsert the same edge twice with the same (empty) metadata. *Residual, from a writer outside Lens acting between Lens's read and its write:* another agent inserting the same relation in that gap has its metadata replaced by Lens's upsert. Closing it needs an upstream `created` signal on the upsert response.

### 5C.3 Write architecture

- **One write funnel.** Every action goes through a single path: resolve the operator, run the pre-check (5C.6), make the one Lithos call, classify the result (5C.4), write the audit line and span, mint the receipt, answer. Route handlers only parse their form. No write reaches Lithos by another path.
- **Form-encoded POSTs** (`application/x-www-form-urlencoded`); no JSON write API.
- **Dual-mode responses:** a plain form submission receives a **303 See Other** redirect (POST-redirect-GET) to a page rendered from fresh reads; an HTMX request (row-level actions only) receives the receipt fragment and triggers the existing reconcile. Every write path works without JavaScript.
- **Receipts.** What a write returned (`unblocked[]`, `reblocked[]`, the created task) is shown once, as a banner on the page the redirect lands on (`?receipt=<id>`), held in a small bounded in-memory store. A receipt is feedback, not state: it makes no claim the page below it does not re-derive, and an unknown or expired id renders nothing.
- **Refresh-after-write, never optimistic:** after any successful write, Lens re-fetches the affected data and renders from fresh reads. Write results inform receipts, not state.
- **Cross-tab convergence:** other open tabs converge via the normal SSE pipeline — upstream events cover complete/cancel/reopen/create. **Edge writes emit no upstream event**, and Lens publishes none of its own: after a successful edge write it evicts **both** endpoints from the edge cache in-process, so the page the redirect lands on renders from fresh reads, and other tabs converge on the edge cache's TTL or their next event. If a `task_edge.upserted` event ever lands upstream (ledger #1), other tabs converge on it.

### 5C.4 Error envelope mapping

Lithos write failures return `{status: "error", code, message}`. Lens MUST map each code to operator-actionable copy — never surface a bare code, never a 500 — and a refused write MUST say that nothing was changed. The mapping reads the **whole envelope** (the client's tool error MUST preserve every envelope field, not only `code` and `message`), since fields such as `candidates` carry what the copy needs:

| Code | Operator-facing copy (shape) |
|------|------------------------------|
| `task_not_found` | Complete and cancel return this for "not found" **and** for "not open". Lens re-reads the task: if it exists, the conflict page ("this task is now *\<status\>*"); if not, "Task no longer exists (it may have been removed since you loaded the page)." Create and edge return it for a task the request references (a prefix with no match, a missing parent, predecessor or edge endpoint): field-level re-render with the upstream message, input kept — unless the re-read shows the edge's own task gone. |
| `task_not_resolved` | (reopen) Conflict page: "this task is already open." |
| `invalid_input` | Field-level re-render of the form with the upstream message (e.g. invalid gate metadata), input kept |
| `ambiguous_id_prefix` | "‘\<prefix\>’ matches more than one task", with the envelope's `candidates` offered as choices |
| `cycle` | "This dependency would create a cycle. Nothing was changed." followed by the upstream message verbatim (it names the members by id; ids are linked as presentation only — Lens does not parse the message) |
| `parent_exists` | "*\<Task\>* already has a parent", naming it and the way to replace it (5C.2) |
| `self_edge` | "A task can't depend on itself." |
| `not_a_gate` | "*\<Task\>* isn't a gate — `waits_on_gate` edges must start from a gate task." |
| `invalid_edge_type` | A Lens defect (the form offers only valid types): the unknown-code path, logged at error |
| `agent_not_registered` | "Lithos has no registration for your operator identity, so it refused this write." with "try again": the registration Lens remembers is gone upstream, so Lens forgets it and the retry registers the identity first (5C.5) |
| *(unknown code)* | Show code + message verbatim with a "report this" hint — forward-compatible with new upstream codes |

### 5C.5 Operator identity

Writes are attributed to a **named human operator**, distinct from the Lens service agent:

- Resolution order: **`lens_operator` cookie** → **`[writes].default_operator`** → none. The cookie is user input and is validated on every read.
- **With no identity, no write affordance renders** — only a "choose an operator to act" link to the **operator page** (`GET`/`POST /operator`), which shows the current identity and its source, sets or switches it (then sets the cookie), and carries the security-boundary statement (5C.1). A POST that arrives without an identity is redirected to that page and is **not replayed** — the operator repeats the action.
- **Registration precedes the first write.** Lithos refuses a write by an unregistered `agent` (`agent_not_registered`; where registration is not enforced it registers the id untyped instead), so on first use of an identity Lens registers it — `lithos_agent_register(id=<operator>, type="human")` — and refuses the write if that fails. If Lithos later answers `agent_not_registered` anyway, Lens forgets that it registered the identity, so the next attempt registers it again (5C.4).
- **Impersonation guard.** Re-registering an existing id with a type overwrites that agent's type and un-archives it. Lens MUST look the id up **exactly** (`lithos_agent_info`) — not in `lithos_agent_list`, which hides archived agents by default — and accept an identity only when the lookup finds nothing or finds an agent of type `human`. Its own service agent's id, and any id that exists with another type or with none, is refused; when the lookup fails, a new identity is not accepted.
- Every write passes `agent=<operator>`. The service agent (`lithos-lens`, type `web-ui`) is used for reads and registration only — audit trails MUST be able to distinguish "Lens the process" from "the human driving it".
- The current identity is displayed near every write affordance, with a "switch" affordance.

### 5C.6 Concurrency, integrity, and audit

- **`expected_status` pre-check:** every write form carries the task status the operator saw. The handler re-fetches `lithos_task_get` and aborts with a conflict page ("this task is now *\<status\>* — reload") when the status differs. Lithos has no compare-and-set on tasks beyond applying complete and cancel only to an open task (and refusing to reopen an open one); this pre-check narrows (but cannot close) the race window, the upstream refusal is mapped to the same conflict page (5C.4), and the docs say so.
- **Origin/Referer check:** all POSTs require a same-host `Origin` (or `Referer`) header; mismatches, and requests carrying neither, are rejected with 403 before any Lithos call. This is CSRF hygiene on a trusted network, not an auth mechanism.
- **Audit log:** every write attempt — including each refusal — emits one structured log line — operator, action, `task_id`, argument summary, the status expected and observed, and the full result envelope — plus an OTEL span `lens.writes.<action>` (§15).

### 5C.7 API (writes)

| Endpoint | Action |
|----------|--------|
| `GET /operator` → `POST /operator` | Show, set or switch the operator identity; security-boundary statement |
| `POST /tasks/{task_id}/approve` | Complete a gate — calls `lithos_task_complete`. The handler **rejects a non-gate task** (409); there is deliberately no generic task-complete route (§5C.2). The path name is historical; the action is "Complete" |
| `GET /tasks/{task_id}/approve` | Proceed-anyway confirm page for timer / CI / PR / unknown gate types |
| `POST /tasks/{task_id}/reopen` | Reopen |
| `GET /tasks/{task_id}/cancel` → `POST /tasks/{task_id}/cancel` | Consequence-aware cancel (confirm page + submit) |
| `GET /tasks/new` → `POST /tasks/new` | Create task / epic / gate (`new` is a reserved task-path segment) |
| `GET /tasks/{task_id}/edges/new` → `POST /tasks/{task_id}/edges` | Relation confirm step; add dependency edge |
| `POST /note/{note_id}/feedback` | Relevance feedback on an Influx note: 👍 / 👎 for one of its profiles, a `lithos_note_update` tag patch (§10) |

---

# Part C — Knowledge Browser

The Knowledge Browser is the second surface. Sections are ordered by delivery track (see ROADMAP K1–K4 and the deferred pool): **Note View** and **Search** first, then the **Graph View**, then Feed / Feedback / Conflict Resolution, with Comparison and Reading Paths preserved in the deferred pool. Every section assumes the Common Core (§1–§4).

---

## 6. Note View

### 6.1 Purpose

`/note/{id}` is the canonical document page — the target of finding links, search results, feed cards, graph nodes, and wiki-links. It must render a real, readable document: this replaces the minimal plaintext renderer from the first Tasks milestones.

Data contract: one `lithos_read(id=…)` for the document, one `lithos_related(id, depth=1)` for the related panel, plus the capped title fan-out (§6.5). Note: the `lithos_read` response has **no top-level `path` field** — when Lens needs the note's path it must take it from metadata or a list query, not assume it on the read payload.

### 6.2 Markdown rendering — XSS posture (requirement)

- Rendering is **server-side** with `markdown-it-py`, configured `commonmark` preset plus the `table` and `strikethrough` extensions.
- **Raw HTML in note bodies is escaped, never rendered.** Note content is untrusted input (agents write it); Lens's safety posture is *never emit unescaped note content*, which removes the need for a sanitizer dependency.
- The link validator (`validateLink`) MUST reject `javascript:` and `data:` URL schemes (and any scheme not in an allow-list of `http`, `https`, `mailto`, and relative paths). A destination counts as *relative* only when it carries **neither a scheme nor an authority**: protocol-relative forms such as `//host/path` (and `///host/path`) MUST be rejected, since the browser resolves them against the page's scheme and navigates off-site.
- If markdown parsing fails for any reason, the fallback is HTML-escaped plaintext — never raw passthrough.

### 6.3 Wiki-link handling

`lithos_read.links` entries are **unresolved** — each is `{target, display}` with no note id (upstream ask in the ROADMAP ledger). Lens therefore resolves wiki-links per-click through a resolver route:

**`GET /knowledge/resolve?target=<target>&from=<source-note-id>`**

1. **UUID-shaped target** → redirect to `/note/{target}`.
2. **Path probe:** `lithos_read(path=target + ".md", max_length=1)` — on success, redirect to `/note/{id}`. (Truncated reads return complete frontmatter metadata, so this probe is cheap.)
3. **Disambiguation:** gather candidates from the source note's `lithos_related(from, include=["links"])` outgoing set and `lithos_list(title_contains=target)`. Exactly one candidate → redirect; multiple → a disambiguation page listing candidates with paths; zero → an "unresolved link" page offering a search link.

**Rendering rule:** wiki-links are spliced at the **token level** — `[[target]]` / `[[target|display]]` patterns are replaced only inside *text* tokens of the parsed token stream. Lens MUST NOT regex over raw markdown (that would rewrite wiki-link-shaped text inside code fences and inline code).

### 6.4 Metadata chips and lede

| Element | Source |
|---------|--------|
| `note_type` chip | frontmatter (`observation` / `agent_finding` / `summary` / `concept` / `task_record` / `hypothesis`) |
| `status` chip (colour-coded) | `active` / `archived` / `quarantined` |
| Confidence | `confidence` rendered as a percentage |
| `access_scope` chip | `task` / `agent_private` (or any other non-default value) — shown only when not `shared`, the default visibility (per the user story: "access scope when not shared") |
| `namespace` chip | explicit or path-derived |
| Tags | one chip per tag, each linking to `/knowledge?tag=<tag>` |
| Lede | `summaries.short` rendered above the body when present |
| Supersedes | when `supersedes` is set, a link to the superseded note ("replaces: …") |
| Authorship | `author`, `contributors`, `created_at` / `updated_at` |

### 6.5 Related panel

One `lithos_related(id, depth=1)` populates four groups:

- **Outgoing wiki-links** and **back-links** (incoming) — titles are included in the response.
- **Provenance** — `sources` (derived-from) and `derived` (derives), plus `unresolved_sources` rendered as inert stubs.
- **Typed LCMA edges** — incoming/outgoing edge records with `type`, `weight`, and `conflict_state`. Edge records carry endpoint ids only, so Lens resolves endpoint titles via a **capped, cached `lithos_read(id, max_length=1)` fan-out** (`[knowledge].related_title_fanout_cap`, default 20; beyond the cap, render id stubs with lazy resolution on demand).
- Each entry links to its note page; an "open in graph" affordance links to `/knowledge/graph?focus=<id>` (§8).
- A note that is an endpoint of an **unresolved `contradicts`** edge (looked up in the K2 edge snapshot, no extra call) carries a banner above its body naming the other note and linking to the edge panel (§8.4); absent when the snapshot is unavailable.

### 6.6 Produced-by-task chip

When `metadata.source` contains a task id, Lens calls `lithos_task_get` and renders a "Produced by task: *\<title\>*" chip linking to `/tasks/{task_id}`. A `task_not_found` result (or a non-task `source` value) degrades to no chip — `source` is a free-form provenance field.

### 6.7 Cited-by panel — blocked upstream

**Requirement:** a note page SHOULD show "cited by findings in tasks X, Y" — the reverse of the finding → note link.

**Status: blocked upstream.** `lithos_finding_list` requires `task_id` (no `knowledge_id` filter exists), and `finding.posted` events lack `knowledge_id` — so there is no way to answer "which findings cite this note" short of scanning every task's findings. This requirement is **gated on the ROADMAP dependency-ledger ask**; Lens MUST NOT ship the O(all-tasks) scan workaround.

### 6.8 Retrieval-stats panel

`lithos_node_stats(node_id)` supplies a small stats panel — `salience`, `retrieval_count`, `cited_count`, `misleading_count`, `last_retrieved_at` — explaining why retrieval does or doesn't surface this note. `doc_not_found` renders default values. Arrives with the cognitive-search milestone (ROADMAP K3).

---

## 7. Knowledge Search

### 7.1 `/knowledge` landing

- A search box lives in the global nav on every Knowledge page; submitting goes to `/knowledge?q=…`.
- **With a query:** `lithos_search(query, mode="hybrid", limit=[knowledge].search_limit)`. Result cards show title, path, score, `updated_at`, an `is_stale` marker, and the snippet.
- **Snippets MUST be rendered escaped.** Verified live: `lithos_search` snippets contain raw markdown (headings, wiki-link syntax, code). Lens HTML-escapes snippet text (query-term highlighting, if any, is applied *after* escaping). Snippets are never fed through the markdown renderer.
- **Without a query:** two sections, in this order — **"Your notes"**, the most recently updated **non-intake** notes, then **"Recent intake"**, the most recently updated **intake** notes — each newest-first by `updated` and cut to `[knowledge].recent_limit`. A note is **intake** when it carries an `ingested-by:*` tag **or** its path starts with one of `[knowledge].intake_path_prefixes` (default `["articles/", "papers/", "digests/"]`); a note that is both appears once, under intake. Both sections are a partition of one newest-first walk of `lithos_list` (paged via `offset` to the response's `total`, since the tool has no ordering parameter), so they cost no extra call; the walk covers the whole corpus up to its 20,000-note runaway guard (5,818 notes on 2026-10-05, ~4,200 of them intake). Each section's heading links to that section on its own (`?section=notes` / `?section=intake`, filters kept).
- **Namespace filter `?namespace=<prefix>`**, on the landing and on search: a row of the top namespaces present in what was fetched (by count, most first — the intake namespace dominates and is shown, not hidden) plus "all". The namespace is **path-derived** — a note's first path segment, matched as the prefix `<ns>/` — because `lithos_list` cannot filter on frontmatter `namespace` (ROADMAP ledger #16). Search passes it as `lithos_search(path_prefix="<ns>/")`; the browse sections filter on path Lens-side, after the walk, so the row still counts every namespace — over every fetched note, whichever section is shown (a `?section=` view offers the same row as the landing).
- **Metadata chips on every card and row:** the note page's chips (§6.4 — type, status colour-coded, namespace, confidence, scope when not `shared`) in a compact one-line variant, so a quarantined hypothesis and a shared summary do not look alike in a list. Neither `lithos_search` rows nor `lithos_list` items carry these fields (ROADMAP ledger #16), so Lens reads each row's frontmatter with a `lithos_read(id, max_length=1)`, once per id per request, for the first `[knowledge].list_chip_fanout_cap` (default 40) rows; past it rows render chipless and the page says "chips shown for the first N". A failed read leaves only its own row chipless.
- **Tag browse, `/knowledge/tags`:** linked from the landing ("Browse tags"); every tag with its note count from `lithos_tags`, most notes first (ties by name), each linking to `/knowledge?tag=<tag>`; a `?q=` substring filter and a `?prefix=` facet over the `key:` families present in the data (derived, not a fixed list); cut to `[knowledge].tags_page_limit` (default 500) with "N more — narrow the filter". The landing's "Filtered by" line shows the active tag's note count.
- Filters: `q`, `tag` and `namespace` (`?tag=` maps to the `tags=` argument of search/list; `?namespace=` as above). `tag` and `namespace` compose, and the "Filtered by" line names both. Richer filtering belongs to the feed (§9).

### 7.2 Cognitive search evolution

Later (ROADMAP K3), `lithos_retrieve` becomes the **default engine** for `/knowledge?q=`:

- On any retrieve error, Lens falls back **silently** to `lithos_search` with a small "fast search" badge; a persistent toggle lets the user force fast search.
- Result cards gain the LCMA audit fields: **scout chips** (`scouts`), expandable **reasons**, and a **salience bar** — the retrieve result shape is `lithos_search`-compatible plus these additive fields.
- The response-level `receipt_id`, `temperature`, and `terrace_reached` render as **footer provenance text only** — no click-through, because no MCP read surface for receipts exists (ROADMAP ledger).

> [!warning] Working-memory rule (hard requirement)
> Lens MUST **never pass `task_id` to `lithos_retrieve`**. When `task_id` is set, Lithos upserts per-`(task_id, node_id)` working-memory rows — human browsing must not pollute any task's working memory. Lens passes only `query`, `limit`, optional `tags`/`path_prefix`/`namespace_filter`, and `agent_id=<lens service agent>` for audit and access-scope gating.

### 7.3 Answer synthesis and complexity (LLM, optional)

When `llm.enabled = true`, a "Synthesise answer" toggle passes the top-N snippets to the configured LLM with a citation-required prompt and renders the answer above the (still visible) result list; citations click through to note pages. If `llm.synthesis_prefer_mcp = true` and Lithos exposes a synthesis tool, Lens prefers the MCP path. A session-scoped complexity slider (1–5, default `llm.default_complexity`) modulates verbosity in every LLM prompt. LLM failures hide the synthesis block, keep the results, and show a non-blocking badge. Hidden entirely when LLM is disabled. Sequencing: ROADMAP X1+.

---

## 8. Knowledge Graph View

*Execution plan: [`docs/prd/k2-knowledge-graph-view.md`](./prd/k2-knowledge-graph-view.md) (2026-10-05). This section was rewritten with that PRD against the live store: the edge vocabulary, the data path and the node-size rule below replace earlier drafts that named edge types which do not exist and a salience signal that is flat.*

### 8.1 Purpose and modes

Interactive visualisation of the knowledge base as a typed, weighted graph, with a complete server-rendered text baseline (the page is reviewable with no JavaScript; the canvas is drawn from the same embedded payload). Two modes on one route:

- **Focus (ego-graph) mode — first-class:** `/knowledge/graph?focus=<note-id>&depth=1|2` renders the neighbourhood of one note: its typed edges one or two hops out, its wiki-links and provenance one hop out. This is the mode reachable from note pages and the one sized for the real corpus (~5,800 notes, ~9,400 typed edges).
- **Scoped global mode:** `/knowledge/graph?type=<t>` and/or `?namespace=<ns>` renders every edge in that slice of the table. **There is no unscoped render**: with neither a focus nor a filter the page is a **scope picker** listing each edge type and namespace with its edge count and the unresolved-contradictions count. `?type=contradicts` is the contradictions queue (unresolved first).

### 8.2 Data assembly

- **Edge-table snapshot.** One unfiltered `lithos_edge_list()` call fetches the whole edge table (no limit, offset or ordering exists upstream — ROADMAP ledger #13) into a server-side snapshot held under `[knowledge].graph_edge_table_ttl_s` with single-flight, indexed by endpoint, type and namespace, and patched in place from `edge.upserted` events (which carry identity and `conflict_state` but not weight or evidence; a patched row is marked partial until the next fetch). Every graph read — ego assembly, scoped mode, facets, the queue, the note-page conflict banner — is served from it. A table over `[knowledge].graph_edge_table_max_edges` is refused ("graph too large to index") and only filtered reads are served. The page states the snapshot's age.
- **Wiki-links and provenance** for the focus note come from one `lithos_related(focus, include=["links","provenance"], depth=1)`; these entries carry titles. Depth above 1 is not expanded for these layers (`lithos_related` returns a flat reachable set with no intermediate pairs).
- **Node facts** (title, `note_type`, `status`, `namespace`, `confidence`, lede) come from a semaphored, cached `lithos_read(id, max_length=1)` fan-out — `[knowledge].graph_note_facts_ttl_s`, per-render cap `[knowledge].graph_title_fanout_cap` — patched from `note.created`/`note.updated`/`note.renamed` for the fields those events carry (title and path only) and **invalidated for the rest** — a `note.updated` marks type, status, namespace, confidence and lede stale so the next draw re-reads that node, since the same event fires when misleading feedback quarantines a note — and marked missing on `note.deleted` or `doc_not_found`. Edges outlive notes upstream; an endpoint that does not resolve is drawn as a **missing-note ghost** (id label, dashed outline), never dropped.
- Node and edge panels are server-rendered for `?selected=<note-id>` / `?edge=<edge_id>` and swapped by HTMX on click; no further Lithos call beyond the facts cache.

### 8.3 Rendering

**Edge types are unvalidated strings upstream.** Lens keeps a known-type table — direction and symmetry are facts from the Lithos source and are cited in the `lithos_edge_list` contract — and renders anything else as unknown. The legend lists only the types present in the drawn graph, one plain-language line each.

| Edge | Direction | Style |
|------|-----------|-------|
| `supports`, `refines`, `is_example_of`, `depends_on` | directed (from → to) | solid, arrowhead, one fixed colour per type |
| `related_to`, `analogy_to` | symmetric (usually stored `from_id <= to_id`; `lithos_edge_upsert` keeps a caller's order, so symmetry comes from the type, not the endpoint order) | solid, no arrowhead, one fixed colour per type |
| `derived_from` (provenance) | directed, derived → source | dotted grey, arrowhead |
| `contradicts` | symmetric | **unresolved** (`conflict_state` null, or any marker other than the four resolutions — `lithos_edge_upsert` stores a caller's marker unvalidated): red, dashed, emphasised, counted in the toolbar; **resolved**: muted with its label (`accepted_dual` / `superseded` / `refuted` / `merged`) |
| wiki-link | as written | thin grey |
| *(unknown type)* | as stored | neutral grey, arrowhead, labelled with the raw type — forward-compatible |

- **Weight → line width**, linear over [0.1, 1.0]. Edges below `[knowledge].graph_min_weight_default` (0.1) are hidden by default with the hidden count stated; a `min_weight=` control goes to 0. (Consolidation `related_to` edges start at 0.03 and dominate the low end.)
- **Provenance filter** over the `provenance_type` values present (inferred / reinforced / declared / other), all on by default, hidden counts stated.
- **Node size = degree within the drawn graph**, stated as such. Salience is **not** used for size in K2: 90% of nodes sit at the salience floor, and `lithos_node_stats` arrives with K3, which may add salience as a size toggle.
- **Node colour = namespace** by default, `note_type` on a toggle; `archived` greyed, `quarantined` with the note page's red ring.

### 8.4 Interactions

- Click a node → **node panel** (title, chips, lede, degree in view, relations in view by type, "open note", **Centre on this** → `?focus=<id>` keeping depth and filters, dropping expansions).
- **Expand in place** (focus mode; amended 2026-10-10, K2 D16): **Show its neighbours** in the node panel is the primary action, with double-click as a shortcut. It adds that note's filtered typed edges and their far endpoints; a note visible only through a focus wiki-link/provenance pair can also expand typed edges. Surviving nodes keep their positions during expansion and collapse. Ordered, repeatable `expand=` parameters restore the exploration against available data; fresh loads are deterministic for identical data, fonts, URL and canvas size, but need not reproduce the live layout after collapse, resizing or refreshed facts. **Collapse** removes an expansion request and its transitive first-introduction (`via`) dependants, with their names/count previewed; shared notes/edges still supplied by another branch remain. Back restores the previous URL state. "+N" counts newly visible notes; an edge-only mark identifies additional relations between visible notes. Server-calculated eligibility distinguishes visible additions from the typed-node cap (§8.6). Each over-cap expansion is refused independently. Text, canvas and panels describe the same returned view; only one expansion/collapse request runs at a time, and history travel retires pending responses.
- **Full-page canvas** (amended 2026-10-10, K2 D17): `canvas=full` fills the window below the header with the toolbar, key and panel (a drawer at 768px and wider, a bottom sheet below it) over the canvas; the text baseline follows below it. Toggle in place without moving model coordinates, and preserve the mode in existing navigation and panel URLs. Presentation does not change the rendered graph's identity or invalidate its panel render ID. Fit/pan account for overlays and retain the readable zoom floor; panel close restores keyboard focus. There is still no unscoped render (§8.1): general browsing is a focus or scope, then expansion in focus mode.
- Click an edge → **edge panel**: the relation sentence with direction, type, weight, namespace, provenance actor and type, timestamps, and the stored **evidence** — for an inferred edge the `rationale` paragraph with `model` and `confidence` chips; otherwise escaped text or "no rationale recorded" — then both endpoints as cards. For `contradicts` the conflict state leads and the two cards sit **side by side**: the two-pane read §11 needs, present before its write is. Resolving is not a K2 action (§11, deferred pool); the panel reserves the place for it.
- Search within the drawn graph; focus/dim; depth control showing each depth's would-be node count before it is requested.
- Filters: edge type (scoped mode), namespace, minimum weight, provenance. Tag and date filters are **not** offered: edges carry neither, and filtering nodes on them would need the per-node read the cap bounds.
- Centrality overlay: **deferred pool** (little signal at the live degree distribution).

### 8.5 Freshness

The hub consumes `note.created`, `note.updated`, `note.deleted`, `note.renamed` and `edge.upserted` in a **knowledge scope** that never reaches `/tasks/events`; the graph page subscribes to `GET /knowledge/events`. Server-side, the events patch the edge snapshot and the note-facts cache. `edge.upserted` is emitted by `lithos_edge_upsert`, inferred-edge assertion and `conflict_resolve` — **not** by `related_to` reinforcement, `derived_from` projection or weight decay (ledger #15), which converge on the snapshot TTL. Edge events carry empty tags, so Lens's upstream subscription uses no `?tags=` filter. As on the task graph page, a change in the drawn set shows a **"graph changed — refresh"** pill rather than auto-re-layouting.

Expansion/collapse is an explicit refresh of the whole view from the latest available snapshot and facts, and may update unrelated elements. Commit the text, canvas and panel together, preserving surviving node positions. Requests can read the focus's related layers, refresh an expired snapshot, and re-read stale facts within existing limits; zero upstream calls are not promised. A failed or whole-view-refused response leaves the current view and URL intact with a notice and a link to load the requested URL normally. A valid view containing an individually refused expansion can commit. Events or reconnects during the request keep the refresh pill visible after the swap.

### 8.6 Caps and degradation

The cap counts the focus (in focus mode) and distinct endpoints of drawn typed edges. Wiki-link/provenance-only notes do not count until promoted to typed endpoints. An expansion may therefore add to the cap count without adding a visible note; the server supplies eligibility and the resulting cap count separately from visual additions, and rechecks on each request.

A scope over `[knowledge].graph_focus_max_nodes` (250) or `[knowledge].graph_global_max_nodes` (500) — a focus view's expansions included, each refused on its own (§8.4) — is **refused** with its count and the filters or depth that would bring it under — never rendered degraded or truncated silently. Filters apply before the cap so that hiding faint edges is a way under it. A failed `lithos_related` costs the wiki-link and provenance layers with an inline note; a title fan-out that reaches its cap or fails leaves nodes labelled by id and says so; an unavailable snapshot renders the page's refusal and the note page's conflict banner is simply absent.

---

## 9. Feed View

*Sequencing: ROADMAP K4. Requirements preserved in condensed form.*

- Time-ordered cards over `lithos_list(path_prefix?, tags?, since?, limit, offset)` — title, updated date, tags, confidence, and a lede (`summaries.short` when present, else a content excerpt via `lithos_read`).
- Filter bar: tag chips, date range, `note_type`; pagination via `offset` with "Showing N of M" from `total`.
- Cards click through to `/note/{id}`; feedback buttons per §10; "open in graph" per §8.
- **Influx integration conventions are optional.** Profile membership as `profile:<name>` tags, per-profile scores in a `## Profile Relevance` body section, `## Abstract` extraction, and `**Local file:** /archive/...` links are Influx conventions, not Lithos guarantees. The feed MUST render gracefully when they are absent, and archive links appear only when the optional `/archive` mount (§3) exists.

---

## 10. Feedback Mechanism

### 10.1 Overview

Lens is where humans generate relevance feedback. For Influx-authored notes, feedback is profile-scoped and stored as tags on the existing note: `influx:rejected:<profile>` / `influx:accepted:<profile>`. The scheme is Influx-centric and optional; the mechanism (tag patches) is general.

### 10.2 Writing feedback — `lithos_note_update` patches

> [!important] The old read-then-rewrite-whole-note contract is obsolete
> Feedback writes use **`lithos_note_update`**, which patches frontmatter (tags / metadata / title / status) **without resending the body**. Lens never round-trips note content to change a tag.

Flow:

1. `lithos_read(id, max_length=1)` — fetch current tags and `version` (truncated reads return complete metadata).
2. Compute the new tag list (add/remove the feedback tags).
3. `lithos_note_update(id, agent=<operator>, tags=<new list>, expected_version=<version>)`.
4. On `{status: "version_conflict"}` — re-read and retry once; then surface the error.

The `tags` argument replaces the full list (that is why step 1 exists); `metadata` patches, when used, are additive per-key merges. Feedback writes follow the §5C write-funnel and operator-identity contract — they are writes, attributed to the human operator.

### 10.3 Entry points and API

| Entry point | Mechanism |
|-------------|-----------|
| Feed view (the `/knowledge` landing's Recent intake rows) | 👍 / 👎 buttons on each card |
| Note view / graph panel | 👎 button |

Buttons render only on a note carrying at least one `profile:<name>` tag, **one pair per profile** — a verdict is about one profile, so a note in several asks for each separately — and a verdict the note already carries renders pressed, so the operator sees it and can change it. With no operator identity (§5C.5) no button renders; a verdict the note carries is stated as text.

```
POST /note/{note_id}/feedback          (form-encoded)
profile=<profile>&verdict=accepted|rejected&next=<page to return to>
```

*(Decided 2026-11-07, K4. Earlier versions sketched `POST /api/feedback` with a JSON body and a JSON `{"status": …}` answer; §5C.3 governs every write, so the endpoint is a form POST at the note's path like the task writes.)* It goes through the §5C write funnel — Origin check, operator (a POST with none is sent to the operator page and not replayed), registration, one audit line — with the note's `version` as the pre-check: the action reads the note (§10.2 step 1), sends the tag list with that version as `expected_version`, and on `version_conflict` re-reads and retries once. A note already carrying exactly the verdict asked for is written nothing. Success is a 303 to `next` with a receipt; a refusal, a second conflict or an unknown outcome is a page that says what changed — errors are shown in the UI, never swallowed. Profile-scoped views SHOULD exclude notes carrying `influx:rejected:<active-profile>` by default (not yet built).

---

## 11. Conflict Resolution UI

*A knowledge write (deferred pool — see ROADMAP; feedback, §10, was the first); follows the §5C write-funnel and operator-identity contract.*

When `contradicts` edges exist, Lens exposes a resolution panel on the relevant notes and on the edge in the graph view (§8.4):

```python
lithos_conflict_resolve(
    edge_id=edge_id,
    resolution="superseded",  # accepted_dual | superseded | refuted | merged
    resolver=operator_id,
    winner_id=winning_note_id,  # required when resolution == "superseded"
)
```

UI affordances:

- Resolution dropdown with the four valid values
- Winner picker (required for `superseded`), choosing between the edge's `from_id` and `to_id`
- An optional free-form reason field is a UI-only annotation and is not persisted (`lithos_conflict_resolve` accepts no reason parameter); persisted resolution notes are deferred
- Side-by-side inspection of the endpoints before resolving (full comparison view is deferred — §12; a two-pane read is sufficient here)

On success Lithos emits `edge.upserted` carrying the new `conflict_state`, so the graph view redraws the edge with its resolution badge through the normal freshness path (§8.5). Unresolved contradictions surface via the graph toolbar counter and a banner on affected note pages. Error envelope handling per §5C.4 conventions (`invalid_input`, `not_found`, `update_failed`).

---

## 12. Deferred Surfaces — Comparison & Reading Paths

*Deferred pool (see ROADMAP). Requirements preserved in condensed form so they can re-enter the sequence without re-design.*

- **Note comparison:** place 2–N notes side-by-side (cap configurable) with three tabs — metadata (shared values highlighted), content (collapsed excerpts via `lithos_read`), and LLM-generated themes & shared-concepts (hidden when LLM disabled). Entry points: feed multi-select, graph multi-select, and the conflict panel's "compare endpoints". Read-only.
- **Reading paths:** an ordered traversal over a note subset — modes `salience` (via `lithos_node_stats`), `chronological`, `edge-traversal` (BFS over `builds_on`/`derived_from`), and `llm` (pedagogical ordering; LLM-gated). Output is a shareable ordered page; saved paths persist as a Lens-authored note with a structured block in the body.
- **Semantic projection** (UMAP/t-SNE layouts) remains blocked on Lithos exposing embeddings via MCP.

---

# Part D — Reference

Cross-cutting concerns and reference tables. Milestone sequencing lives in [`docs/ROADMAP.md`](./ROADMAP.md).

---

## 13. Settings View

Read-only. Displays:

- Lithos connection state: URL, MCP session status, SSE subscription state and last successful event time
- Effective Tasks-view tuning (`frontier_limit`, attention thresholds, `project_tag_key`, debounce, drawer size) with deprecation notices for any parsed-and-ignored legacy knobs (§4.4) — `visible_cap` and `project_convention` among them, each shown with the value parsed and the note that nothing reads it
- Graph page settings (`[graph]`) and Knowledge settings (`[knowledge]`)
- **Writes posture:** the current operator identity and the explicit trusted-network security-boundary statement from §5C.1 (until this view exists, the operator page carries it — §5C.5)
- LLM flags (enabled, provider, model, complexity default) — values only, never API keys
- Influx profile/threshold/model display parsed from `/etc/influx/config.toml` — **only when the optional mount exists** (§3); the section is hidden otherwise

Editing happens via TOML/env outside the container. Lens does not write to config.

---

## 14. Resilience & Error Handling

| Failure | Behaviour |
|---------|-----------|
| Lithos unreachable | Banner "Lithos is offline"; degraded panels; boot survives (§4.1); write affordances disabled; retry transparently |
| `lithos_task_ready` / `lithos_task_blocked` errors | Dashboard renders the master open list flat with a warning banner naming the failed read; no silent classification — a half-answered frontier classifies nothing. This is the only frontier-loss path: a pre-0.4 server (no such tools) lands here too, and is reported as the read failure it is rather than diagnosed as a version |
| Frontier re-read (skew retry) fails | Keep the first generation rather than mixing generations, and report the failure — the "all systems healthy" stripe is gated on that error channel. The retry re-reads EVERY read of the generation (master open list, both frontiers, both resolved windows) and is adopted whole or not at all, so a failure on any one of the five lands here. It fires on any freshness contradiction between the independent reads: the same id in both frontier responses, a workable open row in neither below the limit, an id in both the open snapshot and a resolved window, or an id a frontier returned that the open read did not. A frontier-only row that SURVIVES the retry drives no row decoration and not the reconciliation banner — the row is in no open section, so there is nothing to mark "awaiting reconciliation" — but it does rule out the empty-corpus panel: a load whose own reads disagree cannot claim there is nothing here. It also withholds the system-wide "all systems healthy" stripe when NO read of the adopted generation placed it (absent from the open snapshot and from both resolved windows): an unplaced row reached no section, so the attention rules never examined it and it may be a newly-ready open task the open read missed. A frontier-only id a resolved window DID return renders there and keeps the stripe. Withholding is all it does — no banner is raised, and the page still makes no claim that the row is missing from the board |
| `lithos_task_children` errors | Epic chip renders without a progress fraction; tooltip explains |
| `lithos_task_get` → `task_not_found` | Not-found panel with a link back to `/tasks` (never HTTP 500) |
| `lithos_task_edge_list` fan-out partial failure (graph page) | Render the partial graph with a "N tasks could not be fetched" banner **and** carry the incomplete set into every derived claim (§5.7): affected nodes render `edges unknown` and are never classified isolated; the longest chain, focus lit-set and downstream impact are labelled lower bounds |
| Write tool errors | Mapped per §5C.4; network failure mid-write renders "the action may or may not have applied — refresh to see current state" (writes are not idempotent) |
| Expired claims | Invisible by design (§5.1) — claim lists are labelled "active claims"; Lens never renders an expired/released inference |
| `lithos_retrieve` errors | Silent fallback to `lithos_search` with a "fast search" badge (§7.2) |
| `lithos_node_stats` → `doc_not_found` | Render default salience/count values |
| Wiki-link resolver finds zero/multiple candidates | Unresolved page / disambiguation page (§6.3) — never a 500 |
| Markdown rendering failure | HTML-escaped plaintext fallback (§6.2) |
| `lithos_read` for a finding link fails | "View document" fallback label; one warning per panel |
| `lithos_finding_list` fails | Detail renders metadata sections + findings retry affordance |
| Watcher note events without `id` | Debounced refetch fallback (§8.5) |
| Graph caps exceeded | "Refine your filters" banner + truncated sample (task graph: refuse render over `[graph].max_tasks`) |
| `lithos_note_update` → `version_conflict` | Re-read, retry once, then surface (§10.2) |
| Feedback / conflict write fails | Toast error with retry; never silently dropped |
| LLM disabled / provider error | LLM-gated surfaces hidden / per-feature fallback with non-blocking toast; misconfiguration at startup logs and effectively disables LLM |
| SSE disconnect | Paused badge; polling fallback; on reconnect: `Last-Event-ID` replay + one full refresh (§5.8.3) |
| SSE unsupported by Lithos build | Disable SSE after initial failure; polling only; state surfaced in settings |
| Archive file missing (optional mount) | Link renders; `/archive/...` 404 shows a placeholder |

---

## 15. Observability

### OTEL — Required, On by Default

Deliberately **not** the Lithos/Influx pattern. Those services put the SDK behind an optional `otel` extra with an ImportError guard, which leaves the enabled path covered only on machines that opted in — an enabled-path test that skips when a package is absent is not a test. In Lens the OTEL packages are required dependencies, telemetry is on by default, and `make check` exercises the real SDK.

`telemetry.enabled` governs **export**, not whether the instrumentation exists. With no endpoint and no console fallback, providers are installed and spans are created but nothing leaves the process — which still puts `trace_id` on every log record. Setting it false is the one escape hatch.

Endpoint resolution, highest priority first: `LITHOS_LENS_OTEL_ENDPOINT` → `[lithos-lens.telemetry] endpoint` → the standard `OTEL_EXPORTER_OTLP_ENDPOINT` → nothing exported. The per-signal `OTEL_EXPORTER_OTLP_{TRACES,METRICS,LOGS}_ENDPOINT` variables override the derived paths, so the three pipelines can be configured independently.

HTTP server spans are auto-instrumented (`opentelemetry-instrumentation-fastapi`) rather than hand-rolled, because span names and `http.route` must come from the route TEMPLATE: Tempo's metrics generator turns span names into Prometheus series, and Lens routes on ids. The same rule governs metric labels — bounded sets only; unbounded values belong on spans. `/health`, `/static/` and `/tasks/events` are excluded from tracing (§8 of [`SPECIFICATION.md`](./SPECIFICATION.md) records why each).

Both log sinks are size-bounded. `MAX_LOGGED_VALUE_CHARS` is applied centrally in `JsonFormatter` for stdout, and by a record-replacing filter on the OTLP export handler, which runs no formatter of its own.

**Key spans:**

| Span | Description |
|------|-------------|
| `lens.request` | Each HTTP request |
| `lens.tasks.list` | Dashboard assembly (five-call fan-out); attributes: per-section counts, truncation flag |
| `lens.tasks.frontier_join` | The pure join/classification pass; attributes: join duration, unclassified count |
| `lens.tasks.detail` | Task detail fetch; attributes: blocker/children counts |
| `lens.tasks.blockers` | Lazy blocker-chain expansion fragment |
| `lens.tasks.graph` | Task graph page assembly; attributes: scope, node/edge counts, cache hit |
| `lens.tasks.findings` / `lens.tasks.findings_recent` | Findings timeline / drawer + warm-up |
| `lens.tasks.event` | Single SSE event handled (attribute `event.type`) |
| `lens.tasks.refresh` | Manual / polling-fallback refresh |
| `lens.tasks.metrics_recompute` | Debounced recompute (attribute `trigger=sse\|manual\|reconnect\|warmup`) |
| `lens.tasks.plan` / `.projects` / `.throughput` | Planning View computations |
| `lens.tasks.project_convention_conflict` | Metadata-vs-tag disagreement warning (§5B.1) |
| `lens.writes.<action>` | One span per write attempt (`complete`, `reopen`, `cancel`, `create`, `edge_upsert`); attributes: operator, result code, for `complete` the gate type and whether it was an override, and for `edge_upsert` whether the relation already existed (`already_exists`, no call made) |
| `lens.events.connect` | SSE connection lifecycle |
| `lens.knowledge.related` | Related-panel load inside a note render; attributes: fan-out, section state |
| ~~`lens.knowledge.note` / `.resolve` / `.search`~~ | **Superseded.** These three are recorded as ATTRIBUTES on the request's own server span (`lens.outcome`, `lens.mode`, `lens.result_count`, `lens.has_tag`, `lens.has_namespace`, `lens.candidate_count`) rather than as named spans — see the note below |
| `lens.graph.knowledge` / `lens.graph.centrality` | Knowledge graph assembly / centrality overlay |
| `lens.retrieve` | Cognitive search call |
| `lens.llm.*` | LLM calls (curation, synthesis) |
| `lens.feedback.write` | Feedback write |
| `lens.archive.serve` | Archive file serve (optional mount) |

> **Named spans vs. span attributes.** This table was written before the
> instrumentation existed, and three of its knowledge entries were superseded by
> what shipping it revealed. `/note/{id}`, `/knowledge` and `/knowledge/resolve`
> each do ONE unit of work, so a span named after the handler nests ~1:1 with
> the FastAPI server span while Tempo's metrics generator mints a Prometheus
> series per span name — paying storage and cardinality for no added
> resolution. (The same duplication was removed in #71 for the ASGI
> `http send` children.) Their information is recorded as attributes on the
> request's own span, where a trace reader is already looking.
>
> `lens.knowledge.related` is kept as a real span, because it is the case the
> rule is FOR: a phase within a handler, with its own backend calls and its own
> failure mode, that does not nest 1:1 with the request. "Which half of the
> note page was slow" is a question the server span alone cannot answer.
>
> The remaining `lens.tasks.*` and `lens.writes.*` entries are unbuilt and
> should be read as intent, not contract; apply the same test when they are
> built — a span earns its name by being separable from the request.

### Logging

- stdout only; structured JSON via `python-json-logger`; `LITHOS_LENS_LOG_LEVEL` controls verbosity
- Every write attempt additionally emits the structured audit line from §5C.6

### Health Endpoint

```
GET /health → {
  "status": "ok",
  "lithos": "ok" | "degraded" | "unreachable",
  "events": "live" | "reconnecting" | "disabled",
  "llm": "disabled" | "ok" | "error"
}
```

The `lithos` status derives from a cached `lithos_stats()` probe refreshed every 30 seconds; `events` reports the SSE subscription state; `llm` reports provider reachability when enabled.

---

## 16. API Reference

### 16.1 Lithos MCP API — Lens Usage

**Reads:**

| Tool | Key args used by Lens | Purpose |
|------|----------------------|---------|
| `lithos_task_list` | `status`, `tags`, `agent`, `since`, `resolved_since`, `with_claims`, `metadata_match` | Master open set (with inline claims); resolved windows |
| `lithos_task_get(task_id)` | — | Single-task fetch with explicit `task_not_found` envelope (detail pages, ghost nodes, pre-write checks) |
| `lithos_task_status(task_id)` | — | Full record **with active claims** (detail refresh on claim events) |
| `lithos_task_ready` | `limit`, `with_claims`, (`project`, `tags`) | The feasible frontier — Ready section; never re-derived in Lens |
| `lithos_task_blocked` | `limit`, (`project`, `tags`) | Blocked tasks with structured `blockers[]` (`kind`: `task` / `gate` / `blocker_unsatisfiable` / `cycle`) |
| `lithos_task_children(task_id)` | `recursive`, `include_closed` | Epic rollups; children tables; epic-scope node sets |
| `lithos_task_edge_list(task_id)` | `direction`, `types` | Edges touching a task: `{from_task_id, to_task_id, type, direction, metadata, created_by, created_at}`; graph assembly, gate waiters, provenance |
| `lithos_finding_list(task_id, since?)` | — | Findings timeline; findings-buffer refetch on `finding.posted` and in-progress warmup (§5.8.4). Response order is not promised — Lens sorts by `created_at`. **Requires `task_id`** — no reverse (`knowledge_id`) lookup exists (§6.7) |
| `lithos_stats()` | — | Health probe; summary signals |
| `lithos_agent_list` | `type`, `active_since` | Agent filter dropdown |
| `lithos_agent_info(id)` | — | Exact agent lookup for the operator-identity guard (§5C.5) — returns archived agents, which the list hides by default |
| `lithos_tags(prefix?)` | — | **Not consumed.** The project universe is derived from the loaded snapshot under both conventions (§5A.6) |
| `lithos_read` | `id` \| `path`, `max_length`, `agent_id` | Note pages; cheap title/metadata fetches (`max_length=1` still returns complete frontmatter metadata); wiki-link path probe. Response carries **no top-level `path`**; `links` entries are unresolved `{target, display}`. |
| `lithos_search(query)` | `mode="hybrid"`, `limit`, `tags`, `path_prefix` | `/knowledge` search; retrieve fallback. **Snippets contain raw markdown — render escaped** (§7.1) |
| `lithos_list` | `path_prefix`, `tags`, `since`, `limit`, `offset`, `title_contains` | Recently-updated lists; feed; wiki-link disambiguation |
| `lithos_related(id)` | `include`, `depth`, `namespace` | Related panel; knowledge ego-graphs |
| `lithos_retrieve(query)` | `limit`, `tags`, `path_prefix`, `namespace_filter`, `agent_id` — **never `task_id`** (§7.2) | Cognitive search |
| `lithos_edge_list` | `from_id`, `to_id`, `type`, `namespace` | Knowledge graph edges; conflict listing |
| `lithos_node_stats(node_id)` | — | Salience/retrieval stats panel; node sizing |

**Writes (curated set — §5C):**

| Tool | Key args | Lens action |
|------|----------|-------------|
| `lithos_task_complete(task_id, agent)` | `outcome?` | Used by Lens **only to complete gates** (the `/approve` route rejects non-gates, §5C.7; machine-owned gate types need the proceed-anyway confirmation, §5C.2); surfaces returned `unblocked[]` (task ids) |
| `lithos_task_cancel(task_id, agent)` | `reason?` *(event-only, not persisted)* | Consequence-aware cancel |
| `lithos_task_reopen(task_id, agent)` | — | Reopen; surfaces returned `reblocked[]` (task ids) |
| `lithos_task_create(title, agent)` | `description?`, `tags?`, `metadata?`, `task_type?`, `depends_on?`, `parent_task_id?` | Create task / epic / gate; Lens stamps `metadata.lens_request_id` for best-effort de-duplication (§5C.2) |
| `lithos_task_edge_upsert(from_task_id, to_task_id, type, agent)` | `metadata?` | Add dependency edge, sent without `metadata`; **emits no upstream event**; its delete counterpart `lithos_task_edge_delete` exists upstream (Lithos 0.6.0) but Lens does not call it (§5C.2) |
| `lithos_agent_register(id)` | `name?`, `type?` | Service-agent registration at boot (`type="web-ui"`); operator registration on first write (`type="human"`) |

**Later-milestone writes (Part C):**

| Tool | Purpose |
|------|---------|
| `lithos_note_update(id, agent, title?, tags?, status?, metadata?, expected_version?)` | Feedback tag patches (§10) — never round-trips the note body |
| `lithos_conflict_resolve(edge_id, resolution, resolver, winner_id?)` | Conflict resolution (§11); `winner_id` required for `superseded` |

#### 16.1.1 SSE event reference

Lens consumes the Lithos SSE stream at `${LITHOS_LENS_LITHOS_URL}${LITHOS_LENS_SSE_EVENTS_PATH}` with a server-side `types=` filter, and replays via `Last-Event-ID` on reconnect (bounded by Lithos's in-memory ring buffer — hence the full-refresh backstop, §5.8.3).

| Event | Payload | Consumer / gotchas |
|-------|---------|--------------------|
| `task.created` | `task_id`, `title` | Insert skeleton row; reconcile on debounced refresh |
| `task.claimed` / `task.released` | `task_id`, `agent`, `aspect` | Claim chips; In-progress membership |
| `task.completed` | `task_id`, `agent`, `outcome`, `cited_nodes`, `misleading_nodes`, `receipt_id` | Section moves; **`cited_nodes` / `misleading_nodes` / `receipt_id` arrive as JSON-encoded strings** (e.g. `"[\"node-1\"]"`, `"null"`) — decode defensively; `outcome` is a plain string or null |
| `task.cancelled` | `task_id`, `agent`, `reason` | Section moves; **`reason` exists only here — it is not persisted** and will not survive a reload |
| `task.updated` | `task_id` **only** | Always `requires_refresh=true` — the payload cannot drive a UI patch |
| `task.reopened` | `task_id`, `agent`, `prior_status`, `prior_outcome` | Moves rows back out of Completed/Cancelled; `reopened` marker |
| `finding.posted` | `finding_id`, `task_id`, `agent` | Rolling buffer; latest-finding line; open-timeline refresh. **No `knowledge_id`** — gates §6.7 |
| `agent.registered` | `agent_id`, `name` | System-scoped (§5.8.2): forwarded with `task_id=""`, `requires_refresh=false`; refreshes agent dropdown data only |
| `note.created` / `note.updated` / `note.deleted` | `id`, `title`, `path` (tool paths); **watcher-emitted events may carry only `path`, no `id`** | Knowledge graph/search freshness; debounced-refetch fallback for id-less events |
| `note.renamed` | `id`, `src_path`, `dest_path` | Knowledge freshness |
| `edge.upserted` | `edge_id`, `from_id`, `to_id`, `type`, (`namespace` \| `conflict_state`) | **Knowledge-graph event only** — note UUIDs, not task ids. There is **no task-edge event**; do not route this to task surfaces |

Additional payload notes: task events carry empty `tags`, so upstream `?tags=` filtering cannot scope task streams by project — project scoping is client-side in Lens.

**Synthetic internal events (`lens.*` — reserved namespace, never sent upstream):**

| Event | Emitted when |
|-------|--------------|
| `lens.refresh` | On every SSE reconnect, as the correctness backstop |

### 16.2 Lens Internal HTTP Endpoints

| Endpoint | Purpose |
|----------|---------|
| `GET /` | Default view (`ui.default_view`, defaults to `tasks`) |
| `GET /tasks` | Operator View dashboard (`?selected=` opens the side panel; `?epic=` scopes) |
| `GET /tasks/{task_id}` | Full-page task detail |
| `GET /tasks/{task_id}/findings` | Findings timeline fragment |
| `GET /tasks/{task_id}/blockers` | Lazy blocker-chain expansion fragment |
| `GET /tasks/findings/recent` | Recent-findings drawer fragment |
| `GET /tasks/graph` | Task dependency graph page (`?project=` \| `?epic=`) |
| `GET /tasks/plan` (+ `/projects`, `/throughput` fragments) | Planning View |
| `GET /tasks/events` | SSE re-broadcast to browser tabs |
| `GET/POST /operator`, `POST /tasks/{task_id}/approve` (gate-only; + `GET …/approve` proceed-anyway confirm) \| `/reopen` \| `/cancel` (+ `GET …/cancel` confirm), `GET/POST /tasks/new`, `GET /tasks/{task_id}/edges/new`, `POST /tasks/{task_id}/edges` | Curated writes (§5C.7) |
| `GET /note/{id}` | Note View (§6) |
| `GET /knowledge` | Search / your-notes-and-intake landing (`?q=`, `?tag=`, `?namespace=`, `?section=`) |
| `GET /knowledge/resolve` | Wiki-link resolver (`?target=`, `?from=`) |
| `GET /knowledge/graph` | Knowledge graph (`?focus=` for ego mode) |
| `POST /note/{note_id}/feedback` | Feedback write (§10.3; through the §5C write funnel) |
| `POST /api/conflict/resolve` | Conflict resolution (§11; write-gated) |
| `POST /api/tasks/findings/curate` | LLM findings curation (`llm.enabled` only) |
| `GET /settings` | Read-only settings view |
| `GET /archive/{path}` | Stream archived files (optional mount only) |
| `GET /health` | Health probe |

---

## Appendix A — Key Dependencies

| Package | Purpose |
|---------|---------|
| `fastapi` / `uvicorn` | Web framework / ASGI server |
| `httpx` + `httpx-sse` (or equivalent) | Lithos MCP transport and SSE event consumption |
| `jinja2` | HTML templating |
| `pydantic` | Request/response validation |
| `markdown-it-py` | Server-side markdown rendering, safe-by-default (§6.2) |
| `python-json-logger` | Structured JSON logging |
| `opentelemetry-*` (api, sdk, otlp-proto-http exporter, fastapi/httpx/logging instrumentation) | OTEL. **Required**, not an extra — see §15 |
| `litellm` | Provider-agnostic LLM calls (optional extra: `uv sync --extra llm`) |
| Cytoscape.js *(vendored static asset)* | Graph visualisation (task DAG, knowledge graph, mini-graphs); client-side centrality |
| HTMX + SSE extension *(vendored static assets)* | Dynamic HTML; live tile/row updates |
| App CSS *(vendored)* | Styling without a build step or CDN dependency |

> [!note] Module layout
> The authoritative module/package layout lives in [`docs/SPECIFICATION.md`](./SPECIFICATION.md) and is enforced by the `docs/architecture.toml` guardrail tests; this document intentionally does not duplicate it.

> [!note] Frontend asset recommendation
> For a local-first operational tool, production builds serve pinned, vendored JS/CSS from `static/` rather than CDNs — usable offline, no third-party runtime dependency, reproducible upgrades. Tailwind's CDN mode is prototype-only; use explicit app CSS or a checked-in precompiled bundle.
