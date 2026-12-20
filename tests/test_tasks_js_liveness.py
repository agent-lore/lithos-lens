"""How a tasks.js tab spends Lithos reads while nobody is looking at it.

Lithos task f7b86374: a board left open in a browser tab was most of
production's Lithos traffic, because every render reads one subtree per open
epic. Two browser-side rules bound that, and both live in ``setInterval``,
``EventSource`` and ``visibilitychange`` semantics, so this module runs the
real ``static/tasks.js`` inside Node against a stub DOM:

- a hidden tab renders nothing: the poll, an event's reconcile and the gate
  timer all leave the refresh owed, and showing the tab pays it once;
- a stream the browser has CLOSED (any non-200, such as Lens's 503 at the
  subscriber cap) is dialled again on the next poll tick, or at once when the
  tab is shown, instead of leaving the tab polling forever.

Node is the runtime the ``e2e/`` suite already needs; the tests skip without it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

TASKS_JS = Path(__file__).resolve().parents[1] / "src/lithos_lens/static/tasks.js"

# Every action runs, then the microtask queue drains before the next one, so a
# refresh's fetch is counted against the action that caused it.
#
#   open    the current stream connects
#   drop    the current stream errors while the browser keeps retrying it
#   refuse  the current stream errors and is CLOSED for good (a non-200)
#   tick    every live interval fires (the poll fallback)
#   hide    the tab is hidden; `show` shows it again
#   event   a task event arrives that asks for a reconcile
#   timers  every pending timeout fires (the debounced reconcile)
#   hold    later fetches stay unanswered until `release` answers them
HARNESS = """
const fs = require("fs");
const vm = require("vm");

const [sourcePath, actionsRaw] = process.argv.slice(1);
const actions = JSON.parse(actionsRaw);

const fetches = [];
const sources = [];
const intervals = new Map();
const timeouts = new Map();
const documentListeners = {};
let nextTimerId = 0;
let nextEventId = 0;
let visibility = "visible";
let holding = false;
const held = [];

function schedule(timers, fn) {
  nextTimerId += 1;
  timers.set(nextTimerId, fn);
  return nextTimerId;
}

class EventSource {
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.listeners = {};
    this.closed = false;
    sources.push(this);
  }
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  emit(type, event) {
    (this.listeners[type] || []).forEach((fn) => fn(event || {}));
  }
}

const document = {
  readyState: "complete",
  get visibilityState() { return visibility; },
  querySelector() { return null; },
  querySelectorAll() { return { length: 0, forEach() {} }; },
  createElement() { return { dataset: {}, style: {}, appendChild() {} }; },
  addEventListener(type, fn) {
    (documentListeners[type] = documentListeners[type] || []).push(fn);
  },
  dispatchEvent() { return true; },
};

const sandbox = {
  document,
  EventSource,
  console,
  URL,
  URLSearchParams,
  CustomEvent,
  DOMParser: class {
    parseFromString() { return { querySelector() { return null; } }; }
  },
  fetch: (url) => {
    fetches.push(String(url));
    const response = { ok: true, text: () => Promise.resolve("") };
    if (!holding) return Promise.resolve(response);
    return new Promise((resolve) => held.push(() => resolve(response)));
  },
};
sandbox.window = {
  LithosLensTasks: { autoRefreshIntervalMs: 120000, eventsUrl: "/tasks/events" },
  setTimeout: (fn) => schedule(timeouts, fn),
  clearTimeout: (id) => { timeouts.delete(id); },
  setInterval: (fn) => schedule(intervals, fn),
  clearInterval: (id) => { intervals.delete(id); },
  addEventListener() {},
  location: { href: "http://lens.test/tasks?status=open" },
};
sandbox.window.window = sandbox.window;
Object.assign(sandbox, { setTimeout: sandbox.window.setTimeout });

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourcePath, "utf8"), sandbox);

const current = () => sources[sources.length - 1];
const settle = () => new Promise((resolve) => setImmediate(resolve));
const setVisibility = (state) => {
  visibility = state;
  (documentListeners.visibilitychange || []).forEach((fn) => fn({}));
};

