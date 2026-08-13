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

A successful call returns `pullRequestId`; the PR is then at
`https://dev.azure.com/DemoProjects2026/BlueBower/_git/BlueBower/pullrequest/<id>`.

## Listing tools instead of creating a PR

Swap the `tools/call` for `{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}`.
Useful for checking which tools a domain set exposes — `tools/list` works before the
PAT is validated, so it also distinguishes "server did not start" from "auth failed".
