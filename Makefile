.PHONY: install fmt lint typecheck test coverage check diagrams metrics-history metrics-diff \
	contracts-snapshot contracts-verify run-fake e2e docker-build \
	docker-up-dev docker-up-prod docker-down-dev docker-down-prod

install:
	uv sync

fmt:
	uv run ruff format src/ tests/ scripts/

lint:
	uv run ruff check src/ tests/ scripts/
	uv run ruff format --check src/ tests/ scripts/

typecheck:
	uv run pyright

test:
	uv run pytest

# The tests under coverage, kept per function in .guardrail/coverage.json
# (git-ignored): evidence for whoever refactors a function next, never a gate.
# CI runs this in place of `make test` and attaches the result to each mainline
# commit as a git note, which the guardrail hub reads.
coverage:
	uv run coverage run --branch --source=src/lithos_lens -m pytest
	uv run coverage json -q -o .guardrail/coverage-report.json
	uv run python scripts/coverage_evidence.py normalize .guardrail/coverage-report.json --tests "pytest (all of tests/, not e2e/)"

check: lint typecheck test

# Regenerate the architecture docs and per-component pages under
# docs/generated/, and the metrics snapshot under .guardrail/ (git-ignored, never
# committed). Run after changing code/models and commit docs/generated/; CI
# fails if the committed artifacts drift from the code (.github/workflows/ci.yml).
diagrams:
	uv run pytest tests/guardrail/ -q

# Print the architecture-metrics trend, measured over the newest LIMIT mainline
# commits (default 50; 0 = all) and cached under .guardrail/history/.
# FORMAT=csv|mermaid (default csv).
metrics-history:
	uv run python scripts/metrics_history.py --format $(or $(FORMAT),csv) --limit $(or $(LIMIT),50)

# Measure BASE (default origin/main) and the working tree with the same
# analyzer and show the delta. CHECK=1 enforces the [review] policy exactly as
# PR CI does. A base that cannot be measured compares as empty.
# `set -e` + `trap` so the recipe exits with metrics_diff.py's status, not rm's.
metrics-diff:
	@set -e; base=$$(mktemp); head=$$(mktemp); trap 'rm -f "$$base" "$$head"' EXIT; \
	uv run python scripts/measure.py --rev $(or $(BASE),origin/main) --out "$$base" || echo '{}' > "$$base"; \
	uv run python scripts/measure.py --out "$$head"; \
	uv run python scripts/metrics_diff.py "$$base" "$$head" $(if $(CHECK),--check)

# Refresh tests/contracts/_tools_snapshot.json from a live Lithos server's
# tools/list surface (URL from $LITHOS_URL, default http://localhost:8765).
# Advisory input schemas for authoring new client methods; the per-tool
# contract JSONs stay hand-curated. See tests/contracts/README.md.
contracts-snapshot:
	uv run python scripts/dump_lithos_tools.py

# Verify the vendored contracts (and the fake<->real matrix) against a live
# Lithos server. Manual host-side step until the seeded scheduled run lands
# (Lithos task c144b363). URL from $LITHOS_CONTRACT_URL (deliberately not the
# generic $LITHOS_URL), default the STAGING server on this host
# (http://localhost:8766). The suite registers its own test- agent id and sends
# refused writes, so it refuses production (port 8765) whatever is set.
contracts-verify:
	LITHOS_CONTRACT_URL=$(or $(LITHOS_CONTRACT_URL),http://localhost:8766) \
		uv run pytest tests/test_lithos_contract.py tests/test_lithos_contracts.py -q

# Run the app in fake-Lithos app mode: the real UI served against in-memory
# fixtures, no Lithos server required. Open http://127.0.0.1:8000/tasks
# (override the port with LENS_PORT).
run-fake:
	LITHOS_LENS_FAKE_LITHOS=1 LITHOS_LENS_CONFIG=lithos-lens.example.toml uv run lithos-lens

# Playwright end-to-end smoke suite (see e2e/). Installs Node deps + Chromium,
# then drives the app in fake-Lithos mode. Not part of `make test`/CI's pytest
# gate — it needs Node and a browser.
e2e:
	cd e2e && npm ci && npm run install-browsers && npm test

docker-build:
	docker build -t lithos-lens:dev -f docker/Dockerfile .

docker-up-dev:
	./docker/run.sh dev up

docker-up-prod:
	./docker/run.sh prod up

docker-down-dev:
	./docker/run.sh dev down

docker-down-prod:
	./docker/run.sh prod down
