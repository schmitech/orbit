"""
Handshake-only MCP server over stdio, for protocol-negotiation tests.

Speaks the 2025-11-25 `initialize` handshake and nothing newer, the way an
MCP server that predates the 2026-07-28 revision does. How it treats the
2026-07-28 `server/discover` probe is chosen on the command line:

  python mcp_stdio_legacy_server.py reject   # method-not-found, like a compliant legacy server
  python mcp_stdio_legacy_server.py ignore   # never answers (the case `protocol: legacy` is for)

Tools exposed: echo(message) -> message.

Hand-written JSON-RPC rather than an SDK server, because current SDK
servers all answer `server/discover`.
"""

import json
import sys

PROTOCOL_VERSION = "2025-11-25"

ECHO_TOOL = {
    "name": "echo",
    "description": "Return the message unchanged.",
    "inputSchema": {
        "type": "object",
        "properties": {"message": {"type": "string"}},
        "required": ["message"],
    },
}


def _reply(msg_id, result=None, error=None) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main() -> None:
    discover_mode = sys.argv[1] if len(sys.argv) > 1 else "reject"
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        msg_id = msg.get("id")
        if msg_id is None:
            continue  # notifications (e.g. notifications/initialized)
        if method == "server/discover":
            if discover_mode == "ignore":
                continue
            _reply(msg_id, error={"code": -32601, "message": "Method not found"})
        elif method == "initialize":
            _reply(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "orbit-stdio-legacy", "version": "1"},
            })
        elif method == "tools/list":
            _reply(msg_id, {"tools": [ECHO_TOOL]})
        elif method == "tools/call":
            args = (msg.get("params") or {}).get("arguments") or {}
            _reply(msg_id, {"content": [{"type": "text", "text": str(args.get("message", ""))}], "isError": False})
        else:
            _reply(msg_id, error={"code": -32601, "message": "Method not found"})


if __name__ == "__main__":
    main()
