.DEFAULT_GOAL := help
SHELL := /bin/bash

UV ?= uv
RUN := $(UV) run
BACKEND ?= duckdb

.PHONY: help
help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

# --------------------------------------------------------------------------
# Environment
# --------------------------------------------------------------------------
.PHONY: install
install: ## Create the virtualenv and install all dependency groups
	$(UV) sync --all-groups

.PHONY: hooks
hooks: ## Install pre-commit hooks
	$(RUN) pre-commit install

.PHONY: up
up: ## Start local PostgreSQL (docker compose)
	docker compose up -d postgres
	docker compose exec -T postgres bash -c 'until pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB; do sleep 1; done'

.PHONY: down
down: ## Stop local services (keeps the volume)
	docker compose down

.PHONY: nuke
nuke: ## Stop local services and delete the PostgreSQL volume
	docker compose down -v

# --------------------------------------------------------------------------
# Quality gates
# --------------------------------------------------------------------------
.PHONY: format
format: ## Apply ruff formatting and import fixes
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

.PHONY: lint
lint: ## Lint (ruff check + format --check)
	$(RUN) ruff check .
	$(RUN) ruff format --check .

.PHONY: typecheck
typecheck: ## Static type checking
	$(RUN) mypy

.PHONY: test
test: ## Run the full test suite
	$(RUN) pytest

.PHONY: test-unit
test-unit: ## Run only unit tests
	$(RUN) pytest -m unit

.PHONY: test-pg
test-pg: ## Run the suite against a live PostgreSQL warehouse
	COMMERCE_WAREHOUSE_BACKEND=postgres $(RUN) pytest -m "postgres or unit"

.PHONY: check
check: lint typecheck test ## All quality gates

# --------------------------------------------------------------------------
# Data / warehouse / analytics
# --------------------------------------------------------------------------
.PHONY: data
data: ## Validate source CSVs against the declared contracts
	$(RUN) commerce data validate --backend $(BACKEND)

.PHONY: warehouse
warehouse: ## Create schemas and load validated sources into the warehouse
	$(RUN) commerce warehouse init --backend $(BACKEND)
	$(RUN) commerce warehouse load --backend $(BACKEND)

.PHONY: analytics
analytics: ## Build staging + dimensional + mart models
	$(RUN) commerce analytics build --backend $(BACKEND)

.PHONY: analytics-test
analytics-test: ## Run warehouse assertions (uniqueness, FK, nullability, accepted values)
	$(RUN) commerce analytics test --backend $(BACKEND)

.PHONY: metrics
metrics: ## Print the core KPI table from the built warehouse
	$(RUN) commerce metrics summary --backend $(BACKEND)

.PHONY: nlp
nlp: ## Train and evaluate the Portuguese sentiment baseline
	$(RUN) commerce nlp train
	$(RUN) commerce nlp evaluate

.PHONY: report
report: ## Render the analytical report to artifacts/
	$(RUN) commerce report --backend $(BACKEND)


# --------------------------------------------------------------------------
# AI layer
#
# Every target here except `ask` runs offline with no API key.
# --------------------------------------------------------------------------
.PHONY: ask
ask: ## Answer a question: make ask Q="which sellers have the highest GMV?"
	$(RUN) commerce ai ask "$(Q)"

.PHONY: catalogue
catalogue: ## Inspect the 47-document retrieval corpus (no API call)
	$(RUN) commerce ai catalogue

.PHONY: boundaries
boundaries: ## Print the enforced security invariants and where each lives
	$(RUN) commerce ai boundaries

.PHONY: eval
eval: ## Run every available evaluation suite
	$(RUN) python scripts/run_evals.py

.PHONY: eval-strict
eval-strict: ## Deterministic suites, fail on regression (what CI runs)
	$(RUN) python scripts/run_evals.py --suite retrieval --suite sql_policy --suite triage --strict

.PHONY: benchmark
benchmark: ## Retrieval sweep, cost model and escalation rate (all offline)
	$(RUN) python scripts/benchmark.py retrieval
	$(RUN) python scripts/benchmark.py cost
	$(RUN) python scripts/benchmark.py triage-rate

.PHONY: triage-rate
triage-rate: ## Escalation share over the full real corpus, if present
	$(RUN) python scripts/benchmark.py triage-rate \
		--corpus data/raw/olist/olist_order_reviews_dataset.csv

.PHONY: test-contract
test-contract: ## Provider request/response contract, mocked - no network
	$(RUN) pytest tests/contract -q

.PHONY: test-ai
test-ai: ## The whole AI layer: prompts, retrieval, guardrails, workflows, gates
	$(RUN) pytest tests/ai tests/contract tests/eval -q

.PHONY: api
api: ## Serve the FastAPI application locally
	$(RUN) uvicorn commerce_intelligence.api.app:app --reload --port 8000

# --------------------------------------------------------------------------
# Convenience
# --------------------------------------------------------------------------
.PHONY: demo
demo: ## Full fixture-backed run: load -> build -> test -> metrics (no raw data needed)
	$(RUN) commerce demo --backend duckdb

.PHONY: clean
clean: ## Remove caches and local build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage coverage.xml
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