const run = {
  open() { current().readyState = 1; current().emit("open"); },
  drop() { current().readyState = 0; current().emit("error"); },
  refuse() { current().readyState = 2; current().emit("error"); },
  tick() { [...intervals.values()].forEach((fn) => fn()); },
  hide() { setVisibility("hidden"); },
  show() { setVisibility("visible"); },
  event() {
    nextEventId += 1;
    current().emit("task.completed", {
      lastEventId: "event-" + nextEventId,
      data: JSON.stringify({
        type: "task.completed", task_id: "t1", requires_refresh: true,
      }),
    });
  },
  timers() {
    const pending = [...timeouts.values()];
    timeouts.clear();
    pending.forEach((fn) => fn());
  },
  hold() { holding = true; },
  release() {
    holding = false;
    held.splice(0).forEach((answer) => answer());
  },
};

(async () => {
  await settle();
  for (const action of actions) {
    run[action]();
    await settle();
  }
  console.log(JSON.stringify({
    refreshes: fetches.length,
    streams: sources.length,
    closedStreams: sources.filter((source) => source.closed).length,
    polling: intervals.size,
  }));
})();
"""


def _run(*actions: str) -> dict:
    result = subprocess.run(
        [NODE or "node", "-e", HARNESS, str(TASKS_JS), json.dumps(list(actions))],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def test_a_hidden_tab_makes_no_refresh_on_the_poll() -> None:
    result = _run("refuse", "hide", "tick", "tick")

    assert result["refreshes"] == 0


def test_showing_the_tab_pays_the_refreshes_it_owes_once() -> None:
    result = _run("refuse", "hide", "tick", "tick", "show")

    assert result["refreshes"] == 1


def test_showing_a_tab_that_owes_nothing_makes_no_refresh() -> None:
    result = _run("open", "hide", "show")

    assert result["refreshes"] == 0


def test_events_while_hidden_change_nothing_until_the_tab_is_shown() -> None:
    hidden = _run("open", "hide", "event", "timers", "event", "timers")
    shown = _run("open", "hide", "event", "timers", "event", "timers", "show")

    assert hidden["refreshes"] == 0
    assert shown["refreshes"] == 1


def test_a_visible_tab_still_refreshes_on_an_event() -> None:
    result = _run("open", "event", "timers")

    assert result["refreshes"] == 1


def test_a_closed_stream_is_dialled_again_on_the_next_poll_tick() -> None:
    result = _run("refuse", "tick")

    assert result["streams"] == 2
    assert result["closedStreams"] == 1
    # The tick still refreshes: the new stream may be refused too.
    assert result["refreshes"] == 1
    assert result["polling"] == 1


def test_the_poll_stops_once_the_new_stream_connects() -> None:
    result = _run("refuse", "tick", "open")

    assert result["polling"] == 0


def test_a_dropped_stream_is_left_to_the_browser_until_a_tick() -> None:
    result = _run("drop")

    assert result["streams"] == 1
    assert result["polling"] == 1


def test_showing_the_tab_dials_a_closed_stream_at_once() -> None:
    result = _run("refuse", "hide", "show")

    assert result["streams"] == 2


def test_showing_the_tab_keeps_a_stream_that_is_open() -> None:
    result = _run("open", "hide", "show")

    assert result["streams"] == 1
    assert result["closedStreams"] == 0


def test_a_render_queued_behind_one_in_flight_waits_if_the_tab_is_hidden() -> None:
    """A second event arrives while a render is in flight, so one more pass is
    queued; the tab is hidden before the first render answers. The queued
    pass is owed, not run."""
    actions = ("open", "hold", "event", "timers", "event", "timers", "hide")
    hidden = _run(*actions, "release")
    shown = _run(*actions, "release", "show")

    assert hidden["refreshes"] == 1
    assert shown["refreshes"] == 2


def test_paying_the_owed_refresh_supersedes_a_pending_reconcile() -> None:
    """An event arrives while hidden and its debounced reconcile is still
    pending when the tab is shown. The owed refresh reads the board, so the
    pending one must not read it a second time (PR #157 review, item 1)."""
    result = _run("open", "hide", "event", "timers", "event", "show", "timers")

    assert result["refreshes"] == 1
