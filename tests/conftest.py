"""Shared pytest fixtures and helpers."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from textwrap import dedent
from typing import Any
from urllib.parse import urlsplit

import pytest
from dotenv import load_dotenv as _real_load_dotenv
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from lithos_lens import note_writes, task_writes
from lithos_lens.config import load_config
from lithos_lens.telemetry import setup_telemetry, shutdown_telemetry

CONTRACTS_DIR = Path(__file__).resolve().parent / "contracts"

#: Why a read-path double refuses a write; see :class:`ReadOnlyWriteSurface`.
_READ_ONLY_DOUBLE = (
    "this double serves read surfaces only — use FakeLithosClient for a write"
)


def load_contract(tool: str) -> dict[str, Any]:
    """Load a vendored Lithos tool contract (tests/contracts/<tool>.json).

    The contracts are the authoritative payload shapes for every Lithos tool
    the client calls — see tests/contracts/README.md and issue #31. Tests that
    need a canonical payload must load it from here, never restate it inline.
    """
    payload = json.loads((CONTRACTS_DIR / f"{tool}.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


#: The live Lithos the contract suite's real leg dials, set by
#: ``make contracts-verify`` (staging by default). A dedicated name on purpose:
#: a generic ``LITHOS_URL`` left in a shell, pointing at production say, must
#: not turn an ordinary test run into a registration and writes against it.
CONTRACT_URL_ENV = "LITHOS_CONTRACT_URL"

#: Production Lithos as this host reaches it: ``docker/run.sh prod`` publishes
#: port 8765 (staging is 8766). Refused whatever the environment says.
PRODUCTION_LITHOS_ENDPOINTS = frozenset(
    (host, 8765)
    for host in (
        "localhost",
        "127.0.0.1",
        "0.0.0.0",
        "::1",
        "host.docker.internal",
        "lithos",
    )
)


def live_contract_url() -> str:
    """The server the live contract tests may dial, or ``""`` to skip them.

    Read from :data:`CONTRACT_URL_ENV` only, and checked before any client is
    built: a production endpoint fails the run rather than being dialled,
    because the real leg registers a test agent and sends refused writes.
    """
    url = os.environ.get(CONTRACT_URL_ENV, "").strip()
    if url and is_production_lithos(url):
        pytest.fail(
            f"{CONTRACT_URL_ENV}={url} is production Lithos. The contract suite "
            "registers a test agent and sends writes, so it runs against "
            "staging: `make contracts-verify`, or another port.",
            pytrace=False,
        )
    return url


def is_production_lithos(url: str) -> bool:
    """Whether ``url`` names production Lithos on this host."""
    parts = urlsplit(url)
    default_port = {"http": 80, "https": 443}.get(parts.scheme, 0)
    host = (parts.hostname or "").lower()
    return (host, parts.port or default_port) in PRODUCTION_LITHOS_ENDPOINTS


#: The env overrides read with NO default, so that absent and present-empty
#: stay distinguishable: ``FOO=`` is a written value for each — the documented
#: empty list for the two prefix lists, a value naming no convention (and so a
#: config error) for the deprecated posture knob (§4.4). Every other override is
#: truthiness-gated and is neutralised below by being set empty; these cannot be.
PRESENT_EMPTY_ENV_KNOBS = (
    "LITHOS_LENS_TASKS_PROJECT_CONVENTION",
    "LITHOS_LENS_TASKS_DISPATCH_TRIGGER_TAG_PREFIXES",
    "LITHOS_LENS_KNOWLEDGE_INTAKE_PATH_PREFIXES",
)


@pytest.fixture(autouse=True)
def _no_ambient_present_empty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete :data:`PRESENT_EMPTY_ENV_KNOBS` for the whole suite.

    Autouse rather than folded into ``lithos_lens_config_env``, because the
    exposure is not limited to tests that take that fixture: every test that
    calls ``load_config`` on a config file of its own is equally at the mercy
    of the invoking shell. Blanking these would not isolate them — for
    these, blank IS a value — so they are removed. A test that wants one sets
    it itself, and its own ``setenv`` runs after this. The other way a value
    arrives uninvited — a developer ``.env``, read by ``load_dotenv`` on every
    load, after this fixture — is closed by :func:`dotenv_file`.
    """
    for name in PRESENT_EMPTY_ENV_KNOBS:
        monkeypatch.delenv(name, raising=False)


