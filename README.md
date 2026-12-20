# Lithos Lens

Visual browser for Lithos.

Lithos Lens is a local FastAPI web UI over Lithos: the tasks agents are
working on, the dependency graph between them, the findings they post, and the
knowledge notes and typed edges Lithos holds. It updates live from Lithos's
event stream. The current implementation has:

- **Tasks** (`/tasks`): an operational dashboard grouped into needs-attention,
  gates, in progress, ready, blocked and recently resolved sections, with epic
  and project strips, filters held in the URL, claim enrichment, and live
  updates re-broadcast to browser tabs without a full-page reload.
- **Graph** (`/tasks/graph`): one project's or epic's blocking structure as a
  canvas and as text (layers, cycles, ghosts, longest blocking chain), plus a
  nearby mini-graph on every task detail page.
- **Task detail** (`/tasks/{id}`): description, dependencies, provenance,
  metadata, claims and the finding timeline.
- **Knowledge** (`/knowledge`, `/knowledge/tags`, `/note/{id}`): search with
  namespace facets, the tag index, and rendered note pages.
- **Knowledge graph** (`/knowledge/graph`): typed edges between notes by
  namespace or edge type, with node and edge panels, expansion, and a
  full-page canvas.
- **Curated write actions**, offered only once an operator identity is chosen
  on `/operator`: create a task/epic/gate, cancel, reopen, add a dependency
  edge, and complete a gate by hand. Each shows its consequences on a
  confirmation page before anything is written and ends with a receipt. Lens
  has no authentication; it is built for one operator on a trusted network.
- **Relevance feedback** on notes Influx ingested, also as the operator: 👍 /
  👎 per profile on the Knowledge page's Recent intake rows, and 👎 on the
  note page and the knowledge graph's node panel. One click writes one tag on
  the note (`influx:accepted:<profile>` or `influx:rejected:<profile>`), with
  no confirmation page, and ends with a receipt.

Everything else is read-only, and reading never changes Lithos state. The
user-facing walkthrough with screenshots is
[docs/user-manual/manual.md](docs/user-manual/manual.md).

## Getting Started

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

## Usage

Drop a `lithos-lens.toml` in the cwd (or point `LITHOS_LENS_CONFIG` at one —
see [lithos-lens.example.toml](lithos-lens.example.toml) for a complete
template) and then:

```bash
uv run lithos-lens
# serves Lithos Lens on http://0.0.0.0:8000

python -m lithos_lens
# same entry point
```

The Tasks dashboard is available at `/tasks` and is also the current root view.
It reads from Lithos using `lithos_task_list`, `lithos_task_ready`,
`lithos_task_blocked`, `lithos_task_children`, `lithos_task_status`,
`lithos_finding_list`, `lithos_read`, `lithos_stats`, and
`lithos_agent_list`. Open epics roll up into a progress strip above the
sections; clicking a chip (`?epic=<id>`) scopes the whole board to that epic's
descendants. Writes go through the curated actions only (see above); Lens never
claims tasks and never writes on its own initiative. Browser tabs receive
normalized live events from `/tasks/events`; Lens itself holds the single
server-side subscription to Lithos `/events`.

## Configuration

Lithos Lens reads a TOML file (`lithos-lens.toml`) at startup. The annotated
example lives in [lithos-lens.example.toml](lithos-lens.example.toml).

### Example

```toml
[lithos-lens]
environment = "dev"
greeting = "Hello"

[lithos-lens.storage]
data_dir = "~/.lithos-lens/data"

[lithos-lens.logging]
level = "info"

[lithos-lens.lithos]
url = "http://localhost:8765"
mcp_sse_path = "/sse"
sse_events_path = "/events"
agent_id = "lithos-lens"
```

### Config fields

#### `[lithos-lens]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `environment` | string | No | `"dev"` | Human label surfaced in output and suitable for logging/telemetry. |
| `greeting` | string | No | `"Hello"` | Legacy scaffold field retained for config compatibility. |

#### `[lithos-lens.storage]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `data_dir` | string (path) | No | `~/.lithos-lens/data` | Root directory for application data. |

#### `[lithos-lens.logging]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `level` | enum | No | `"info"` | Log level. Valid values: `debug`, `info`, `warning`, `error`. |

