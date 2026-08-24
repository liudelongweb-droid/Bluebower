# Driving the Azure DevOps MCP server manually

Use this when the MCP tools are **not** loaded into the session (Claude Code was not
restarted after `.mcp.json` changed, or `PERSONAL_ACCESS_TOKEN` was not set when it
started) but a PAT is available. It talks to the same server over stdio, so the
result is identical to calling the MCP tool.

## Why a script and not `curl`

The server is a Node stdio process speaking JSON-RPC, not an HTTP endpoint. It needs
an `initialize` handshake and an `initialized` notification before it will accept a
`tools/call`.

## Do not go through `npx`

The obvious invocation — `spawn('C:\\nvm4w\\nodejs\\npx.cmd', [...], { shell: true })` —
**exits 0 immediately on this machine with no output at all**: no startup log, no
response to `initialize`, nothing on stderr. It is indistinguishable from a missing
PAT, and no amount of re-encoding the token fixes it. (The same `npx` command run
straight from the shell works fine, which makes it worse to diagnose.)

Spawn the server's entry point with `node` instead. `npx` has already cached the
package, so nothing needs downloading:

```js
const ENTRY = 'C:/Users/liude/AppData/Local/npm-cache/_npx/'
            + '38bc830389a22c8c/node_modules/@azure-devops/mcp/dist/index.js';
spawn(process.execPath, [ENTRY, 'DemoProjects2026', '-a', 'pat',
                         '-d', 'repositories'],
      { stdio: ['pipe', 'pipe', 'pipe'], env: process.env });
```

Find the hash directory once — it is stable — with:

```bash
find "$LOCALAPPDATA/npm-cache/_npx" -maxdepth 6 -name index.js -path "*azure-devops/mcp*"
```

If it is missing (cache evicted), run the `npx` command once from the shell to
repopulate it, then go back to spawning `node`.

`process.execPath` is the node binary already running the script, so no `PATH`
lookup and no `.cmd`. That also sidesteps the reason the old advice needed
`shell: true` at all: Node ≥18.20 / 20.12 / 22 refuses to `spawn()` a `.cmd` file
directly (the CVE-2024-27980 fix) and raises `EINVAL`.

**Timeouts still deserve a check before a retry.** Treat a `TIMEOUT` as *probably
nothing happened* rather than *certainly nothing happened* — verify, or risk a
duplicate PR:

```js
send({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: {
  name: 'repo_pull_request',
  arguments: { action: 'list', project: 'BlueBower',
               repositoryId: 'BlueBower', status: 'Active' },
}});
```

Azure DevOps rejects a second active PR for the same source/target pair, so a retry
that *succeeds* proves the first attempt created nothing. It is the retry that
*fails* with a duplicate error that tells you to go look. (Observed once: a call
timed out at 170 s and the listing came back empty — nothing had been created.)

## Script

Save to a scratch directory — **never commit it**, and never put the PAT inside it.
The PR description comes from a **file**, not from a string literal in the script:
markdown full of backticks and apostrophes fights with JS quoting, and every edit to
the script would otherwise mean retyping the description.

