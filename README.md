# BlueBower

[![CI](https://github.com/liudelongweb-droid/Bluebower/actions/workflows/ci.yml/badge.svg)](https://github.com/liudelongweb-droid/Bluebower/actions/workflows/ci.yml)

**Melbourne property intelligence.** Reconciling asking price, algorithmic valuation, and actual sale data into one opinion you can act on.

> The satin bowerbird collects only blue objects, and is famously, obsessively selective about what it keeps. This system works the same way: it gathers Melbourne listings from several sources, discards almost all of them, and presents a small curated set with an argument for why each one is worth your attention.

**Design docs:** [`document/design/`](document/design/) (written in Chinese) · **Status:** runs locally; the Azure manifests under [`infra/`](infra/) have never been applied, so there is no hosted demo yet. The dashboard signs in with Google and carries a session token, the same way the browser extension does; the click-through has not been exercised in a browser here, only the server paths behind it.

Where something is designed but not built, this page says so rather than omitting it — the gap between a design and its implementation is more useful stated than hidden.

---

## The problem this actually solves

No single price signal is trustworthy.

A Melbourne listing carries an **asking price** set by an agent with an incentive. Domain's **AVM** produces an algorithmic estimate from comparable sales. The **Victorian Government** publishes what properties in that suburb actually sold for, quarterly.

These three disagree constantly — and the disagreement is the signal. A property asking 20% above its suburb median, where the AVM says the price is fair, in a suburb that has fallen two quarters running, is a question, not an answer. Answering it means going and finding out *why*: school zoning, a planning overlay, a main road, a deceased estate.

BlueBower automates that investigation, scores what it finds against your stated preferences, and emails you only what survives.

> **Two of the three signals are live.** Domain's Price Estimation API is a separate package with its own approval, and no key has been obtained, so `domain_avm_estimate` is always `None` and the divergence calculation runs on asking price against the government baseline. The three-way arithmetic is written and tested; it is one connector away from being fed.

<!-- TODO: screenshot — dashboard with a listing showing the price divergence -->

---

## Where the agents actually are

Most of this system is deterministic code. That is deliberate: an LLM call is not an agent, and using one where arithmetic would do is a cost and reliability liability. Model usage falls into three distinct categories.

| Layer | What it is | Used for |
|---|---|---|
| **Deterministic code** | No model | Hard filters, listing diff, price-divergence arithmetic, budget circuit-breaker, metric computation |
| **Structured call** | One request, one schema-validated response | Triage (does this listing warrant investigation?), valuation scoring, filling fields a parser missed, quality diagnosis, cost review |
| **True agent** | Tools + loop, model decides when to stop | Research (variable-depth investigation), schema self-repair |

Exactly two components are genuinely agentic. Both are agentic because their termination condition is a judgement the model owns — *"do I now understand this well enough to stop looking?"* — and neither can be expressed as a loop bound.

```mermaid
flowchart TB
  subgraph sources[Sources]
    s1[Domain API]
    s2[VIC Property Sales Report]
    s3[City of Melbourne · Vicmap · school zones]
  end
  sources --> col["<b>collector</b><br/>fetch · parse · normalise"]
  col --> db[("<b>Postgres + pgvector</b><br/>snapshots · queue · traces · feedback")]
  db --> wk["<b>worker</b><br/>LangGraph orchestrator, resumable"]
  wk --> cur["<b>curator</b><br/>divergence → triage → research → valuation"]
  cur --> db
  db --> bow["<b>bower</b><br/>digest assembly · HTML render"]
  db --> api["<b>api</b><br/>FastAPI"]
  api --> web["<b>web</b><br/>React SPA"]
```

That is the package layout, drawn by hand and therefore coarse. The **exact** orchestrator topology — 10 edges, 4 conditional routers, including the loop where valuation asks research for more evidence — is exported from the compiled graph by `scripts/export_graph.py` and lives in [`02-orchestration.md`](document/design/02-orchestration.md). It cannot drift from the code, because it is generated from it.

### The Research agent

Triggered only when signals conflict. Depth varies with the size of the contradiction: a clean listing resolves in two tool calls, an anomalous one may take a dozen. It terminates when it can explain the divergence or concludes further searching will not help.

### Schema self-repair

Victorian Government sales data ships quarterly as spreadsheets whose column layout drifts between releases: the header block grows a row, the suburb column gets renamed, `Oct-Dec 2025` becomes `Q4 2025`. When the parser fails validation, the repair agent reads the new structure, rewrites the parsing logic, and verifies the rewrite before anyone sees it.

Three things make it more than a model writing code:

- **The seam is narrow.** It may replace exactly two functions — locate the header, map columns to quarters. Number cleaning, row iteration, the sanity rules, and the golden checks are trusted code it cannot reach. An agent that can edit its own verification produces a patch that always passes.
- **Candidate code runs in a subprocess**, under an import allowlist, a stripped environment, and a wall-clock kill. The parent process never executes it — the child returns two data structures, and the parent replays them through the trusted parser.
- **Passing means every fixture passes**, not just the file that broke. Older layouts are never re-parsed in production, so breaking them is invisible to every other check; the golden set is the only thing standing there.

The output is a proposal — code, a summary, and per-fixture verdicts — written to a file for a human to read. It does not patch the parser and it does not open the PR: `uv run python scripts/repair_vpsr.py --golden` runs the loop against a bundled drifted snapshot and hands you the result.

It has been exercised against that synthetic drift, not yet against a real re-released government file — the next quarterly release is the first honest test.

<!-- TODO: GIF — breaking the fixture, watching the repair agent fix itself -->

---

## Evaluation

Every agent is evaluated against its own golden set, on two axes with two different label sources — see [`eval/README.md`](eval/README.md) for why fit is a 1–10 subjective score and value is a sale price rather than a second score.

The harness, the metrics, and the regression gate are built: `python -m eval.run` scores a pipeline run against the golden set and writes an `eval_run` row; `python -m eval.gate` compares that run to the previous one of the same kind and exits non-zero if a gated metric has dropped past its threshold.

A second layer sits on top of the gate: `scripts/quality_review.py` diffs the last two runs and asks a model *why* a metric moved — but only once the golden set is large enough for the movement to mean anything. Below ten labelled listings it returns "insufficient data" without making the call, because a rank correlation over four points swings further on one listing changing places than any prompt edit would, and a model asked to explain that will always produce something that reads like insight.

**The numbers are deliberately not in this README yet.**

| Component | Metric | Status |
|---|---|---|
| Valuation (fit) | Spearman ρ against hand-labelled 1–10 preference fit | Measured, not reportable |
| Valuation (value) | Spearman ρ against realised sale price | Measured, not reportable |
| Valuation (both) | precision@10 | Degenerate — the set is smaller than *k* |
| Triage | Trigger precision / recall | Not implemented |
| Notification | Open rate, fatigue rate | Needs delivery (see below) |
| Schema repair | Recovery success rate | Needs real drift events — one synthetic sample is not a rate |

The golden set holds **four** labelled listings. A rank correlation over four points is noise dressed as a metric, and precision@10 with n ≤ k is arithmetically pinned. Publishing either would be worse than publishing nothing, so this table gets filled when the set passes 20 labelled listings — the collection of which is manual, because REA pages have to be saved by a human in a browser.

### Ablations

What each component is worth, measured rather than asserted. The switches now exist — `bluebower-worker --variant no_market_baseline` really does skip the government baseline, and `--variant fixed_depth` really does bypass triage and prescribe the research depth — so the empty cells below are one paid run per arm away, not one feature away. The third arm refuses to run: retrieval of feedback history is not implemented, so that arm is identical to the baseline, and a pair of identical numbers under two different labels is worse than a blank.

| Change | Effect | Cost delta |
|---|---|---|
| Without government market baseline | — | — |
| Without retrieved feedback history | — | — |
| Numeric threshold instead of LLM triage | — | — |
| Fixed-depth instead of conflict-driven research | — | — |

### Two automatic label sources

Most LLM projects have only hand-labelled evaluation data. This one is designed to accrue ground truth on its own:

1. **Notification engagement** — which emails get opened and acted on
2. **Actual sale prices** — watched properties eventually sell, and the price directly scores the original valuation

The second one now arrives on its own. The Victorian Government publishes suburb medians rather than individual transactions, so there is nothing to backfill from — but the sold listing page itself carries the price, and revisiting a property you scored while it was live records what it went for, along with the date. The valuation is then judged against the asking price captured at scoring time, not against the sold figure that replaced it on the page. Notification engagement is still typed in by hand.

---

## Cost and performance

| | |
|---|---|
| Cost accounting | Per model call, attributed to a span: input/output tokens, cache hits, USD. Every call goes through `InstrumentedAnthropic`; the raw SDK is never called directly |
| Budget breaker | Deterministic middleware, two layers. `RUN_BUDGET_CAP_USD` bounds one run — a runaway-loop fuse. `USER_DAILY_CAP_USD` bounds one person per day, which is the product guardrail: saving a listing starts a run, so a per-run cap stopped constraining the total the moment saving became the trigger. Both are code, not a model asked to be frugal |
| Model routing | Haiku 4.5 for extraction and triage, Sonnet 5 for research, Opus 5 for valuation |
| Idle compute cost | Zero by design — the worker scales to zero between runs (KEDA, not yet deployed) |
| Headline cost/latency | Recorded per run in the span table; not yet aggregated here, for the same reason as the metrics above |

A separate offline agent reads the traces and *proposes* routing changes; it cannot apply them. `scripts/cost_review.py` aggregates spend per node in code, hands the model that table, and writes the proposals to a file — the only way one reaches production is a pull request editing the routing table. Run against the real traces it reports valuation at 64% of spend and research at an 11.7% cache hit rate, and it declines to size a saving it cannot derive from the data it was given.

---

## Stack

**Agents** Claude API (tool runner, structured outputs, prompt caching) · LangGraph for orchestration and checkpointing ·
**Backend** FastAPI, Pydantic, SQLAlchemy (schema) + raw asyncpg (queries), Alembic ·
**Frontend** React 19, TypeScript, Vite, TanStack Query, Tailwind, Leaflet, Recharts ·
**Data** PostgreSQL + pgvector · Redis for pub/sub and checkpoints ·
**Infrastructure** Azure Kubernetes Service, KEDA, Service Bus, Key Vault, Bicep — declared in [`infra/`](infra/) and deployed by [`azure-pipelines-deploy.yml`](azure-pipelines-deploy.yml), which is waiting on one service connection; nothing has been applied yet ·
**CI** Azure Pipelines ([`azure-pipelines.yml`](azure-pipelines.yml)): ruff, pyright in strict mode, pytest, frontend typecheck and build

### Data sources

| Source | Access | State |
|---|---|---|
| Victorian Property Sales Report | Government open data | Live |
| City of Melbourne / Vicmap / school zones | Government open data | Live — parcels, planning zones and overlays, road class, rail stations, Year 7 school zones |
| Domain | Official developer API | Listings live; Price Estimation (AVM) not connected |

REA Group properties (`realestate.com.au`, `property.com.au`) are deliberately **not** fetched. Their terms prohibit automated access, the sites are behind active bot protection, and REA has litigated against scrapers. Building on sanctioned sources was a design constraint, not an afterthought. Pages a human saves in a browser are parsed from disk, and never committed.

---

## Design decisions

Reasoning, trade-offs, and the things that were considered and rejected: **[`document/design/`](document/design/)** — start at [`document/design/README.md`](document/design/README.md), which maps every `§` reference in the code to its file.

A few worth surfacing:

- **Self-hosted orchestration over a managed agent platform** — the orchestration, evaluation harness, and trace system are the engineering, and delegating them would have hidden the work
- **A React SPA rather than Next.js** — no SEO surface, the backend already exists, and static hosting is cheaper and simpler on Kubernetes
- **pgvector rather than a dedicated vector database** — the data volume does not justify another component
- **No agent framework beyond LangGraph's state machine** — deterministic paths are plain code; agentic paths call the API directly, which keeps traces and costs legible
- **Isolation is enforced by the database, not only by the code** — every per-person query carries its user, but that guard fails silently when someone forgets it. Row-level security turns a forgotten `WHERE` into zero rows instead of someone else's rows, and the API connects as a role that can neither read across users nor change the schema
- **Saving a listing is what makes it a candidate** — the extension records everything you browse, and browsing is exploratory; paying for research and valuation should follow an explicit act of interest
- **Numeric work stays in code** — models explain numbers, they never compute them

---

## Running locally

**Prerequisites:** Python 3.13, [uv](https://docs.astral.sh/uv/), Docker (for Postgres and Redis), Node 22, and an `ANTHROPIC_API_KEY`.

```bash
cp .env.example .env          # fill in ANTHROPIC_API_KEY at minimum
docker compose up -d          # Postgres + pgvector, Redis, mailpit
uv sync --all-packages

uv run alembic -c packages/memory/alembic.ini upgrade head   # schema
uv run python scripts/bootstrap_local.py                     # queue table + seed data
uv run python scripts/provision_db_roles.py --generate       # optional: the API's restricted account
```

The last one prints an `APP_DATABASE_URL` for `.env`. Skip it and the API falls back to the owner account with a warning at startup — fine for a single developer, but then row-level security is not enforcing anything, since policies do not apply to a table's owner.

Then, in separate shells:

```bash
uv run bluebower-worker                            # resident: consumes the queue (--once for a single pass)
uv run uvicorn bluebower_api.main:app --port 8000  # API on :8000
cd apps/web && npm install && npm run dev          # UI on :5173, proxies /api
```

Everything except `ANTHROPIC_API_KEY` degrades rather than fails. `REDIS_URL` may be empty — the checkpointer falls back to in-process and the SSE progress stream turns off, while spans still reach Postgres so cost accounting and the budget breaker keep working. `SERVICE_BUS_CONNECTION_STRING` empty selects the Postgres queue implementation. `GOOGLE_ROUTES_API_KEY` empty marks the travel-time criterion `UNKNOWN` instead of erroring.

Useful extras:

```bash
uv run python scripts/parse_rea_saved.py     # parse listing pages saved by hand (local files only)
uv run python scripts/preview_digest.py      # render the email digest without sending
uv run python scripts/repair_vpsr.py --golden  # run the schema-repair loop on a drifted snapshot
uv run python scripts/cost_review.py --dry     # spend per node from the traces (--dry skips the model)
uv run python scripts/quality_review.py --dry  # metric movement between the last two eval runs
uv run python -m eval.run                    # score a run against the golden set
uv run python -m eval.gate                   # fail on regression against the baseline
uv run python scripts/export_graph.py --write  # regenerate the orchestrator diagram from code
uv run python scripts/export_openapi.py        # FastAPI schema → apps/web/openapi.json
cd apps/web && npm run gen:api                 # that schema → typed frontend client
docker compose --profile obs up -d           # Phoenix trace UI on :6006
```

### Checks

```bash
uv run ruff check . && uv run pyright && uv run pytest -q
```

Git hooks (`ruff` on staged files, plus a commit-message check) are opt-in per clone, since `core.hooksPath` is local config:

```bash
git config core.hooksPath .githooks
```

---

## License

None. This is a personal portfolio project — all rights reserved, and no permission to reuse is granted. Ask if you want to.