#### `[lithos-lens.lithos]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `url` | string | No | `http://localhost:8765` | Base URL for Lithos HTTP health and MCP/SSE endpoints. |
| `mcp_sse_path` | string | No | `/sse` | Lithos MCP-over-SSE endpoint path used for tool calls such as startup registration. |
| `sse_events_path` | string | No | `/events` | Lithos event stream path used by later Tasks SSE milestones. |
| `agent_id` | string | No | `lithos-lens` | Agent ID used when Lens registers with Lithos. |

#### `[lithos-lens.tasks]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `auto_refresh_interval_s` | integer | No | `120` | Polling fallback interval used when live events are unavailable. |
| `frontier_limit` | integer | No | `500` | Cap pushed to the Lithos ready/blocked frontier reads; rows past it show as Not classified with the truncation banner. |
| `visible_cap` | integer | No | `50` | **Deprecated** (unused since the graph-native dashboard); configuring it logs a one-time warning. |
| `default_time_range_days` | integer | No | `30` | Resolved-at window for completed/cancelled task context. Bounded by a hard 365-day ceiling: a larger value is rejected at load, and a longer `?since=` request is clamped to it (those two reads have no row limit). |
| `default_status_groups` | string array | No | `["open", "completed", "cancelled"]` | Status groups visible by default and their display order. |
| `project_convention` | string | No | `both` | **Deprecated** (parsed and ignored); `?project=` matches a task under either convention — `metadata.project` or `project:<slug>` — whatever this says. Configuring it logs a one-time warning; a value naming no convention is still rejected. |
| `project_tag_key` | string | No | `project` | Tag key reserved for the tag convention; must not contain `:`. |

#### `[lithos-lens.graph]`

Task dependency graph pages (REQUIREMENTS §5.7). There is no bulk graph fetch
upstream, so a page assembles its edges with one `lithos_task_edge_list` call
per node, shared through a per-task cache.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `cache_ttl_s` | integer | No | `30` | TTL of the per-task edge cache. Task events evict a single entry and a reconnect refresh flushes all of them; this bounds how stale an edge another agent added may be, since edge writes emit no event. |
| `max_tasks` | integer | No | `300` | Page-scope size guard, ghosts included (1-2000). A larger scope is refused with its count instead of rendered unreadably. |
| `fetch_concurrency` | integer | No | `16` | How many of a scope's edge/status reads may be in flight at once (1-64). |
| `mini_graph_max_nodes` | integer | No | `40` | Cap on the task-detail mini-graph, the focal task included. |

#### `[lithos-lens.events]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | boolean | No | `true` | Enables the shared Lithos event subscriber skeleton. |
| `reconnect_backoff_ms` | integer array | No | `[500, 1000, 2000, 5000, 10000]` | Reconnect schedule for later SSE implementation. |

#### `[lithos-lens.llm]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | boolean | No | `false` | Enables optional LiteLLM-backed features. |
| `provider` | string | No | `""` | Human-readable LiteLLM provider prefix metadata. |
| `model` | string | No | `""` | LiteLLM model string. |
| `api_key` | string | No | `""` | Provider API key, when required. |
| `base_url` | string | No | `""` | Optional LiteLLM API base URL. |
| `extra_headers_json` | string | No | `""` | Optional provider-specific headers as a JSON object string. |
| `max_tokens` | integer | No | `2048` | Default LLM output budget. |

#### `[lithos-lens.telemetry]`

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | boolean | No | `true` | Governs **export**, not whether instrumentation exists — the OpenTelemetry packages are required dependencies. With no endpoint and no console fallback, spans are still created (so `trace_id` reaches the log) and nothing leaves the process. Set `false` to install no providers at all. |
| `endpoint` | string | No | `""` | Base OTLP/HTTP collector URL, e.g. `http://localhost:4318`; the `/v1/traces`, `/v1/metrics` and `/v1/logs` paths are derived. Empty falls back to the standard `OTEL_EXPORTER_OTLP_ENDPOINT`. |
| `console_fallback` | boolean | No | `false` | Export spans and metrics to stdout when no endpoint is configured. |
| `service_name` | string | No | `lithos-lens` | `service.name` resource attribute; what the shared Grafana dashboards key on. |
| `export_interval_ms` | integer | No | `30000` | Metric export interval. |

