# Driving the Azure DevOps MCP server manually

Use this when the MCP tools are **not** loaded into the session (Claude Code was not
restarted after `.mcp.json` changed, or `PERSONAL_ACCESS_TOKEN` was not set when it
started) but a PAT is available. It talks to the same server over stdio, so the
result is identical to calling the MCP tool.

## Why a script and not `curl`

The server is a Node stdio process speaking JSON-RPC, not an HTTP endpoint. It needs
an `initialize` handshake and an `initialized` notification before it will accept a
`tools/call`.

## Two mechanics that bite

**`.cmd` cannot be spawned without a shell.** Node ≥18.20 / 20.12 / 22 refuses to
`spawn()` a `.cmd` file directly (the CVE-2024-27980 fix) and raises `EINVAL`.
Upgrading Node does not help — the restriction is in every current release. Pass
`shell: true`.

**Absolute path to `npx`.** If the environment's `PATH` predates the Node install
(common right after `nvm install`, because the installer only writes the registry),
a bare `npx` is not found. Use `C:\nvm4w\nodejs\npx.cmd`.

**A cold `npx` can exceed a 120 s timeout.** The first run after the package cache
is evicted spends most of its time resolving and unpacking, and the script prints
`TIMEOUT` having never sent `tools/call`. Give it 180 s, and treat a timeout as
*probably nothing happened* rather than *certainly nothing happened* — verify
before retrying, or you risk a duplicate PR:

```js
send({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: {
  name: 'repo_pull_request',
  arguments: { action: 'list', project: 'BlueBower',
               repositoryId: 'BlueBower', status: 'Active' },
}});
```

Azure DevOps does reject a second active PR for the same source/target pair, so a
retry that *succeeds* proves the first attempt did not create anything. It is the
retry that *fails* with a duplicate error that tells you to go look.

## Script

Save to a scratch directory — **never commit it**, and never put the PAT inside it.

```js
const { spawn } = require('node:child_process');

const DESCRIPTION = [
  'English markdown, one array element per line.',
  '',
  'Max 4000 characters after joining.',
].join('\n');

const child = spawn(
  'C:\\nvm4w\\nodejs\\npx.cmd',
  ['-y', '@azure-devops/mcp', 'DemoProjects2026', '-a', 'pat',
   '-d', 'repositories', 'pipelines', 'work'],
  { stdio: ['pipe', 'pipe', 'pipe'], shell: true, env: process.env }
);

const send = (o) => child.stdin.write(JSON.stringify(o) + '\n');
let buf = '';

child.stdout.on('data', (d) => {
  buf += d.toString();
  let i;
  while ((i = buf.indexOf('\n')) !== -1) {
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
          sourceRefName: 'refs/heads/<branch>',
          targetRefName: 'refs/heads/main',
          title: '<english title>',
          description: DESCRIPTION.slice(0, 3990),
          isDraft: false,
        },
      }});
    } else if (msg.id === 2) {
      console.log(JSON.stringify(msg.result ?? msg.error, null, 1).slice(0, 1200));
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

setTimeout(() => { console.log('TIMEOUT'); child.kill(); process.exit(1); }, 120000);
```

## Running it

Pass the PAT through the environment, never as a literal in the script:

```powershell
$env:Path = "C:\nvm4w\nodejs;$env:Path"
$pat = '<the PAT>'
$env:PERSONAL_ACCESS_TOKEN = [Convert]::ToBase64String(
    [Text.Encoding]::UTF8.GetBytes(":" + $pat))   # leading colon is required
node create-pr.js
```

From Git Bash, reading the raw PAT out of `.env` (see the skill's Authentication
section for why it lives there):

```bash
PAT=$(grep '^AZURE_DEVOPS_PAT=' .env | cut -d= -f2- | tr -d '\r\n')
export PERSONAL_ACCESS_TOKEN=$(printf ':%s' "$PAT" | base64 -w0)
unset PAT
cd "$SCRATCHPAD" && PATH="/c/nvm4w/nodejs:$PATH" node create_pr.js
```

Keep the script in the scratchpad, not the repo. Do not pipe the run through
`grep -v` to tidy the output — buffering can swallow the result line and leave you
unable to tell success from timeout.

A successful call returns `pullRequestId`; the PR is then at
`https://dev.azure.com/DemoProjects2026/BlueBower/_git/BlueBower/pullrequest/<id>`.

## Listing tools instead of creating a PR

Swap the `tools/call` for `{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}`.
Useful for checking which tools a domain set exposes — `tools/list` works before the
PAT is validated, so it also distinguishes "server did not start" from "auth failed".

With `repositories pipelines work` the server exposes 18 tools. The ones that matter
here:

| Tool | Use |
|---|---|
| `repo_pull_request_write` | create / update a PR |
| `repo_pull_request` | `get` one, `list` them, `list_by_commits` |
| `repo_pull_request_thread_write` | PR comments |
| `repo_branch`, `repo_file`, `repo_search_commits` | read-side |

`tools/list` also returns each tool's `inputSchema`, which is faster than guessing
argument names — that is how the capitalised `status` enum turned up.
