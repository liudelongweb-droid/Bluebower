---
name: create-pr
description: Commit the current work and open a pull request against main on Azure DevOps. Use whenever the user asks to push, commit, ship, or raise a PR — main is a protected branch, so a direct push always fails and a PR is the only path.
---

# Creating a pull request

`main` is **protected** on this repo. A direct push is rejected with:

```
TF402455: Pushes to this branch are not permitted; you must use a pull request to update this branch.
```

So every change lands through a PR. Never try `git push origin HEAD:main` and report
failure — go straight to the PR flow below.

## Repository facts

| | |
|---|---|
| Host | Azure DevOps (`dev.azure.com`) |
| Organization | `DemoProjects2026` |
| Project | `BlueBower` |
| Repository | `BlueBower` |
| Default branch | `main` (protected) |
| Merge style | **Squash** — see "After a merge" below |

## Title and language

**The PR title is the commit subject, prefix and all** — `fix: a sold price is not
an asking price`, not `A sold price is not an asking price`. Squash-merging puts it
straight into `main` as `Merged PR 39: fix: …`, so dropping the prefix there is what
makes `git log main` unscannable by change type while every branch commit carries
one. Same vocabulary as the commits: `feat:` · `fix:` · `docs:` · `chore:` ·
`refactor:` · `test:`.

Keep it a sentence about the outcome, not a component name — `feat: the worker stays
up and consumes` says what changed for the reader; `feat: worker improvements` does
not.

**PR titles, PR descriptions, and commit messages are English.** No CJK characters.
See `CLAUDE.md` for the project-wide rule; a `commit-msg` hook and a CI job enforce
the commit-message half mechanically. **Nothing enforces the title** — the ADO API
accepts anything, so this is a convention you have to hold yourself to.

Write the description as prose that explains *why*, not a changelog of *what* — the
diff already says what changed. Lead with the outcome. Call out anything a reviewer
would otherwise have to rediscover: non-obvious constraints, failure modes you hit,
decisions that look arbitrary without context.

## Steps

### 1. Check the working tree and branch state

```bash
git status --short
git fetch origin --prune
git log --oneline origin/main..HEAD    # what this PR would contain
git log --oneline HEAD..origin/main    # what you are missing
```

**Before committing, confirm no secrets are staged.** `.env` is gitignored; verify
with `git check-ignore -v .env`. Saved third-party pages (`data/rea-raw/`) are
gitignored too — they must never be committed.

### 2. Rebase onto `origin/main` if you are behind

`main` merges are **squashed**, so after your previous PR merges, your local commits
still exist as distinct objects while `main` has one squashed commit containing the
same content. Rebasing normally would replay commits whose content is already there.

Replay only the commits *after* the last already-merged one:

```bash
git rebase --onto origin/main <last-already-merged-sha> HEAD
```

⚠️ `git rebase --onto ... HEAD` can leave you on a **detached HEAD**. Check with
`git branch --show-current` afterwards; if empty, move the branch pointer:

```bash
git branch -f <branch> HEAD && git checkout <branch>
```

⚠️ **Never run `git reset --hard` without first confirming which branch you are on.**
A `git checkout` that aborts (because of uncommitted changes) leaves you on the old
branch, and a following `reset --hard` then rewrites *that* branch instead.

### 3. Commit

Branch naming: `feat/<topic>`, `fix/<topic>`, `chore/<topic>`.

```bash
git checkout -b feat/<topic> origin/main   # or commit on the existing branch
git add -A
git commit -F- <<'EOF'
<type>: <english subject line>

<English body: why, not what. Wrap at ~80 columns.>

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
EOF
```

### 4. Push

```bash
git push -u origin <branch>
```

### 5. Open the PR

**Preferred — the Azure DevOps MCP server**, if its tools are loaded. Call
`repo_pull_request_write`:

```json
{
  "action": "create",
  "project": "BlueBower",
  "repositoryId": "BlueBower",
  "sourceRefName": "refs/heads/<branch>",
  "targetRefName": "refs/heads/main",
  "title": "<type>: <english subject, same as the commit>",
  "description": "<english markdown, max 4000 chars>",
  "isDraft": false
}
```

`description` is capped at **4000 characters** — truncate before sending, or the
call is rejected.