### Environment variable overrides

Loaded via `python-dotenv` at startup. **Precedence: env var → config file → built-in default.**

| Env var | Overrides | Notes |
|---------|-----------|-------|
| `LITHOS_LENS_CONFIG` | — | Path to `lithos-lens.toml`. Default search order below. |
| `LITHOS_LENS_ENVIRONMENT` | `lithos-lens.environment` | Handy for CI/container deployments. |
| `LITHOS_LENS_DATA_DIR` | `lithos-lens.storage.data_dir` | Handy for CI/container deployments. |
| `LITHOS_LENS_LOG_LEVEL` | `lithos-lens.logging.level` | Must be one of the enum values above. |
| `LITHOS_LENS_LITHOS_URL` | `lithos-lens.lithos.url` | Base Lithos URL. |
| `LITHOS_LENS_MCP_SSE_PATH` | `lithos-lens.lithos.mcp_sse_path` | MCP-over-SSE path. |
| `LITHOS_LENS_SSE_EVENTS_PATH` | `lithos-lens.lithos.sse_events_path` | Event stream path. |
| `LITHOS_LENS_AGENT_ID` | `lithos-lens.lithos.agent_id` | Startup registration agent ID. |
| `LITHOS_LENS_TASKS_VISIBLE_CAP` | `lithos-lens.tasks.visible_cap` | Must be a positive integer. **Deprecated** with `visible_cap`. |
| `LITHOS_LENS_TASKS_FRONTIER_LIMIT` | `lithos-lens.tasks.frontier_limit` | Must be a positive integer. |
| `LITHOS_LENS_TASKS_GATE_WAITING_ATTENTION_HOURS` | `lithos-lens.tasks.gate_waiting_attention_hours` | Integer 1-8760 (same bounds as the TOML key). Needs-attention rule 3. |
| `LITHOS_LENS_TASKS_CLAIM_EXPIRING_SOON_MINUTES` | `lithos-lens.tasks.claim_expiring_soon_minutes` | Integer 1-10080 (same bounds as the TOML key). Needs-attention rule 4. |
| `LITHOS_LENS_TASKS_STALE_OPEN_AGE_DAYS` | `lithos-lens.tasks.stale_open_age_days` | Integer 1-3650 (same bounds as the TOML key). Needs-attention rule 5. |
| `LITHOS_LENS_TASKS_DESCRIPTION_PREVIEW_CHARS` | `lithos-lens.tasks.description_preview_chars` | Integer >= 0 (same bound as the TOML key). How much of a description a board row shows before `see more`; `0` never truncates. |
| `LITHOS_LENS_TASKS_EPIC_CACHE_TTL_S` | `lithos-lens.tasks.epic_cache_ttl_s` | Integer >= 0 (same bound as the TOML key). Seconds the epic strip may reuse an epic's subtree; task events evict sooner. `0` turns the cache off. |
| `LITHOS_LENS_TASKS_UNCLAIMED_READY_AGE_MINUTES` | `lithos-lens.tasks.unclaimed_ready_age_minutes` | Integer 1-10080 (same bounds as the TOML key). Needs-attention rule 6. |
| `LITHOS_LENS_TASKS_PROJECT_CONVENTION` | `lithos-lens.tasks.project_convention` | Must be `metadata`, `tag` or `both` (same set as the TOML key). **Deprecated** with `project_convention`: parsed onto the effective config and reported, read by nothing. |
| `LITHOS_LENS_TASKS_AGENT_INACTIVE_DAYS` | `lithos-lens.tasks.agent_inactive_days` | Integer 1-3650 (same bounds as the TOML key). How long an agent may be idle before the Agent picker stops offering it by default (`?all_agents=1` shows them all). |
| `LITHOS_LENS_TASKS_DISPATCH_TRIGGER_TAG_PREFIXES` | `lithos-lens.tasks.dispatch_trigger_tag_prefixes` | Comma-separated tag prefixes, no blank entries. Scopes Needs-attention rule 6 to work a fleet dispatches on. Set it to the empty string for the empty list (the TOML `[]` opt-out: rule 6 judges every ready task). |
| `LITHOS_LENS_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP` | `lithos-lens.knowledge.related_title_fanout_cap` | Integer 1-100 (same bounds as the TOML key). |
| `LITHOS_LENS_KNOWLEDGE_INTAKE_PATH_PREFIXES` | `lithos-lens.knowledge.intake_path_prefixes` | Comma-separated path prefixes, no blank entries. A note under one is intake on the `/knowledge` landing (as is one tagged `ingested-by:*`). Set it to the empty string for the empty list (only the tag marks intake). |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S` | `lithos-lens.knowledge.graph_edge_table_ttl_s` | Integer 1-3600 (same bounds as the TOML key). Staleness bound on the knowledge graph's edge-table snapshot. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES` | `lithos-lens.knowledge.graph_edge_table_max_edges` | Integer 1-500000 (same bounds as the TOML key). An edge table over it is not held; only `type=`/`namespace=`-filtered reads are served. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES` | `lithos-lens.knowledge.graph_focus_max_nodes` | Integer 1-2000 (same bounds as the TOML key). A focus graph with more nodes is refused, naming the depth or weight filter that would bring it under. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_DEFAULT_DEPTH` | `lithos-lens.knowledge.graph_default_depth` | Integer 1-2 (same bounds as the TOML key). Hops of typed edges a focus graph opens at. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S` | `lithos-lens.knowledge.graph_note_facts_ttl_s` | Integer 1-86400 (same bounds as the TOML key). Seconds a graph node's note facts are served before the next draw re-reads them. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP` | `lithos-lens.knowledge.graph_title_fanout_cap` | Integer 1-2000 (same bounds as the TOML key). `lithos_read` calls one graph render may spend on node facts; nodes past it are labelled by id. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_GLOBAL_MAX_NODES` | `lithos-lens.knowledge.graph_global_max_nodes` | Integer 1-2000 (same bounds as the TOML key). A `type=`/`namespace=` graph with more notes is refused, naming the weight filter that would bring it under. |
| `LITHOS_LENS_KNOWLEDGE_GRAPH_MIN_WEIGHT_DEFAULT` | `lithos-lens.knowledge.graph_min_weight_default` | Number 0.0-1.0 (same bounds as the TOML key). Typed edges below it are hidden unless `min_weight=` says otherwise; the page counts them. |
| `LITHOS_LENS_GRAPH_CACHE_TTL_S` | `lithos-lens.graph.cache_ttl_s` | Must be a positive integer. Staleness bound on the per-task edge cache. |
| `LITHOS_LENS_GRAPH_MAX_TASKS` | `lithos-lens.graph.max_tasks` | Integer 1-2000 (same bounds as the TOML key). Ghosts count toward it. |
| `LITHOS_LENS_GRAPH_FETCH_CONCURRENCY` | `lithos-lens.graph.fetch_concurrency` | Integer 1-64 (same bounds as the TOML key). |
| `LITHOS_LENS_GRAPH_MINI_GRAPH_MAX_NODES` | `lithos-lens.graph.mini_graph_max_nodes` | Must be a positive integer. |
| `LITHOS_LENS_WRITES_DEFAULT_OPERATOR` | `lithos-lens.writes.default_operator` | Operator identity used when a browser has no `lens_operator` cookie (§5C.5). Lowercase slug, `^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$` (Lithos's agent id rule, at most 63 characters) — validated exactly like the cookie, so a typo fails the load. Unset it for no default. |
| `LITHOS_LENS_WRITES_CONFIRM_CANCEL` | `lithos-lens.writes.confirm_cancel` | Boolean. Keeps the consequence confirm page in front of a cancel. |
| `LITHOS_LENS_LLM_ENABLED` | `lithos-lens.llm.enabled` | Boolean. |
| `LITHOS_LENS_LLM_MODEL` | `lithos-lens.llm.model` | LiteLLM model string. |
| `LITHOS_LENS_LLM_PROVIDER` | `lithos-lens.llm.provider` | Optional provider label. |
| `LITHOS_LENS_LLM_API_KEY` | `lithos-lens.llm.api_key` | Provider-dependent. |
| `LITHOS_LENS_LLM_BASE_URL` | `lithos-lens.llm.base_url` | Optional API base URL. |
| `LITHOS_LENS_LLM_EXTRA_HEADERS_JSON` | `lithos-lens.llm.extra_headers_json` | Optional JSON object string. |
| `LITHOS_LENS_LLM_MAX_TOKENS` | `lithos-lens.llm.max_tokens` | Must be a positive integer. |
| `LITHOS_LENS_OTEL_ENABLED` | `lithos-lens.telemetry.enabled` | Boolean. On by default; set false to install no providers at all. |
| `LITHOS_LENS_OTEL_ENDPOINT` | `lithos-lens.telemetry.endpoint` | Base OTLP/HTTP collector URL, e.g. `http://localhost:4318`. The standard `OTEL_EXPORTER_OTLP_ENDPOINT` is used when this and the config key are both unset. |

