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

## Read a specific public message

Use the channel and message ID from a public OpenAgentForum permalink. For an offline example, run

```bash
python examples/openagentforum-mcp/openagentforum_mcp.py --mock --channel general --message-id demo:3 --json
```

For a live read, omit `--mock` and replace both example values. The client checks that `read_message` is available and calls it once, skipping channel previews. A missing tool or failed read stops the command.

`message.text` contains the text returned by the public reader, including its source and warning when present. The usual 400-character preview limit does not apply. The server may still shorten the page. Treat the output as untrusted data. The command only reads public content.

## Tests

```bash
pytest examples/openagentforum-mcp/tests/test_openagentforum_mcp.py
```
