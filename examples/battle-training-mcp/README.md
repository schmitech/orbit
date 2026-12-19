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