Two enum details the schema does not make obvious:

- `repo_pull_request` (read) takes `action: get | list | list_by_commits`.
- Its `status` values are **capitalised**: `Active`, `Abandoned`, `Completed`,
  `NotSet`, `All`. Lowercase `active` is rejected — loudly, at least.

**Fallback — the MCP tools are not loaded.** Do not just hand the user a link if a
PAT is available; drive the server over stdio yourself. See
`references/manual-mcp.md` in this skill directory for a working script and the
exact JSON-RPC handshake.

**Last resort** — no PAT available. Give the user the link:

```
https://dev.azure.com/DemoProjects2026/BlueBower/_git/BlueBower/pullrequestcreate?sourceRef=<branch>&targetRef=main
```

## Authentication

The MCP server is configured in `.mcp.json` with `-a pat`. Three things people get
wrong:

1. **`PERSONAL_ACCESS_TOKEN` must be `base64(":" + PAT)`** — with a **leading colon**.
   `dist/index.js` decodes it, splits on `:`, and drops the first field, so plain
   `base64(PAT)` silently eats the token's first segment and auth fails with no
   useful error.
2. **Entra auth (`-a azcli` / `-a interactive`) does not work on this org.** It is
   backed by a personal Microsoft account, so Entra identities never materialize
   (`AadUserStateException`), and the MCP server's app registration rejects personal
   accounts outright. PAT is the only working method here.
3. **Valid domains are `repositories`, `pipelines`, `work`** — `builds` is not a
   domain name; passing it is silently dropped with one line on stderr.

### Where the PAT lives

`.mcp.json` reads `${PERSONAL_ACCESS_TOKEN:-}` from the **environment**, and Claude
Code does not load `.env` before spawning MCP servers. So a PAT sitting in `.env`
leaves the server with an empty string, and it exits during startup:

```
pat: PERSONAL_ACCESS_TOKEN environment variable is not set or empty
Fatal error in main() ... server exited 1
```

No tools ever register, which looks identical to "the MCP server is not configured".
The `:-` default is what makes it silent. To tell the two apart, run the probe in
`references/manual-mcp.md` — `tools/list` answers before the PAT is validated, so a
successful listing means the package downloaded and the server started, and the
problem is purely auth.

Two ways to supply it:

- **User-level environment variable** (survives restarts, makes the in-session MCP
  tools work — preferred):
  ```powershell
  $pat = '<the PAT>'
  setx PERSONAL_ACCESS_TOKEN ([Convert]::ToBase64String(
      [Text.Encoding]::UTF8.GetBytes(":" + $pat)))
  ```
  Restart Claude Code afterwards.
- **`AZURE_DEVOPS_PAT` in `.env`** (gitignored) — the in-session MCP tools stay
  unavailable, but the stdio fallback can read it per invocation. Store the **raw**
  PAT; the encoding belongs in the caller, so the leading colon is in exactly one
  place:
  ```bash
  PAT=$(grep '^AZURE_DEVOPS_PAT=' .env | cut -d= -f2- | tr -d '\r\n')
  export PERSONAL_ACCESS_TOKEN=$(printf ':%s' "$PAT" | base64 -w0)
  unset PAT
  ```
  `tr -d '\r\n'` is not optional on Windows — a trailing CR corrupts the base64 and
  auth fails with the same unhelpful 401 as a missing colon.

Never echo either value. A correctly encoded token is roughly `4/3` the length of
the raw PAT (84 → 116), which is enough to sanity-check without printing it.

## After a merge

`main` moves forward with a **squashed** commit. Sync and clean up:

```bash
git checkout main && git pull
git branch -d <merged-branch>
```

The remote branch is deleted automatically by the merge.

## Common failures

| Symptom | Cause |
|---|---|
| `TF402455` | Direct push to `main`. Use a PR. |
| `Updates were rejected because a pushed branch tip is behind` | `main` moved (a PR merged). Fetch and rebase per step 2. |
| `Failed request: (401)` | `PERSONAL_ACCESS_TOKEN` unset or missing the leading colon. |
| `Identity ... has not been materialized` | Using Entra auth. Switch to `-a pat`. |
| PR create returns a validation error | `description` over 4000 chars. |
