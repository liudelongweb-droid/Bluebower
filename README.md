# BlueBower

**Melbourne property intelligence.** Reconciling asking price, algorithmic valuation, and actual sale data into one opinion you can act on.

> The satin bowerbird collects only blue objects, and is famously, obsessively selective about what it keeps. This system works the same way: it gathers Melbourne listings from several sources, discards almost all of them, and presents a small curated set with an argument for why each one is worth your attention.

<!-- TODO: badges — build status, license -->

**Live demo:** <!-- TODO: URL --> · **Architecture:** [plans/design.md](plans/design.md)

---

## The problem this actually solves

No single price signal is trustworthy.

A Melbourne listing carries an **asking price** set by an agent with an incentive. Domain's **AVM** produces an algorithmic estimate from comparable sales. The **Victorian Government** publishes what properties in that suburb actually sold for, quarterly.

These three disagree constantly — and the disagreement is the signal. A property asking 20% above its suburb median, where the AVM says the price is fair, in a suburb that has fallen two quarters running, is a question, not an answer. Answering it means going and finding out *why*: school zoning, a planning overlay, a main road, a deceased estate.

BlueBower automates that investigation, scores what it finds against your stated preferences, and emails you only what survives.

<!-- TODO: screenshot — dashboard with a listing showing the three-source price divergence -->

---

## Where the agents actually are

Most of this system is deterministic code. That is deliberate: an LLM call is not an agent, and using one where arithmetic would do is a cost and reliability liability. Model usage falls into three distinct categories.

| Layer | What it is | Used for |
|---|---|---|
| **Deterministic code** | No model | Hard filters, listing diff, price-divergence arithmetic, budget circuit-breaker, metric computation |
| **Structured call** | One request, one schema-validated response | Triage (does this listing warrant investigation?), valuation scoring |
| **True agent** | Tools + loop, model decides when to stop | Research (variable-depth investigation), schema self-repair |

Exactly two components are genuinely agentic. Both are agentic because their termination condition is a judgement the model owns — *"do I now understand this well enough to stop looking?"* — and neither can be expressed as a loop bound.

<!-- TODO: architecture diagram -->

### The Research agent

Triggered only when signals conflict. Depth varies with the size of the contradiction: a clean listing resolves in two tool calls, an anomalous one may take a dozen. It terminates when it can explain the divergence or concludes further searching will not help.

### Schema self-repair

Victorian Government sales data ships quarterly as spreadsheets whose column layout drifts between releases. When the parser fails validation, a repair agent inspects the new file structure, rewrites the parsing logic, verifies it against golden fixtures, and opens a pull request. It never writes to production directly.

<!-- TODO: GIF — breaking the fixture, watching the repair agent fix itself -->

---

## Evaluation

Every agent is evaluated independently against its own golden set. Prompt changes run through CI: if metrics regress, the build fails.

| Component | Metric | Result |
|---|---|---|
| Valuation (fit) | precision@10 | <!-- TODO --> |
| Valuation (value) | Spearman correlation | <!-- TODO --> |
| `value_score` calibration | Predicted vs actual sale price | <!-- TODO --> |
| Triage | Trigger precision / recall | <!-- TODO --> |
| Notification | Open rate, fatigue rate | <!-- TODO --> |
| Schema repair | Recovery success rate | <!-- TODO --> |

### Ablations

What each component is actually worth, measured rather than asserted:

| Change | Effect | Cost delta |
|---|---|---|
| Without government market baseline | <!-- TODO --> | <!-- TODO --> |
| Without retrieved feedback history | <!-- TODO --> | <!-- TODO --> |
| Numeric threshold instead of LLM triage | <!-- TODO --> | <!-- TODO --> |
| Fixed-depth instead of conflict-driven research | <!-- TODO --> | <!-- TODO --> |

### Two automatic label sources

Most LLM projects have only hand-labelled evaluation data. This one accrues ground truth on its own:

1. **Notification engagement** — which emails get opened and acted on
2. **Actual sale prices** — watched properties eventually sell, and the Victorian Government publishes the price, which directly scores the original valuation

---

## Cost and performance

| | |
|---|---|
| Cost per run | <!-- TODO --> |
| Median latency | <!-- TODO --> |
| Model routing | Haiku 4.5 for extraction and triage, Sonnet 5 for research, Opus 5 for valuation |
| Idle compute cost | Zero — the worker scales to zero between runs |

Cost control is deterministic middleware, not a model decision. A separate offline agent analyses traces and *proposes* routing changes; it cannot apply them.

---

## Stack

**Agents** Claude API (tool runner, structured outputs, prompt caching) ·
**Backend** FastAPI, Pydantic, SQLModel ·
**Frontend** React, TypeScript, Vite, TanStack Query ·
**Data** PostgreSQL + pgvector ·
**Infrastructure** Azure Kubernetes Service, KEDA, Service Bus, Key Vault, Bicep ·
**CI/CD** GitHub Actions with OIDC federated credentials — no stored secrets

### Data sources

| Source | Access |
|---|---|
| Domain | Official developer API |
| Victorian Property Sales Report | Government open data |
| City of Melbourne | Government open data |

REA Group properties (`realestate.com.au`, `property.com.au`) are deliberately **not** used. Their terms prohibit automated access, the sites are behind active bot protection, and REA has litigated against scrapers. Building on sanctioned sources was a design constraint, not an afterthought.

---

## Design decisions

Reasoning, trade-offs, and the things that were considered and rejected: **[plans/design.md](plans/design.md)**

A few worth surfacing:

- **Self-hosted orchestration over a managed agent platform** — the orchestration, evaluation harness, and trace system are the engineering, and delegating them would have hidden the work
- **A React SPA rather than Next.js** — no SEO surface, the backend already exists, and static hosting is cheaper and simpler on Kubernetes
- **pgvector rather than a dedicated vector database** — the data volume does not justify another component
- **No agent framework** — deterministic paths are plain code; agentic paths call the API directly, which keeps traces and costs legible

---

## Running locally

<!-- TODO: prerequisites, env vars, docker compose, seed data, first run -->

```bash
# TODO
```

---

## License

<!-- TODO -->
