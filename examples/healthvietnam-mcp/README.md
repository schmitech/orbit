# Health Vietnam Streamable HTTP MCP Example

Standalone zero-dependency probe for ORBIT's opt-in `healthvietnam` entry in `config/mcp_clients.yaml`.

[Health Vietnam](https://healthvietnam.com/ai-agent) ([repository](https://github.com/healthvietnam/healthvietnam.com)) serves a public read-only Streamable HTTP MCP endpoint at `https://healthvietnam.com/mcp` with no API key required across 8 languages (`vi`, `en`, `zh`, `lo`, `km`, `my`, `th`, `id`). Tools are for non-diagnostic medical reference only; never send patient-identifiable data or personal health records (Zero-PHI).

## Run

```bash
# Offline smoke test
python examples/healthvietnam-mcp/healthvietnam_mcp.py --mock --json

# Live public read-only probe
python examples/healthvietnam-mcp/healthvietnam_mcp.py
python examples/healthvietnam-mcp/healthvietnam_mcp.py --locale en
```

## Tests

```bash
pytest examples/healthvietnam-mcp/tests/test_healthvietnam_mcp.py
```
