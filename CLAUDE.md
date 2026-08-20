# BlueBower

Melbourne property intelligence — multi-source signal reconciliation. A uv workspace:
`packages/` are libraries, `apps/` are deployable units.

Design docs live in [`document/design/`](document/design/). Code comments reference
them as `design.md §3.1.4`; the mapping from section number to file is in
[`design.md`](design.md). Those references are still valid — the split deliberately
did not renumber.

## Language

**The dividing line is the audience, not the file type: anything that faces
outward is English; anything written for the repo owner may be Chinese.**

| English | Chinese allowed |
|---|---|
| Commit messages, PR titles and descriptions, branch names | Source comments and docstrings |
| Frontend UI strings | Design docs in `document/design/` |
| Agent prompts — and therefore the `fit_rationale` / `value_rationale` they produce, which the board displays | Operator-facing log output in `scripts/` |
| Model-facing data that reaches a prompt: `UserPreference.negative_constraints`, `ValuationRubric.prompt` and `anchors` | |

That last row is easy to miss. Those fields live in the database but are
interpolated into prompts, so they are prompt text and follow the prompt rule.

Existing Chinese comments and docstrings stay — they carry the reasoning behind
non-obvious decisions and are worth more than uniformity.

A `commit-msg` hook rejects CJK in commit messages. Nothing enforces the rest.

## Checks

Enable the hooks once per clone — `core.hooksPath` is local git config, so the repo
cannot set it for you:

```bash
git config core.hooksPath .githooks
```

| Hook | Runs | Why only this |
|---|---|---|
| `pre-commit` | `ruff check` + `ruff format --check` on staged `*.py` | Tens of ms. pyright (10-30s) and pytest (needs Postgres) would get bypassed with `--no-verify`. |
| `commit-msg` | CJK rejection | See Language. |

The server-side gate is [`azure-pipelines.yml`](azure-pipelines.yml): ruff, pyright
(strict), pytest, and the frontend typecheck + build. Hooks stay as the fast local
pass; the pipeline is what cannot be bypassed with `--no-verify`.

⚠️ **The YAML alone is not a gate.** `pr:` triggers do nothing on Azure Repos — PR
validation comes from a *Build Validation branch policy* on `main`, configured in
the ADO UI. Until someone adds that policy, the pipeline only runs post-merge. The
file's header comment has the two steps.

Deployment is [`azure-pipelines-deploy.yml`](azure-pipelines-deploy.yml) — build three
images, migrate, roll out to AKS. It is a separate pipeline from CI on purpose: a red
CI means *don't merge*, a red deploy means *production did not update*.

⚠️ **It needs a service connection first.** `Project settings → Service connections →
Azure Resource Manager → Workload Identity federation`, named `bluebower-azure`, plus a
`bluebower-deploy` variable group. Federation keeps §8.4's no-long-lived-keys property
on ADO, so don't fall back to a service principal secret. The file's header has all three
steps. **Nothing has been deployed yet** — the manifests under `infra/` have never been
applied, and PRs 15–21 carry migrations that a first deploy has to run.

⚠️ **`.github/workflows/` never runs.** GitHub Actions do not fire on an ADO repo.
`ci.yml` is kept only as the record of what Prompt CI (§7) should look like — note that
its shape assumes running the pipeline on a smoke subset, which costs money, so it is not
the same thing as running `eval.run` + `eval.gate` (those are free: they read scores
already in the database and compute arithmetic). `deploy.yml` was deleted when the ADO
deploy pipeline replaced it.

## Running things

`uv` may not be on `PATH` in Git Bash (WinGet writes the registry, not the current
shell). Full path:
`$LOCALAPPDATA/Microsoft/WinGet/Packages/astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe/uv.exe`

```bash
uv sync --all-packages

uv run alembic -c packages/memory/alembic.ini upgrade head   # schema
uv run python scripts/bootstrap_local.py                     # queue table + seed
uv run python scripts/provision_db_roles.py --generate       # password for the API's role
uv run bluebower-worker                                      # resident: consume the queue
uv run bluebower-worker --once                               # one orchestrator pass, then exit
uv run uvicorn bluebower_api.main:app --port 8000            # API
cd apps/web && npm run dev                                   # UI on :5173, proxies /api
```

Config comes from `.env` (gitignored). Two database accounts, and they are not
interchangeable: `DATABASE_URL` is the owner — migrations, scripts, eval, and the
worker, all of which are cross-user by design. `APP_DATABASE_URL` is the API's, a
restricted role that RLS confines to one person's rows. Leave it empty and the API
falls back to the owner with a warning; point the *worker* at it and the worker
refuses to start, because it would otherwise sit there seeing an empty queue
forever. `REDIS_URL` may be empty — the checkpointer
falls back to in-process and the SSE progress stream is disabled, but spans still
reach Postgres so cost accounting and the budget breaker keep working.

## Pull requests

`main` is protected; every change lands through a PR. See the `create-pr` skill for
the full flow, the squash-merge rebase trap, and MCP authentication.

## Data sources

Adopted: Domain API, Victorian Property Sales Report, City of Melbourne Open Data.

**Never fetch `realestate.com.au` or `property.com.au` programmatically.**
Their ToS forbids automated access, the sites are behind Kasada, and REA has
litigated against scrapers ([`document/design/01-data-sources.md`](document/design/01-data-sources.md) §2.2).
Listing pages saved manually by a human in a browser are fine to parse —
`scripts/parse_rea_saved.py` only ever reads local files. Saved pages stay out of
git (`data/rea-raw/` is ignored); do not commit third-party listing content.

## Conventions

- **SQLAlchemy defines tables; queries are raw asyncpg SQL.** A consequence people
  miss: `default=` on a column is a Python-side ORM default and never fires. Use
  `server_default=` or the column is NULL on insert.
- **Model calls go through `InstrumentedAnthropic`**, never the raw SDK — that
  wrapper is where cost, tokens, and cache-hit attribution are recorded.
- **Structured output and tool loops must stream.** `max_tokens` above ~16k makes
  the SDK refuse a non-streaming request *before sending it*.
- **A closed set of values is an enum, never a bare string.** They live in
  `packages/contracts` as `StrEnum` — `ListingStatus`, `Lane`, `TerminalState`,
  `FavoriteStatus` — and everything downstream derives from there: the CHECK
  constraint (`_in_enum()` in `models.py`), the request/response models, the SQL
  parameters. A hand-written `IN ('a','b')` drifts from the enum in silence, and
  a stale one either rejects a legal write or quietly stops guarding an illegal
  one. Migrations are the one exception — they must stay self-contained, so they
  spell the values out; see `bluebower_contracts.favorites` for why.
- **A per-user query goes through `Repo.for_user()` or `as_user()`; a bare
  `pool.acquire()` is a system path.** The difference is the database role: the
  scoped ones switch to `bluebower_app`, where row-level security (migration 0015)
  confines every statement to one person's rows; a bare acquire stays the owner and
  bypasses the policies. That is why the system paths — migrations, scripts, eval,
  the worker asking *who has work*, the queue, telemetry — read as bare acquires:
  they are cross-user on purpose and can be counted at a glance. Forgetting to scope
  returns nothing rather than someone else's rows, which is the whole point.
- Numeric work stays in code; models explain the numbers, they do not compute them.