#: The curated-write knobs (§5C). Removed for the whole suite, like the two
#: above, because tests that load a config file of their OWN — the [writes]
#: file-value test, the shipped-example test, every operator route test — do
#: not take ``lithos_lens_config_env``, and a deployment or developer shell
#: exporting ``LITHOS_LENS_WRITES_DEFAULT_OPERATOR`` would otherwise beat the
#: file value under test. A test that wants one sets it after this has run.
WRITES_ENV_KNOBS = (
    "LITHOS_LENS_WRITES_DEFAULT_OPERATOR",
    "LITHOS_LENS_WRITES_CONFIRM_CANCEL",
)


@pytest.fixture(autouse=True)
def _no_ambient_writes_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in WRITES_ENV_KNOBS:
        monkeypatch.delenv(name, raising=False)


#: The epic-cache TTL (f7b86374), removed for the whole suite for the same
#: reason: the default-TTL config test loads a file of its own, and the route
#: test that counts subtree reads assumes the shipped cache. A shell exporting
#: ``LITHOS_LENS_TASKS_EPIC_CACHE_TTL_S=0`` would fail both.
@pytest.fixture(autouse=True)
def _no_ambient_epic_cache_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LITHOS_LENS_TASKS_EPIC_CACHE_TTL_S", raising=False)