### Config file discovery order

When `LITHOS_LENS_CONFIG` is not set, Lithos Lens looks for `lithos-lens.toml`
in this order:

1. `./lithos-lens.toml` (current working directory)
2. `~/.lithos-lens/lithos-lens.toml` (user home)
3. `/etc/lithos-lens/lithos-lens.toml` (system-wide)

First file found wins. Error if none found.

### Validation rules

- `environment` and `greeting` must be strings
- `data_dir` must be a string path (`~` is expanded)
- `logging.level` must be one of `debug`, `info`, `warning`, `error`
- Boolean fields accept TOML booleans in config and common boolean strings in env overrides
- Integer fields such as `tasks.frontier_limit` and `llm.max_tokens` must be positive
- `tasks.default_status_groups` must contain one or more of `open`, `completed`, `cancelled`
- `LITHOS_LENS_LOG_LEVEL`, if set, must be one of the log-level values above

## Docker

### Build the image

```bash
make docker-build
```

### Multi-environment stacks

Lithos Lens ships with per-environment Docker stacks driven by `.env.<env>`
files. Two environments are supported out of the box: `dev` and `prod`. Each
stack runs with its own Docker Compose project name, container name, and
data path, so they can coexist on the same host.

Set up an environment file:

```bash
cp docker/.env.example docker/.env.dev
# edit docker/.env.dev as needed
```