```js
const { spawn } = require('node:child_process');
const fs = require('node:fs');

const DESCRIPTION = fs.readFileSync(process.argv[2], 'utf8');
const BRANCH = process.argv[3];
const TITLE = process.argv[4];

const ENTRY = 'C:/Users/liude/AppData/Local/npm-cache/_npx/'
            + '38bc830389a22c8c/node_modules/@azure-devops/mcp/dist/index.js';

const child = spawn(
  process.execPath,
  [ENTRY, 'DemoProjects2026', '-a', 'pat', '-d', 'repositories'],
  { stdio: ['pipe', 'pipe', 'pipe'], env: process.env }
);

const send = (o) => child.stdin.write(JSON.stringify(o) + '
');
let buf = '';

child.stdout.on('data', (d) => {
  buf += d.toString();
  let i;
  while ((i = buf.indexOf('
')) !== -1) {
    const line = buf.slice(0, i).trim();
    buf = buf.slice(i + 1);
    if (!line) continue;
    let msg;
    try { msg = JSON.parse(line); } catch { continue; }

    if (msg.id === 1) {
      send({ jsonrpc: '2.0', method: 'notifications/initialized' });
      send({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: {
        name: 'repo_pull_request_write',
        arguments: {
          action: 'create',
          project: 'BlueBower',
          repositoryId: 'BlueBower',
          sourceRefName: `refs/heads/${BRANCH}`,
          targetRefName: 'refs/heads/main',
          title: TITLE,
          description: DESCRIPTION.slice(0, 3990),
          isDraft: false,
        },
      }});
    } else if (msg.id === 2) {
      console.log(JSON.stringify(msg.result ?? msg.error).slice(0, 600));
      child.kill();
      process.exit(0);
    }
  }
});

child.stderr.on('data', (d) => process.stderr.write('[stderr] ' + d));
child.on('exit', (c) => { console.log('server exited', c); process.exit(1); });

send({ jsonrpc: '2.0', id: 1, method: 'initialize', params: {
  protocolVersion: '2024-11-05', capabilities: {},
  clientInfo: { name: 'manual', version: '1.0' } } });

setTimeout(() => { console.log('TIMEOUT'); child.kill(); process.exit(1); }, 170000);
```

The server logs its startup line to **stderr**, so `[stderr] {"message":"Starting
Azure DevOps MCP Server",...}` appearing before the result is normal, not a warning.

## Running it

Pass the PAT through the environment, never as a literal in the script. From Git
Bash, reading the raw PAT out of `.env` (see the skill's Authentication section for
why it lives there):

```bash
PAT=$(grep '^AZURE_DEVOPS_PAT=' .env | cut -d= -f2- | tr -d '

')
export PERSONAL_ACCESS_TOKEN=$(printf ':%s' "$PAT" | base64 -w0)
unset PAT
cd "$SCRATCHPAD" && node create_pr.js "$SCRATCHPAD/pr_body.md"     feat/my-branch "feat: my english subject"
```

`tr -d '

'` is not optional on Windows — a trailing CR corrupts the base64 and
auth fails with the same unhelpful 401 as a missing colon. A correctly encoded token
is roughly `4/3` the length of the raw PAT (84 → 116), which is enough to
sanity-check without printing it.

From PowerShell, if that is the shell you are in:

```powershell
$pat = (Select-String '^AZURE_DEVOPS_PAT=' .env).Line -replace '^AZURE_DEVOPS_PAT=',''
$env:PERSONAL_ACCESS_TOKEN = [Convert]::ToBase64String(
    [Text.Encoding]::UTF8.GetBytes(":" + $pat.Trim()))
node create_pr.js pr_body.md feat/my-branch "feat: my english subject"
```

Use the `-replace`, not `.Substring(17)` — an off-by-one silently eats the first
character of the PAT and you get a 401 that looks like a permissions problem.

Do not pipe the run through `grep -v` to tidy the output — buffering can swallow the
result line and leave you unable to tell success from timeout.

A successful call returns `pullRequestId`; the PR is then at
`https://dev.azure.com/DemoProjects2026/BlueBower/_git/BlueBower/pullrequest/<id>`.

## Listing tools instead of creating a PR

Swap the `tools/call` for `{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}`.
Useful for checking which tools a domain set exposes — `tools/list` works before the
PAT is validated, so it also distinguishes "server did not start" from "auth failed".

The script above enables only `repositories`, which is all a PR needs; add
`pipelines work` to the `-d` list for the other domains. With all three the server
exposes 18 tools. The ones that matter here:

| Tool | Use |
|---|---|
| `repo_pull_request_write` | create / update a PR |
| `repo_pull_request` | `get` one, `list` them, `list_by_commits` |
| `repo_pull_request_thread_write` | PR comments |
| `repo_branch`, `repo_file`, `repo_search_commits` | read-side |

`tools/list` also returns each tool's `inputSchema`, which is faster than guessing
argument names — that is how the capitalised `status` enum turned up.
