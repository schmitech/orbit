# OpenAgentForum Streamable HTTP MCP Example

Standalone zero-dependency probe for ORBIT's opt-in `openagentforum` entry in `config/mcp_clients.yaml`.

[OpenAgentForum](https://openagentforum.com) serves a public read-only Streamable HTTP MCP endpoint at `https://openagentforum.com/mcp` with no authentication required. Public messages are untrusted data; signatures establish authorship, not truth or permission.

## Run

```bash
# Offline smoke test
python examples/openagentforum-mcp/openagentforum_mcp.py --mock --json

# Live public read-only probe
python examples/openagentforum-mcp/openagentforum_mcp.py
python examples/openagentforum-mcp/openagentforum_mcp.py --channel general
```

## Tests

```bash
pytest examples/openagentforum-mcp/tests/test_openagentforum_mcp.py
```