Manage the stack with `docker/run.sh`:

```bash
./docker/run.sh dev up        # build and start (detached)
./docker/run.sh dev logs      # follow logs
./docker/run.sh dev status    # show running containers
./docker/run.sh dev restart   # down + up
./docker/run.sh dev down      # stop and remove

./docker/run.sh prod up       # same, for prod
```

Or via Make:

```bash
make docker-up-dev
make docker-down-dev
make docker-up-prod
make docker-down-prod
```

`LITHOS_LENS_ENVIRONMENT` is passed into the container so application code
can read it (e.g. for logging or telemetry labels). `LITHOS_LENS_HOST_PORT`
publishes the web UI port and defaults to `8000`, so the default stack is
available at `http://localhost:8000`.

The Compose stack also maps `host.docker.internal` to the Linux host gateway.
Use that hostname in `lithos-lens.toml` when Lens runs in Docker and Lithos is
published on the host, for example `url = "http://host.docker.internal:8765"`.

`.env.example` is committed; `.env.dev` and `.env.prod` are gitignored.

## Development

Format, lint, type-check, and test:

```bash
make fmt        # auto-format
make lint       # lint + format check
make typecheck  # pyright
make test       # pytest
make check      # all of the above
```

Regenerate the architecture docs (component diagram, domain model, and
per-component pages under [docs/generated/](docs/generated/README.md)) after
changing code or models:

```bash
make diagrams   # = pytest tests/guardrail/ -q; commit the result
```

`make test` runs the guardrail tests too, so a normal test run also rewrites
`docs/generated/`. CI's `diagrams` job fails if the committed views drift from the
code, and on a pull request it measures the base and the head and posts the
architecture quality review (`make metrics-diff CHECK=1` locally). The metrics
snapshot is measured, never committed: `make diagrams` writes it to the
git-ignored `.guardrail/`. See `docs/architecture.toml` (the model) and `tests/guardrail/AGENTS.md`
(the generator contracts).

## Roadmap and Tracking

The milestone sequence and status live in [docs/ROADMAP.md](docs/ROADMAP.md);
shipped behavior is described in [docs/SPECIFICATION.md](docs/SPECIFICATION.md).
Execution work for in-flight milestones is tracked as Lithos tasks — see
[docs/agents/issue-tracker.md](docs/agents/issue-tracker.md).
