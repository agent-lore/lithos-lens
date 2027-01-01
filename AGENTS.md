## Architecture guardrails & generated docs

`docs/generated/` holds generated views of the code — component diagram, domain
model, and per-component drill-down pages (indexed by `docs/generated/README.md`)
— produced by `tests/guardrail/` and drift-checked in CI:

- `make diagrams` regenerates everything (it just runs `pytest tests/guardrail/ -q`).
  Note `make test` runs the same tests, so a test run rewrites `docs/generated/`
  as a side effect — commit the result if it changed.
- The CI job `diagrams` (Diagram drift) fails when the committed files disagree
  with what the code generates. Fix: `make diagrams`, commit. The same job
  measures the PR's base and head and runs the quality review;
  `make metrics-diff CHECK=1` is the local equivalent.
- The architecture-metrics snapshot is **not** committed: it is measured on
  demand (`scripts/measure.py`) and written locally to the git-ignored
  `.guardrail/`. Never add `metrics.json`/`metrics.md` to `docs/generated/`.
- `docs/architecture.toml` is the source of truth for components, tiers,
  domain-model scanning, and the accepted metric budgets. Adding a new module,
  component, or model? The guardrail orphan/completeness checks fail until you map
  it there.
- Directional import rules (Entrypoints → Core → Foundation) are enforced by
  import-linter (`pyproject.toml [tool.importlinter]`).
- This is the portable "diagrams as tests" kit; `tests/guardrail/AGENTS.md` has the
  generator contracts. The kit's optional tool-catalog and container adapters are
  not enabled here (lithos-lens is an MCP client with no store surface).

## Lithos tool contracts

**Never infer a Lithos payload shape.** Every request/response shape for the
Lithos MCP tools comes from the vendored contracts in `tests/contracts/`
(`<tool>.json`; format and discipline in `tests/contracts/README.md`):

- Writing or changing a client method, fake behavior, or test fixture? Copy the
  shape from the contract file. Fakes and fixtures reproduce the canonical
  payloads — no approximations.
- Calling a Lithos tool that has no contract file yet? Add the contract —
  transcribed from the Lithos source, with the `source` citation — **in the
  same PR**. `tests/test_lithos_contracts.py` fails otherwise, and also
  round-trips every canonical payload through the real client.
- `tests/contracts/_tools_snapshot.json` has the live input schemas of ALL
  server tools (refresh: `make contracts-snapshot`) for authoring new methods.
- `make contracts-verify` (host-side, manual — CI does not run it; scheduled
  seeded run tracked as Lithos task `c144b363`) verifies the vendored
  contracts against a live server: staging by default, set by
  `LITHOS_CONTRACT_URL` (a generic `LITHOS_URL` does not arm it), and
  production is refused.
  Run it when adding or changing a contract.

## Agent skills

### Issue tracker

Planned work is tracked as Lithos tasks (tags `project:lithos-lens`, `milestone:<id>`); PRDs live in `docs/prd/` and the milestone sequence in `docs/ROADMAP.md`. GitHub Issues are used only for inbound external reports. See `docs/agents/issue-tracker.md`.

### Triage labels

Use the default mattpocock/skills triage label vocabulary. See `docs/agents/triage-labels.md`.

### Domain docs

This is a single-context repo. See `docs/agents/domain.md`.

## Guardrail policy

Guardrails support maintainability; passing a metric alone is not evidence of
good design. Dependency restrictions, cycle limits, and private-access contracts
are architectural invariants. Size, complexity, and dependency counts are review
thresholds: do not split cohesive code, extract a helper, or add a forwarding
layer just to meet a number. Refactor when the result is a deeper module: more
behaviour behind a smaller interface, which callers and tests use without knowing
what is inside. That can mean extracting a piece with its own name and its own
reason to change, or merging small modules that only make sense read together.
Imagine deleting the new piece: if its code would simply move back into its one
caller, nothing was separated. Do not extract a function only so that a test can
reach it: test through the interface. The thresholds only say "too big", so a
change that adds modules, functions and dependencies while moving no number is
not an improvement.

`[policies]` classifies the accepted budgets; `[review]` holds per-entity thresholds
and optional gates on new/worsened findings and new cross-component dependencies,
each judged against the PR base. If keeping code together is clearer, add **one
file** under `docs/architecture-exceptions/` (metric, target, reason, review, and a
limit for numeric metrics) in the same PR — one file per exception, so parallel
PRs never edit the same lines. `[budgets]` holds ratchets: repository-wide counts
that no per-entity check covers (cycles, private reaches across seams), set to
today's count and lowered as it falls. What `[review]` judges per function,
module or dependency is not a budget. Never automatically raise budgets or bypass
an invariant. See `docs/quality-guide.md` for the migration and evidence contracts.

A module that passed a threshold because shallow ones were merged into it is
accepted the same way, and the merge is the reason. An exception file is a
decision already made, as an architecture decision record is: an architecture
review reads `docs/architecture-exceptions/` and the components and tiers in
`docs/architecture.toml` before proposing a change, and reopens a decision only
by saying what has changed. `tests/guardrail/AGENTS.md` has the full policy.
