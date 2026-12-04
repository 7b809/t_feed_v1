# Antigravity MCP: Upstox Option-Chain Analysis

This integration exposes the existing `upstox-option-chain-analysis` AlgoAI skill
to Antigravity through a local MCP server using the stdio transport.

## Architecture

```text
Antigravity
  -> local MCP stdio server
  -> algoai run upstox-option-chain-analysis
  -> existing skill launcher and token provider
  -> existing read-only Upstox GET requests
  -> structured JSON result
```

The MCP server does **not** call Upstox directly, implement a second token
provider, read MongoDB credentials, or receive credentials as tool arguments.
The existing AlgoAI launcher remains responsible for loading the current token
from the existing shared token provider. The bridge passes through the process
environment and never prints the environment, token, or raw stderr.

Only three tools are exposed:

- `analyze_option_chain(index, expiry, window)`
- `get_supported_indices()`
- `get_supported_expiries()`

There are no order-placement, order-modification, cancellation, or account
mutation tools. Analysis output is rejected unless it explicitly contains
`"read_only": true`.

## Install on the Ubuntu AlgoAI host

Run these commands from the repository checkout:

```bash
cd ~/TheProjects/novag7/algoapp

python3 -m venv .venv-mcp
.venv-mcp/bin/python -m pip install --upgrade pip
.venv-mcp/bin/python -m pip install -r .agents/skills/upstox-option-chain-analysis/mcp-requirements.txt
```

Confirm the existing launcher path:

```bash
test -x /home/ubuntu/.local/bin/algoai && echo "AlgoAI launcher found"
```

If the launcher is installed elsewhere, update `ALGOAI_BIN` in the MCP
configuration below. Do not put the Upstox token or MongoDB URI in this file.

## Configure Antigravity

Antigravity supports local stdio MCP servers. For a project-scoped connection,
copy the example configuration to the active workspace config:

```bash
cd ~/TheProjects/novag7/algoapp
mkdir -p .agents
cp .agents/mcp_config.example.json .agents/mcp_config.json
```

The example contains the expected Ubuntu paths:

- Python: `/home/ubuntu/TheProjects/novag7/algoapp/.venv-mcp/bin/python`
- MCP server: `/home/ubuntu/TheProjects/novag7/algoapp/.agents/skills/upstox-option-chain-analysis/mcp_server.py`
- AlgoAI launcher: `/home/ubuntu/.local/bin/algoai`

If your checkout path differs, edit those three paths in
`.agents/mcp_config.json`.

Antigravity CLI reads workspace MCP configuration from
`<workspace>/.agents/mcp_config.json` and global configuration from
`~/.gemini/config/mcp_config.json`. The workspace configuration is preferred
for this project so the integration is enabled only in this checkout.

Restart/reload the Antigravity MCP connections (or open `/mcp` in Antigravity
CLI) and confirm that `upstox-option-chain` is connected.

## Example tool calls

Use the MCP tool `analyze_option_chain` with:

```json
{
  "index": "NIFTY",
  "expiry": "current_week",
  "window": 12
}
```

Other supported indices: `BANKNIFTY`, `MIDCPNIFTY`, and `SENSEX`.

Supported expiry aliases:

- `nearest`
- `current_week`
- `next_week`
- `far_week`
- `current_month`
- `next_month`
- `far_month`

An explicit `YYYY-MM-DD` expiry is also accepted. Strike window must be an
integer from 1 through 50.

## Security and operational behavior

- MCP uses local stdio; no network listener or externally reachable port is
  opened by this integration.
- The bridge invokes the existing AlgoAI CLI with an argument list (not a shell
  command string).
- Authentication stays in the existing launcher/token-manager flow.
- Tool inputs cannot supply or override tokens, MongoDB URLs, arbitrary
  commands, script paths, or API URLs.
- Raw subprocess stderr is not returned to Antigravity.
- A result without `read_only: true` is rejected.
- A failed CLI invocation returns a structured error rather than fabricated
  market data.
- The analysis is a read-only snapshot. It does not submit or execute trades.

## Troubleshooting

1. Check that the configured Python executable exists and that the MCP
   dependency was installed into that virtual environment.
2. Check that `ALGOAI_BIN` points to the existing executable AlgoAI launcher.
3. From the repository root, run the existing CLI command directly:

   ```bash
   /home/ubuntu/.local/bin/algoai run upstox-option-chain-analysis \
     --result-format json \
     --script-args-json '["--index","NIFTY","--expiry","current_week","--window","12"]'
   ```

4. Inspect Antigravity's MCP connection logs. Do not paste tokens, MongoDB
   connection strings, or complete environment dumps into logs or chat.