@pytest.fixture(autouse=True)
def dotenv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Make dotenv an INPUT of the test: the loader reads this path, nothing else.

    Clearing the environment above is not enough on its own. Every
    ``load_config`` (and ``find_config_path``) calls ``load_dotenv``, which
    with no argument searches UPWARDS from ``src/lithos_lens/config.py`` and so
    finds a developer's ``/workspace/.env``. Anything written there lands in
    ``os.environ`` AFTER this module's isolation has run, and an env override
    beats the TOML the test just wrote — one stray local line would silently
    retune the whole suite (a posture matrix exercising one value three times,
    default-config assertions failing, an invalid local value breaking every
    config test).

    So the search is replaced by a per-test file. It does not exist by default
    — ``load_dotenv`` on a missing path is a no-op — and a test that wants to
    exercise the dotenv route writes it. ``load_dotenv`` mutates ``os.environ``
    directly, behind ``monkeypatch``'s back, so the environment is snapshotted
    and restored rather than left for the next test to inherit.
    """
    dotenv_path = tmp_path / "harness.env"

    def _controlled_load_dotenv() -> bool:
        """Stand in for ``dotenv.load_dotenv``, which the loader calls bare."""
        return _real_load_dotenv(dotenv_path)

    monkeypatch.setattr("lithos_lens.config.load_dotenv", _controlled_load_dotenv)
    before = dict(os.environ)
    yield dotenv_path
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def lithos_lens_config_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a minimal lithos-lens.toml and point ``LITHOS_LENS_CONFIG`` at it.

    Env-var overrides from the invoking shell are cleared. They are neutralised
    by being set EMPTY, which every truthiness-gated override reads as
    "unset"; the ones that read absent and present-empty apart are handled
    suite-wide by :func:`_no_ambient_present_empty_env`, and ``load_dotenv``'s
    search for a developer ``.env`` by :func:`dotenv_file`.
    """
    data_dir = tmp_path / "data"
    config_path = tmp_path / "lithos-lens.toml"
    config_path.write_text(
        dedent(
            f"""
            [lithos-lens]
            environment = "test"
            greeting = "Hello"

            [lithos-lens.storage]
            data_dir = "{data_dir}"

            [lithos-lens.logging]
            level = "info"

            [lithos-lens.lithos]
            url = "http://lithos.test"
            mcp_sse_path = "/sse"
            sse_events_path = "/events"
            agent_id = "lithos-lens-test"
            """
        )
    )
    monkeypatch.setenv("LITHOS_LENS_CONFIG", str(config_path))
    monkeypatch.setenv("LITHOS_LENS_ENVIRONMENT", "")
    monkeypatch.setenv("LITHOS_LENS_DATA_DIR", "")
    monkeypatch.setenv("LITHOS_LENS_LOG_LEVEL", "")
    monkeypatch.setenv("LITHOS_LENS_LITHOS_URL", "")
    monkeypatch.setenv("LITHOS_LENS_MCP_SSE_PATH", "")
    monkeypatch.setenv("LITHOS_LENS_AGENT_ID", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_VISIBLE_CAP", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_FRONTIER_LIMIT", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_GATE_WAITING_ATTENTION_HOURS", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_CLAIM_EXPIRING_SOON_MINUTES", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_STALE_OPEN_AGE_DAYS", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_UNCLAIMED_READY_AGE_MINUTES", "")
    monkeypatch.setenv("LITHOS_LENS_TASKS_AGENT_INACTIVE_DAYS", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_RELATED_TITLE_FANOUT_CAP", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_TTL_S", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_EDGE_TABLE_MAX_EDGES", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_FOCUS_MAX_NODES", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_DEFAULT_DEPTH", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_NOTE_FACTS_TTL_S", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_TITLE_FANOUT_CAP", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_GLOBAL_MAX_NODES", "")
    monkeypatch.setenv("LITHOS_LENS_KNOWLEDGE_GRAPH_MIN_WEIGHT_DEFAULT", "")
    monkeypatch.setenv("LITHOS_LENS_GRAPH_CACHE_TTL_S", "")
    monkeypatch.setenv("LITHOS_LENS_GRAPH_MAX_TASKS", "")
    monkeypatch.setenv("LITHOS_LENS_GRAPH_FETCH_CONCURRENCY", "")
    monkeypatch.setenv("LITHOS_LENS_GRAPH_MINI_GRAPH_MAX_NODES", "")
    monkeypatch.setenv("LITHOS_LENS_WRITES_DEFAULT_OPERATOR", "")
    monkeypatch.setenv("LITHOS_LENS_WRITES_CONFIRM_CANCEL", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_ENABLED", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_MODEL", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_PROVIDER", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_API_KEY", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_BASE_URL", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_EXTRA_HEADERS_JSON", "")
    monkeypatch.setenv("LITHOS_LENS_LLM_MAX_TOKENS", "")
    monkeypatch.setenv("LITHOS_LENS_OTEL_ENABLED", "")
    # Every OTLP endpoint `setup_telemetry` consults, Lens's own and the
    # standard OTEL ones. Not merely tidiness: telemetry is ON by default now,
    # so a developer or CI runner with OTEL_EXPORTER_OTLP_ENDPOINT exported
    # would turn nominally-hermetic tests into a live exporter and ship test
    # spans, metrics and LOG RECORDS to whatever collector that names. The
    # signal-specific variables take precedence over the base one, so clearing
    # only the base would leave the hole open.
    monkeypatch.setenv("LITHOS_LENS_OTEL_ENDPOINT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "")
    return config_path


# ── telemetry fixtures, shared by every suite that asserts on OTEL ──


def _release_otel_provider_latches() -> None:
    """Let a later `set_*_provider` take effect. Test-only.

    OTEL guards each global provider with a one-shot latch: a second
    `set_tracer_provider` logs a warning and is IGNORED. Without releasing
    them, every test after the first would assert against the FIRST test's
    exporter and pass for the wrong reason.

    The two signals keep their globals in DIFFERENT modules, and getting that
    wrong fails silently: the tracer globals live on `opentelemetry.trace`
    itself, but the meter globals live on `opentelemetry.metrics._internal` and
    are not re-exported, so `metrics._METER_PROVIDER = None` would just mint an
    unused attribute on the package and leave the real provider latched. Each
    name is READ before it is written, so a future OTEL layout change surfaces
    here as an AttributeError rather than as a stale-exporter assertion.

    This lives in the suite, not in `lithos_lens.telemetry`: resetting OTEL's
    package globals is a fact about testing OTEL, not about Lens. Lens's own
    state is cleared in full by the public `shutdown_telemetry`.
    """
    from opentelemetry import trace as trace_api
    from opentelemetry.metrics import _internal as metrics_internal
    from opentelemetry.util._once import Once

    for module, name in (
        (trace_api, "_TRACER_PROVIDER"),
        (metrics_internal, "_METER_PROVIDER"),
    ):
        getattr(module, name)
        setattr(module, name, None)
        getattr(module, f"{name}_SET_ONCE")
        setattr(module, f"{name}_SET_ONCE", Once())

    # Clearing the globals is NOT enough, and the shortfall is silent.
    #
    # With `_METER_PROVIDER` set to None, `get_meter_provider()` falls back to
    # the module-level PROXY provider -- which caches the real provider it was
    # last pointed at and keeps delegating to it. So the next `get_meter()`
    # reaches the SHUT-DOWN provider and logs "A shutdown MeterProvider can not
    # provide a Meter", once per call, into whatever test is running by then.
    # That is how this was found: unrelated SSE tests asserting exact caplog
    # counts started seeing stray records.
    #
    # Same failure shape as the reset bug filed against lithos.telemetry
    # (task 41de9716) -- a reset that looks complete, leaves no error, and
    # quietly keeps the previous object alive.
    for proxy, attribute in (
        (getattr(metrics_internal, "_PROXY_METER_PROVIDER", None), "_meters"),
        (getattr(trace_api, "_PROXY_TRACER_PROVIDER", None), None),
    ):
        if proxy is None:  # pragma: no cover - layout differs across versions
            continue
        for field in vars(proxy):
            if field.startswith("_real_"):
                setattr(proxy, field, None)
        if attribute is not None and hasattr(proxy, attribute):
            getattr(proxy, attribute).clear()


@pytest.fixture
def telemetry_off() -> Iterator[None]:
    """Guarantee a clean provider state around a test that installs its own."""
    shutdown_telemetry()
    _release_otel_provider_latches()
    yield
    shutdown_telemetry()
    _release_otel_provider_latches()


@pytest.fixture
def telemetry_seams(
    lithos_lens_config_env: Path, telemetry_off: None
) -> tuple[InMemorySpanExporter, InMemoryMetricReader]:
    """Both in-memory seams, installed by ONE `setup_telemetry` call.

    They have to share a setup. `setup_telemetry` is idempotent, so two
    fixtures each calling it would leave the second one's seam unregistered --
    and an unregistered `InMemoryMetricReader` does not raise, it returns None
    from `get_metrics_data()`. A test asserting on spans and metrics together
    would fail as though the instrumentation were missing.
    """
    exporter = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    setup_telemetry(
        load_config(lithos_lens_config_env),
        _test_span_exporter=exporter,
        _test_metric_reader=reader,
    )
    return exporter, reader


@pytest.fixture
def spans(
    telemetry_seams: tuple[InMemorySpanExporter, InMemoryMetricReader],
) -> InMemorySpanExporter:
    """Finished spans, in memory. No collector needed."""
    return telemetry_seams[0]


@pytest.fixture
def metric_reader(
    telemetry_seams: tuple[InMemorySpanExporter, InMemoryMetricReader],
) -> InMemoryMetricReader:
    """Recorded instruments, in memory. No collector needed."""
    return telemetry_seams[1]


def metric_snapshot(reader: InMemoryMetricReader) -> dict[str, list[Any]]:
    """One collection, queried many times: ``{metric name: [data points]}``.

    A coherent single point in time: every assertion in a test reads the same
    collection, rather than one collection per ``metric_value`` call.

    This began as a workaround. Lens's gauges were synchronous, and a
    synchronous gauge reports only a value set since the last collection, so
    reading a counter and then a gauge made the gauge vanish for reasons that
    had nothing to do with the code under test. That was a real defect wearing
    a test-harness costume -- the same disappearance happened in Prometheus,
    where it mattered more -- and the gauges are observable now, so no
    instrument goes quiet on a second collection. The helper survives on the
    coherence argument alone.
    """
    data = reader.get_metrics_data()
    assert data is not None
    snapshot: dict[str, list[Any]] = {}
    for resource_metric in data.resource_metrics or []:
        for scope_metric in resource_metric.scope_metrics:
            for metric in scope_metric.metrics:
                snapshot.setdefault(metric.name, []).extend(metric.data.data_points)
    return snapshot


def snapshot_value(snapshot: dict[str, list[Any]], name: str, **labels: str) -> Any:
    """The single point under ``name`` with exactly ``labels``, from a snapshot."""
    matching = [
        point
        for point in snapshot.get(name, [])
        if dict(point.attributes or {}) == labels
    ]
    assert len(matching) == 1, (
        f"expected one {name} point with {labels}, got "
        f"{[dict(p.attributes or {}) for p in snapshot.get(name, [])]}"
    )
    return matching[0]


def metric_points(reader: InMemoryMetricReader, name: str) -> list[Any]:
    """Every data point recorded under ``name``, across all label sets."""
    data = reader.get_metrics_data()
    assert data is not None
    return [
        point
        for resource_metric in (data.resource_metrics or [])
        for scope_metric in resource_metric.scope_metrics
        for metric in scope_metric.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


def metric_value(reader: InMemoryMetricReader, name: str, **labels: str) -> Any:
    """The single point recorded under ``name`` with exactly ``labels``."""
    matching = [
        point
        for point in metric_points(reader, name)
        if dict(point.attributes or {}) == labels
    ]
    assert len(matching) == 1, (
        f"expected one {name} point with {labels}, got "
        f"{[dict(p.attributes or {}) for p in metric_points(reader, name)]}"
    )
    return matching[0]


class ReadOnlyWriteSurface:
    """The protocol's write methods, refused — for read-path doubles.

    T3-W3 put the task writes on ``LithosClientProtocol``, so every double the
    app factory accepts has to carry them. The doubles in this suite drive READ
    surfaces, and a test that needs a write uses the shipped
    :class:`~lithos_lens.fake_lithos.FakeLithosClient`, whose overlay genuinely
    changes what later reads return. Mixed in once rather than restated per
    double, so one signature change does not have to be chased through three
    files — and raising is the honest answer: a read-path double has nowhere to
    put a write.
    """

    async def task_complete(
        self, task_id: str, *, agent: str, outcome: str = ""
    ) -> task_writes.TaskCompleteResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)

    async def task_reopen(
        self, task_id: str, *, agent: str
    ) -> task_writes.TaskReopenResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)

    async def task_cancel(
        self, task_id: str, *, agent: str, reason: str = ""
    ) -> task_writes.TaskCancelResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)

    async def task_create(
        self,
        *,
        title: str,
        agent: str,
        description: str = "",
        tags: tuple[str, ...] | list[str] = (),
        metadata: dict[str, Any] | None = None,
        task_type: str = "task",
        depends_on: tuple[str, ...] | list[str] = (),
        parent_task_id: str = "",
    ) -> task_writes.TaskCreateResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)

    async def task_edge_upsert(
        self,
        *,
        from_task_id: str,
        to_task_id: str,
        edge_type: str,
        agent: str,
        metadata: dict[str, Any] | None = None,
    ) -> task_writes.TaskEdgeUpsertResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)

    async def note_update(
        self,
        note_id: str,
        *,
        agent: str,
        tags: tuple[str, ...] | list[str],
        expected_version: int,
    ) -> note_writes.NoteUpdateResult:
        raise NotImplementedError(_READ_ONLY_DOUBLE)
