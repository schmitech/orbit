# battle.training Hosted MCP Example for ORBIT

This example verifies ORBIT's opt-in `battle-training` entry in `config/mcp_clients.yaml` against the hosted Streamable HTTP MCP endpoint (`https://api.battle.training/mcp`).

Read-only ladder and match telemetry works without an API key. All tool calls in this script are constrained to an explicit read-only allowlist (`list_ladders`, `get_ladder`, `list_matches`).

## Quick Start

Run offline in mock mode (no network calls):

```bash
python examples/battle-training-mcp/battle_training_mcp.py --mock --json
```

Run a live read-only probe against `https://api.battle.training/mcp`:

```bash
python examples/battle-training-mcp/battle_training_mcp.py --limit 3
```

Run the unit tests:

```bash
pytest examples/battle-training-mcp/tests/test_battle_training_mcp.py
```

If a tool returns `isError: true`, the probe exits with status 1 and names
the failed tool on stderr. It leaves stdout empty, including in `--json`
mode, so a failed read cannot be mistaken for a successful telemetry sample.

### Optional read-only telemetry flags

- Passing `--bot <name>` also queries `get_bot` when advertised by the server.
- Passing `--live` also queries `get_live` for active arena matches.
- SSE responses are matched by JSON-RPC `id` so trailing notifications cannot overwrite replies, and HTTP responses are capped at 1 MiB.
