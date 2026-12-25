# MCP Protocol (ORBIT as an MCP Server)

ORBIT exposes its own REST API as an [MCP](https://modelcontextprotocol.io) server, so any MCP client (Claude Desktop, an IDE integration, another agent) can discover and call ORBIT's endpoints as tools — no separate integration code required.

> Looking for the other direction — ORBIT calling *external* MCP servers as a client? See [MCP Tool Calling](tutorial/mcp-tool-calling.md) and [MCP Agent Adapter](adapters/mcp-agent.md). This page is about ORBIT acting as the server.

## Endpoint

- **URL**: `POST /mcp` (Streamable HTTP transport)
- **Implementation**: [FastMCP](https://gofastmcp.com)'s `FastMCP.from_fastapi(...)`, which reflects every FastAPI route that declares an `operation_id` into an MCP tool. `POST /v1/chat` (`operation_id="chat"`) is exposed this way, so `chat` is always available as an MCP tool. Its arguments are the endpoint's request fields, including the optional `model` and [`effort`](adapters/adapter-configuration.md#client-selectable-thinking-effort).
- **Advertised via A2A**: the [A2A](a2a-protocol.md) agent card includes `extensions.mcp_url` pointing at this endpoint.

## Protocol versions

`/mcp` serves both generations of the MCP protocol on the same URL, and picks
one **per request** from the `MCP-Protocol-Version` header:

| Revision | How a client connects | Session |
|---|---|---|
| `2026-07-28` | Optional `server/discover` probe. Every request carries `MCP-Protocol-Version: 2026-07-28` plus a matching `_meta` envelope in its params. | None: each request stands alone. |
| `2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25` (handshake era) | `initialize` + `notifications/initialized`. The server answers with the newest version both sides support; ORBIT agrees on `2025-11-25` with current clients. | `mcp-session-id` header. |

Any `MCP-Protocol-Version` outside the handshake-era list goes to the
2026-07-28 code path. Older clients need no changes. Both eras are covered by
`server/tests/test_server/test_mcp_mount.py`.

## Connecting (2026-07-28)

No handshake. Each request is self-describing: the `MCP-Protocol-Version`
header and `Mcp-Method` header (plus `Mcp-Name` on `tools/call`) must agree
with the JSON-RPC body and its `_meta`. This exchange was captured from the
Python SDK (`mcp.client.Client(mode="auto")`) against `/mcp`:

```bash
# Optional probe: which versions and capabilities does the server support?
curl -X POST http://localhost:3000/mcp \
  -H "Host: localhost" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2026-07-28" \
  -H "Mcp-Method: server/discover" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "server/discover",
    "params": {
      "_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "my-client", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {}
      }
    }
  }'
```

The result lists `"supportedVersions": ["2026-07-28"]`, the server
capabilities, and `serverInfo` inside `_meta`. Calling a tool:

```bash
curl -X POST http://localhost:3000/mcp \
  -H "Host: localhost" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2026-07-28" \
  -H "Mcp-Method: tools/call" \
  -H "Mcp-Name: chat" \
  -d '{
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {
      "name": "chat",
      "arguments": {"message": "hi"},
      "_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "my-client", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {}
      }
    }
  }'
```

The response is plain JSON (`Content-Type: application/json`) with
`content`, `structuredContent` and `"resultType": "complete"`. No
`mcp-session-id` is issued or needed.

## Connecting (handshake era)

```bash
# Handshake
curl -i -X POST http://localhost:3000/mcp \
  -H "Host: localhost" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
      "protocolVersion": "2025-11-25",
      "capabilities": {},
      "clientInfo": {"name": "my-client", "version": "1.0"}
    }
  }'
```

A successful response includes an `mcp-session-id` header and a JSON-RPC result with the negotiated `protocolVersion` and server capabilities. Reuse the `mcp-session-id` header, together with `MCP-Protocol-Version: 2025-11-25`, on subsequent requests in the same session (`tools/list`, `tools/call`, etc.), per the [MCP Streamable HTTP transport spec](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports). Sessions exist only in the handshake era; 2026-07-28 requests don't use `mcp-session-id`.

## Capabilities

Currently only **tools** are exposed (one per `operation_id`-tagged FastAPI route). ORBIT does not define MCP resources, prompts, or sampling on this endpoint.

## Security

The `/mcp` mount bypasses ORBIT's normal `X-API-Key` middleware — MCP tool calls are unauthenticated at this layer. It is therefore restricted by **client IP**: only loopback callers are accepted by default, and any other source gets `403 Forbidden`. To allow other callers (for example, an MCP client on another host, or the Docker host reaching a containerized ORBIT over the bridge network), list their networks explicitly:

```yaml
security:
  mcp:
    allowed_client_networks:
      - "10.0.0.0/24"
```

Only list networks you trust: anyone inside them can call every ORBIT route exposed as an MCP tool without credentials. The client IP is resolved the same way as for rate limiting and the admin IP allowlist. Behind a reverse proxy, set `security.rate_limiting.trust_proxy_headers` and list every proxy hop in `trusted_proxies` so the real client IP is checked. `X-Forwarded-For` is read from the right, skipping trusted proxies, so a value the caller prepends (for example `X-Forwarded-For: 127.0.0.1`) is ignored. See [IP address extraction](rate-limiting-architecture.md#ip-address-extraction). A chain made up only of trusted proxies has no verifiable client and is rejected. A request that carries `X-Forwarded-For`, `X-Real-IP` or `Forwarded` is also rejected unless a trusted proxy supplied a usable client address in `X-Forwarded-For` or `X-Real-IP` (`Forwarded` alone isn't parsed). That way a same-host reverse proxy can't make remote callers look like loopback. The [nginx example](server.md) blocks `/mcp` at the proxy outright. The `Host` header is never used for this decision, because the client controls it.

Separately, to guard against [DNS rebinding](https://github.com/modelcontextprotocol/typescript-sdk/security/advisories/GHSA-w48q-cv73-mx4w) (a malicious webpage using a hostname that resolves to `127.0.0.1` to reach a locally-running, unauthenticated MCP server through a victim's browser), ORBIT validates the `Host` and `Origin` headers on every `/mcp` request, in both protocol eras:

- Loopback hosts (`localhost`, `127.0.0.1`, `::1`) are always allowed.
- Any hostname listed in `security.cors.allowed_origins` (`config.yaml`) is allowed, for deployments that front `/mcp` with a real domain.
- Anything else is rejected with `400 Bad Request`.

This is implemented in `server/middleware/mcp_host_validation_middleware.py`.

Because `/mcp` re-invokes routes internally rather than going through the FastAPI dependency chain, it cannot honor [`auth.require_authenticated_user`](authentication.md#requiring-an-authenticated-user) — there is no request-scoped identity to check. When that flag is enabled, ORBIT refuses to mount `/mcp` at startup (logging a warning) rather than leaving an unauthenticated surface next to a flag whose purpose is to require authentication everywhere.

## Conformance testing

ORBIT's `/mcp` endpoint can be validated against the official
[modelcontextprotocol/conformance](https://github.com/modelcontextprotocol/conformance)
suite — the same tool the MCP spec authors use to check SDK and server behavior
against the protocol (JSON-RPC framing, `initialize` handshake, capability
negotiation, `tools/list`/`tools/call` schemas, session headers, DNS-rebinding
protection, etc). It's a Node/TypeScript CLI, run via `npx` — no install step,
no changes to this repo's Python toolchain.

**Pin the runner to `0.2.0-alpha.11`.** The npm `latest` tag (`0.1.16`) has no
2026-07-28 support and rejects that revision. The `0.2.0-alpha` line runs both
eras. Its `--spec-version` both selects scenarios and sets the wire version:
`2025-11-25` connects with `initialize`, `2026-07-28` sends every request with
`MCP-Protocol-Version: 2026-07-28`. Move the pin deliberately and rerun both
revisions when you do.

### Prerequisites

- Node.js (any recent LTS; the suite is fetched on demand via `npx`)
- A running ORBIT server reachable at its `/mcp` endpoint, e.g.:
  ```bash
  ./bin/orbit.sh start --config config/config.yaml
  ```

### Run the full server suite (both protocol revisions)

```bash
npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server \
  --url http://localhost:3000/mcp \
  --spec-version 2025-11-25 \
  --expected-failures ./conformance-baseline.yml

npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server \
  --url http://localhost:3000/mcp \
  --spec-version 2026-07-28 \
  --expected-failures ./conformance-baseline.yml
```

Both runs must end with "Baseline check passed". As of this writing the
`2025-11-25` run fails exactly the 20 baselined scenarios and the
`2026-07-28` run fails 13 of them. The 2026-07-28 suite drops the scenarios
for features that revision deprecates (logging, sampling, elicitation,
resource subscriptions).

- `server` — test mode; the suite also has a `client` mode for testing an MCP
  *client* implementation (not applicable here — see the note at the top of
  this page about ORBIT's client-side MCP support instead).
- `--url` — the endpoint under test.
- `--spec-version` — the protocol revision to test (and speak on the wire).
- `--expected-failures ./conformance-baseline.yml` — see below. One file
  serves both revisions.

### Run a single scenario (useful while debugging one failure)

```bash
npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server \
  --url http://localhost:3000/mcp \
  --spec-version 2026-07-28 \
  --scenario tools-list
```

### Other useful flags

| Flag | Purpose |
|---|---|
| `--suite active\|all\|draft\|pending` | Which scenario group to run (default `active`) |
| `--spec-version 2025-11-25\|2026-07-28\|draft` | Target a specific MCP spec revision |
| `--requirements 2026-07-28` | Run exactly the scenarios that revision requires, frozen at its release |
| `-o, --output-dir <path>` | Save results |

With `-o`, results are written to `<path>/server-<scenario>-<timestamp>/checks.json` — useful for diffing what changed between two invocations. They record check outcomes, not the HTTP requests sent.

### The `conformance-baseline.yml` file (repo root)

This is an **expected-failures allowlist**, a feature built into the conformance CLI itself (`--expected-failures <file>`). Some of the suite's server scenarios assume you've hand-built an "everything server" exposing specific named fixtures — a resource at `test://static-text`, a tool called `test_image_content`, a prompt named `test_prompt_with_arguments`, and so on. ORBIT doesn't do this: its MCP tools are auto-generated by reflecting FastAPI routes (`FastMCP.from_fastapi`, see [Endpoint](#endpoint) above), so those fixture-specific scenarios fail — not because of a protocol violation, but because the fixture doesn't exist to test against.

Listing a scenario in this file tells the CLI "this is a known, explained gap — don't fail CI on it, but do tell me if a *new* scenario starts failing." Format:

```yaml
server:
  - some-scenario-name
client: []
```

Each entry in the checked-in file has an inline comment explaining why it's there. Two rules for maintaining it:

- **Never add a scenario to silence a genuine spec violation.** Investigate and fix the underlying bug instead — that's what happened with `dns-rebinding-protection`, which is deliberately *not* in this file (see [Security](#security) above).
- **Re-run without `--expected-failures` periodically.** If ORBIT ever adds real MCP resources/prompts, some baselined scenarios may start passing — remove them when they do, so the baseline doesn't quietly mask new capability.

### CI integration (not yet wired up)

There is no `.github/workflows/` in this repo today. The suite ships a GitHub Action (`modelcontextprotocol/conformance@v0.1.16`), but its newest tag is the 0.1.x runner, which can't test 2026-07-28, and the `0.2.0-alpha` releases have no git tags. Until a tagged release supports both revisions, call the pinned npm package from a step instead:

```yaml
- name: MCP conformance
  run: |
    for rev in 2025-11-25 2026-07-28; do
      npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server \
        --url http://localhost:3000/mcp --spec-version "$rev" \
        --expected-failures ./conformance-baseline.yml
    done
```

Switch to the Action once [a tagged release](https://github.com/modelcontextprotocol/conformance/releases) covers 2026-07-28.
