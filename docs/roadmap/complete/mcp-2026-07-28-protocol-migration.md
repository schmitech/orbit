# MCP 2026-07-28 Protocol Migration

## Summary

MCP spec revisions are identified by date, not by a semantic version. The
revision released in summer 2026 is **`2026-07-28`**. Its headline change is
that the `initialize` handshake is gone: a client probes the server with
`server/discover`, and every request carries its own versioned `_meta`
envelope (no session-wide negotiation). It also deprecates `roots`,
server-initiated `sampling`, and `logging/setLevel` (SEP-2577).

ORBIT already depends on SDKs that implement it —
`install/dependencies.toml:55-56` pins `fastmcp>=4.2.6` and `mcp>=2.3.0`
(`mcp.types.LATEST_PROTOCOL_VERSION == "2026-07-28"`). (The "2.x" in `mcp`
2.3.0 is the Python SDK's package version, not a protocol version.) Where
ORBIT actually stands today:

| Side | Code | Protocol in use today |
|---|---|---|
| ORBIT as MCP **server** (`/mcp`) | `FastMCP.from_fastapi(...).http_app(path="/mcp")`, `server/inference_server.py:171-174` | **Both eras, verified (Phase 0) and pinned by tests (Phase 1).** The SDK's `StreamableHTTPSessionManager._handle_request` sends any request whose `MCP-Protocol-Version` header is outside `HANDSHAKE_PROTOCOL_VERSIONS` to `handle_modern_request`. Phase 0 confirmed it against a running ORBIT, through its full middleware stack: both conformance runs pass on the existing baseline, and the SDK `Client` negotiates `2025-11-25` in `legacy` mode and `2026-07-28` in `auto` mode. See [Phase 0 results](#phase-0-results-2026-12-07) and [Phase 1 results](#phase-1-results-2026-12-07). |
| ORBIT as MCP **client** (`mcp-agent`, opportunistic `mcp_tools`, admin test-connection) | `mcp.client.Client(transport, mode=<protocol>)` in `MCPClientManager._create_connection` | **Both eras (Phase 2).** `protocol: auto` (default) negotiates `2026-07-28` and falls back to the handshake; `protocol: legacy` sends `initialize` directly. Before Phase 2 this was `ClientSession.initialize()`, capped at `2025-11-25`. See [Phase 2 results](#phase-2-results-2026-12-07). |
| CLI OAuth login | `mcp.client.Client(transport, mode=<protocol>)` in `MCPLoginCommand._login` | **Both eras (Phase 3).** Uses the same `protocol` setting as the server, so a `legacy` server is never probed. Before Phase 3 this was `session.initialize()`, handshake only. |
| Sample CRM server (`examples/mcp-server`) | `@modelcontextprotocol/sdk` `^1.23.0` (1.29.0 installed) | Handshake only, kept on purpose (Phase 4). It rejects the probe with `400 Unsupported protocol version`, and ORBIT falls back to `2025-11-25`. |

This roadmap brings both directions onto 2026-07-28 **while keeping
handshake-era interoperability**: older clients must keep working against
`/mcp`, and ORBIT must keep connecting to MCP servers that have not upgraded.
Nothing is removed. Every connection simply uses the newest version both
sides support.

**Scope.** Protocol-version negotiation and its knock-on effects only.
ORBIT's MCP feature surface (tools only on the server side, no resources,
prompts, or sampling) stays the same.

Reference: `docs/mcp_protocol.md` (server), `docs/adapters/mcp-agent.md` and
`docs/tutorial/mcp-tool-calling.md` (client), `conformance-baseline.yml`,
SDK internals cited below under
`venv/lib/python3.12/site-packages/mcp/`.

---

## Phase 0 — Measure the baseline against a real ORBIT

Pure measurement, no code changes. Its output decides how much of Phase 1 is
"lock in with tests" and how much is "fix."

- Start ORBIT (`./bin/orbit.sh start --config config/config.yaml`) and run the
  conformance suite twice, saving both result sets. Use **one pinned runner
  that speaks both wire versions** for both runs, and name the spec revision
  on each:
  ```bash
  npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server --url http://localhost:3000/mcp \
    --spec-version 2025-11-25 --expected-failures ./conformance-baseline.yml   # handshake era
  npx @modelcontextprotocol/conformance@0.2.0-alpha.11 server --url http://localhost:3000/mcp \
    --spec-version 2026-07-28                                                  # modern era, no baseline yet
  ```
  **Why not `latest` (0.1.16):** its bundle contains no `2026-07-28` at all,
  so it rejects that revision as an unknown spec version. `--spec-version`
  there filters which scenarios run; it does not select the wire version. The
  `0.2.0-alpha` line adds the modern runner, and `0.2.0-alpha.11` includes
  `2026-07-28`. (`0.2.0-alpha.12` is the current `alpha` tag. Moving the pin
  forward is fine, but change it deliberately and rerun both eras.)
- **Verify the wire version of each run** rather than trusting the flag:
  the `2025-11-25` run must open with `initialize`. The `2026-07-28` run must
  contain no `initialize`, and every request in it must carry
  `MCP-Protocol-Version: 2026-07-28`. (Phase 0 found that the modern runner
  sends requests directly with the header. It calls `server/discover` only in
  the `dns-rebinding-protection` scenario, so "opens with `server/discover`"
  is the wrong test.) The runner's `-o <dir>` `checks.json` files don't record
  requests. Capture them with a logging proxy in front of `/mcp` instead.
- **Recheck the legacy baseline on the same runner.** The existing
  `conformance-baseline.yml` was built with an unpinned 0.1.x runner and no
  explicit revision. If the pinned `2025-11-25` run disagrees with it, fix the
  baseline in this phase before treating it as the reference. Update
  `docs/mcp_protocol.md`'s commands and its GitHub Action pin
  (`modelcontextprotocol/conformance@v0.1.16`) to the same runner in Phase 1.
- For the 2026-07-28 run, sort every failure into one of the existing
  baseline's categories ("fixture doesn't exist" — e.g. `test://static-text`)
  or "genuine protocol gap." Record the list in this roadmap under Phase 1 —
  do not guess scenario names ahead of the run.
- Repeat the standalone probe (handshake `initialize()` vs `discover()`,
  then `list_tools` + `call_tool`) against the real server, with
  `Host: localhost`, to confirm `McpHostValidationMiddleware`
  (`server/middleware/mcp_host_validation_middleware.py`) and the
  ETag/compression middlewares (`server/middleware/etag_middleware.py:45`
  lists `/mcp` as a streaming path) don't interfere with modern-era requests.

### Phase 0 results (2026-12-07)

**Status: done.** ORBIT was started with `config/config.yaml` and checked
with `@modelcontextprotocol/conformance@0.2.0-alpha.11` and `mcp` 2.3.0.
No genuine protocol gaps were found, so Phase 1 is tests and docs only.

| Run | Result | What was sent (logging proxy) |
|---|---|---|
| `--spec-version 2025-11-25 --expected-failures conformance-baseline.yml` | 45 passed, 20 failed. All 20 are in the baseline (exit 0). | 145 requests. Each session opens with `initialize` (no version header), and later requests carry `2025-11-25`. |
| `--spec-version 2026-07-28` | 27 passed, 13 failed (exit 1 without a baseline). | 23 requests, all with `MCP-Protocol-Version: 2026-07-28`. Zero `initialize`; 2 `server/discover`. |
| `--spec-version 2026-07-28 --expected-failures conformance-baseline.yml` | Same 13 failures. All are in the baseline (exit 0). | n/a |

- **Legacy baseline recheck:** the pinned run fails exactly the 20 scenarios
  in `conformance-baseline.yml`, no more and no fewer. The file needs no
  change.
- **2026-07-28 failures**, all in the "fixture doesn't exist" category and
  all already in the existing baseline:
  - `completion-complete`: Method not found.
  - `tools-call-image`, `tools-call-audio`, `tools-call-embedded-resource`,
    `tools-call-mixed-content`: no such fixture content.
  - `tools-call-with-progress`: no progress notifications.
  - `resources-read-text`, `resources-read-binary`,
    `resources-templates-read`: no `test://…` resources.
  - `prompts-get-simple`, `prompts-get-with-args`,
    `prompts-get-embedded-resource`, `prompts-get-with-image`: no `test_*`
    prompts.

  The 2026-07-28 suite drops the deprecated `tools-call-with-logging`,
  `tools-call-sampling`, `tools-call-elicitation`, `elicitation-*` and
  `resources-(un)subscribe` scenarios. Their failures therefore don't appear
  in this run.
- **Host validation on modern requests:** in `dns-rebinding-protection`, a
  `server/discover` with `Host: evil.example.com` and
  `MCP-Protocol-Version: 2026-07-28` was rejected with `400`. A
  `localhost` request with the same version was answered with `200`.
- **SDK probe** (`mcp.client.Client` on a custom `httpx2.AsyncClient` with
  request/response hooks, `Host: localhost:3000`):
  - `mode="legacy"`: `initialize` → `notifications/initialized` →
    `tools/list` (163 tools) → `tools/call health_check_health_get` returned
    `{"status":"ok"}`. Negotiated `2025-11-25`.
  - `mode="auto"`: `server/discover` → `tools/list` (163) → `tools/call`, the
    same result. Negotiated `2026-07-28`, with no `initialize`.
  - No `/mcp` response in either era carried an `ETag` or
    `Content-Encoding`. The ETag and compression middlewares leave `/mcp`
    alone.

## Phase 1 — Server: prove and pin dual-era support on `/mcp`

Assuming Phase 0 confirms the probe result, this phase is tests and docs. Any
genuine gap Phase 0 finds gets fixed here first.

- **Fixture first.** `server/tests/test_server/test_mcp_mount.py` patches
  `RouteConfigurator` (line 41), so the app under test has no real `chat`
  route and `from_fastapi` has nothing to reflect. Give the fixture a
  deterministic stub route with `operation_id="chat"` that returns a fixed
  body. The tests below then assert that a specific tool is listed and that
  calling it returns a known result, instead of only checking that a mount
  exists.
- **Tests** (extend `server/tests/test_server/test_mcp_mount.py`):
  - Handshake client (`session.initialize()`) negotiates `2025-11-25`, lists
    the `chat` tool, calls it.
  - Modern client (`session.discover()`) gets `2026-07-28` in
    `supported_versions`, lists and calls the same tool.
  - **Security parity:** a modern-era request with a non-allowed `Host`
    (and one with a hostile `Origin`) is rejected with `400`, exactly like a
    handshake request. The SDK sends modern requests down a separate code
    path (`handle_modern_request`). ORBIT's host check sits in front of the
    mount, so it should apply to both eras. Pin that with a test rather than
    assume it.
  - With `auth.require_authenticated_user: true`, `/mcp` stays unmounted for
    both eras (existing behavior, `docs/mcp_protocol.md#security`). Extend the
    current test only if it currently probes with a handshake request alone.
- **Conformance baseline:** no new file. Phase 0 showed that the 2026-07-28
  run's failures are a subset of `conformance-baseline.yml`, and the runner
  accepts that file for both revisions. Update only its header `Usage:` line
  to the pinned runner and the two `--spec-version` commands. If a later
  runner adds a 2026-07-28-only fixture scenario, add the entry to the same
  file with the usual justification comment. Never baseline a genuine
  violation.
- **Docs** (`docs/mcp_protocol.md`):
  - New "Protocol versions" section: `/mcp` serves `2026-07-28` (via
    `server/discover`) and the handshake versions `2024-11-05` through
    `2025-11-25`. The version is chosen per request, from the
    `MCP-Protocol-Version` header.
  - Add a 2026-07-28 wire example next to the existing handshake example: a
    `server/discover` call, then a `tools/call` that shows the per-request
    `_meta` envelope **and** the HTTP headers that must match it
    (`MCP-Protocol-Version`, plus any `x-mcp-header`-derived headers).
    Capture it from a real exchange (an httpx request hook on a test client,
    as in Phase 2's tests) rather than writing it from the spec by hand, so
    the example is byte-accurate.
    Bump the handshake example's `protocolVersion` from `2025-06-18`
    (`docs/mcp_protocol.md:26`) to `2025-11-25`, the version ORBIT actually
    agrees on.
  - The "reuse `mcp-session-id`" guidance (`docs/mcp_protocol.md:33`) applies
    to the handshake era only. Say so.
  - "Conformance testing": document both runs.

### Phase 1 results (2026-12-07)

**Status: done.** No server code changed; Phase 0 found nothing to fix.

- **Fixture:** `_build_server` in `server/tests/test_server/test_mcp_mount.py`
  now gives the patched `RouteConfigurator` a stub `POST /v1/chat`
  (`operation_id="chat"`) that returns `{"reply": "echo: <message>"}`.
- **Tests added** (`test_mcp_mount.py`, 10 tests total, all passing):
  - `TestMCPProtocolVersions`: the SDK `Client` runs against the real app
    served by uvicorn on a free port. An in-process ASGI transport buffers
    responses and would hang the handshake client's standalone SSE `GET`.
    `mode="legacy"` must negotiate `2025-11-25` with `initialize` first.
    `mode="auto"` must negotiate `2026-07-28` with `server/discover` first and
    no `initialize`. Both must list `chat` and get `echo: hi` back from it.
  - `TestMCPHostValidation`: modern-era (`server/discover` +
    `MCP-Protocol-Version: 2026-07-28`) copies of the Host/Origin tests. A
    hostile `Host` or `Origin` returns `400`, and `127.0.0.1:3000` returns
    `200`. The allowed case proves that the rejections come from the host
    check, not from a malformed request.
  - `TestMCPMountDisabledByAuth`: with `auth.require_authenticated_user: true`,
    `mcp_app` is `None` and both an `initialize` and a `server/discover`
    request get `404`. The existing `test_mcp_auth_policy.py` covered only
    hot reload, against a stand-in app.
- **Conformance baseline:** unchanged apart from the header `Usage:` lines
  (pinned runner, both `--spec-version` runs).
- **`docs/mcp_protocol.md`:**
  - New "Protocol versions" section.
  - A 2026-07-28 curl example (`server/discover`, `tools/call` with `_meta`,
    `Mcp-Method`, `Mcp-Name`), taken from an SDK capture and run as written
    against the test app.
  - The handshake example is bumped to `2025-11-25`, and the docs now state
    that `mcp-session-id` applies to the handshake era only.
  - The conformance commands are pinned to `0.2.0-alpha.11` for both
    revisions.
  - The flag table is fixed: `0.2.0-alpha.11` has no `--timeout`, and results
    are written only with `-o`.
  - The CI snippet uses `npx` with the pinned version, because the GitHub
    Action's newest tag is `v0.1.16` and the 0.2.0 alphas have no git tags.
- **Noticed, not changed:** the `discover` result advertises `logging`,
  `prompts` and `resources` capabilities (with `subscribe: true`, while the
  handshake result says `false`). These are fastmcp defaults, and ORBIT
  defines none of them. The "Capabilities" section of `mcp_protocol.md`
  ("only tools") still describes what is actually served.

## Phase 2 — Client: negotiate 2026-07-28 with automatic fallback

The real migration. Change `MCPClientManager._create_connection`
(`server/services/mcp_client_service.py:720-722`) from an unconditional
`ClientSession.initialize()` to "probe `server/discover`, fall back to the
handshake." **Do not switch outbound connections to this by default until
gates 2a–2c below pass.**

**Approach: the public `mcp.client.Client` in `mode="auto"`, wrapped around
ORBIT's own transport.** `Client` accepts a user-supplied transport, so
ORBIT keeps building its HTTP stack exactly as it does today and hands it
over:

```python
http_client = ...  # unchanged: create_mcp_http_client(headers=..., auth=oauth_provider) + ORBIT's event hooks
client = await stack.enter_async_context(
    Client(streamable_http_client(url, http_client=http_client), mode="auto")
)
```

Verified against the installed SDK (`mcp` 2.3.0) with a standalone probe:
this negotiates `2026-07-28` against a `from_fastapi` server, and a request
hook on the supplied `http_client` saw every request (3 of 3, all stamped
`MCP-Protocol-Version: 2026-07-28`). So ORBIT's request/response logging
hooks, the `oauth_401_observed` signal, and the OAuth provider all stay on
the wire path. For stdio, `Client` accepts `StdioServerParameters` directly,
so the env-scrubbing in `_create_connection` carries over unchanged.

Why `Client` rather than calling `mcp.client._probe.negotiate_auto` on a raw
`ClientSession` (this plan's first draft):

- `_probe` is a private module. `Client(mode="auto")` is the public entry
  point for the same negotiation policy (`mcp/client/client.py:465`).
- `Client.call_tool()` recovers from `HEADER_MISMATCH` (`-32020`) on
  2026-07-28 connections: it re-lists tools and retries
  (`mcp/client/client.py:783-828`). A raw `ClientSession` does not. ORBIT
  needs that recovery because of its pooling; see gate 2c.

Integration points:

- **Pool:** `MCPConnection` holds the session as `Any`
  (`server/services/mcp_connection_pool.py:28`), and every pool op calls only
  `list_tools` and `call_tool`, which `Client` also provides. The pool itself
  shouldn't need to change. Confirm that `Client`'s context-manager
  lifecycle fits `MCPConnection`'s exit-stack teardown and `drain()`.
- **`instructions`:** read them from whichever negotiation result is set
  (discover or initialize; `DiscoverResult` also carries `instructions`) and
  pass them to `_record_server_instructions` unchanged.
- **Record the negotiated version** (`client.protocol_version`) per server,
  next to `_server_instructions`, and return it as `protocol_version` in the
  two admin MCP payloads that already return `instructions`
  (`server/routes/admin/mcp.py:733`, `:916`). That lets an operator answer
  "which protocol is ORBIT using with server X?" without reading code.
- **Comments:** update those that name `initialize` as the first request on
  the wire (`mcp_client_service.py:121`, around 631-635, 692).

### Gate 2a — OAuth refresh and CLI login, before adopting `Client`

The first request on the wire is now `server/discover`, sent through
`Client`'s lifecycle instead of ORBIT's direct `ClientSession` use. Before
anything else in this phase lands, prove these on the new path:

- An expired access token is refreshed through the `OAuthClientProvider`, and
  the refreshed token is persisted to `mcp_oauth_token_storage`.
- `_observe_oauth_401` still fires on a resource-endpoint 401 and only on
  that. It must not fire on a 401 from the token endpoint. The matcher is
  URL-based, so it should hold, but test it.
- The CLI login flow (Phase 3) completes end to end.

If any of these can't be made to work through `Client`, fall back to
`negotiate_auto` on a raw `ClientSession`. In that case, add a test that
imports `negotiate_auto` so an SDK bump that moves the private module fails
in CI, and implement `HEADER_MISMATCH` recovery in
`_call_tool_on_server` yourself (gate 2c).

### Gate 2b — Fallback timing (release gate)

ORBIT gives tool discovery `discovery_timeout: 5` seconds in total
(`mcp_client_service.py:124`, applied at `:560`). The SDK gives the
`server/discover` probe `DISCOVER_TIMEOUT_SECONDS = 10.0`
(`mcp/client/session.py:68`, `:748`) before it can fall back. A legacy server
that **ignores** the probe (no error, just never answers it) therefore loses
connectivity under ORBIT's budget, even if it would answer `initialize`
immediately. A server that **rejects** the probe quickly (method-not-found)
is fine, because the SDK falls back right away.

**Remedy: per-server override.** Add `protocol: auto | legacy` to server
entries in `config/mcp_clients.yaml` (default `auto`), plumbed through
`_OVERRIDABLE`. `legacy` maps to `Client(mode="legacy")`, which skips the
probe and sends `initialize` directly. Silent peers are expected to be rare: a
compliant legacy server answers an unknown method with an error, which `auto`
already handles.

**Pass conditions (all required)**, under ORBIT's real `discovery_timeout`:

1. **Rejected probe, `auto`:** a legacy server that rejects
   `server/discover` immediately connects at `2025-11-25` well inside 5 s,
   over HTTP **and** stdio.
2. **Silent probe, `legacy`:** a legacy server that never answers
   `server/discover` but answers `initialize` connects with
   `protocol: legacy` inside `discovery_timeout`, over HTTP **and** stdio.
3. **Silent probe, `auto`:** the same fixture in `auto` is **asserted to
   fail** within the budget, with a clear log line naming the server and
   suggesting `protocol: legacy`. This pins the known limitation so it can't
   change silently in either direction, and gives the operator a lead.
4. **CLI login:** `orbit mcp login` honors the same per-server `protocol`
   setting (Phase 3). Without that, an operator can't authenticate a server
   that needs `legacy`.
5. **Docs:** `docs/adapters/mcp-agent.md`, plus the comment for the key in
   `mcp_clients.yaml`, state the limitation plainly. In `auto` mode, a server
   that ignores `server/discover` without replying will not connect; set
   `protocol: legacy` for it.

**Not a fix:** raising `discovery_timeout` above 10 s. It would only hide a
slow fallback behind a slower startup for every server.

### Gate 2c — Modern tool calls on a fresh pooled connection

On 2026-07-28 connections, the SDK learns each tool's `x-mcp-header`
mappings from `tools/list` **on that session** (`_x_mcp_header_maps`,
`mcp/client/session.py:444`, populated around `:1301`). ORBIT discovers tools
on one session but can call them on another: `_call_tool_on_server`
(`mcp_client_service.py:842-856`) takes whichever pooled connection is free.
Pool growth, idle eviction, and the `retries=1` rebuild all produce a session
that never ran `tools/list`. That session sends a call without the required
headers, and the happy-path test still passes because it reuses one session.

Regression test: a test-server tool whose input schema declares an
`x-mcp-header` mapping. Discover it on connection A, force a fresh connection
B (`pool_size: 0`, or evict A), call the tool on B, and assert both that the
server received the header and that the call succeeded. With `Client`,
expect the first call on B to get `HEADER_MISMATCH` and recover through
`Client.call_tool`'s re-list. Assert on that behavior explicitly, and check
that the extra `tools/list` round-trip on cold connections is acceptable.

### Other tests

In `server/tests/test_services/` (the plan originally named
`test_middleware/test_mcp_client.py`, which is a manual chat-endpoint script,
not an MCP client test), using
`server/tests/test_services/mcp_http_test_server.py`:

- Add a legacy mode to the test server: (i) rejects `server/discover`, (ii)
  silently drops it. Do this instead of depending on the Node sample. Gate 2b
  needs both behaviors.
- Against a modern-capable server: negotiated version is `2026-07-28`, and
  instructions, tool discovery, and tool calls work.
- Against a handshake-only server: falls back to `2025-11-25`, and everything
  still works.
- Existing suites (`test_mcp_tool_loop.py`, `test_mcp_agent_step.py`,
  `test_llm_inference_mcp_tools.py`, `test_admin_mcp_reload.py`,
  `test_admin_mcp_connection.py`, `test_mcp_auth_policy.py`) pass unchanged.

### Phase 2 results (2026-12-07)

**Status: done for the server's client path.** Gate 2a's third item (CLI
login) and gate 2b's condition 4 (CLI honors `protocol`) are Phase 3 work.
The CLI (`bin/orbit/commands/mcp.py`) builds its own session and is not
affected by this phase. `protocol: auto` is the default for every server.

**What changed**

- `MCPClientManager._create_connection` builds ORBIT's transport as before,
  hands it to `mcp.client.Client(transport, mode=..., cache=None)`, and pools
  the `Client`.
  - `cache=None` turns off the SDK's ttlMs-driven response cache, so
    `refresh_tool_cache` always reaches the server.
  - The pool needed no change. `MCPConnection` holds the `Client`, and its
    exit stack closes it.
- **New per-server setting `protocol: auto | legacy`.** It goes through
  `_OVERRIDABLE`, so it can be set at the `mcp_clients` level or on a server
  entry.
  - An unknown value falls back to the next level with a warning.
  - `_protocol_for()` reads it from the config actually being dialed.
  - **Admin Test connection** sends the form's mode: the pending `protocol`
    edit, or else the server's saved or inherited value, and the default for
    a new server. `POST /admin/mcp/test-connection` validates it (422 on a bad
    value, before dialing) and dials with it. A pass counts only for the mode
    that was tested: changing the mode afterwards blocks saving a URL or
    headers edit until the connection is tested again.
- **Negotiated version:** recorded per server and exposed through
  `server_protocol_version()`. It appears as `protocol_version` in
  `GET /admin/mcp/servers` (`status`) and `GET /admin/mcp/tools`.
- **Admin panel:** a new `choice` setting type.
  - `_MCP_SETTING_CHOICES` validates the value; a bad one returns 422 and
    writes nothing.
  - The settings schema sends `type: "choice"` with `options`.
  - `tabs/mcp.js` renders a select.
- **Discovery timeout log:** in `auto` mode, a discovery timeout now logs
  the server name and suggests `protocol: legacy`.
- **Mirrored arguments redacted in the DEBUG request log:** 2026-07-28 copies
  `x-mcp-header` tool arguments into `Mcp-Param-*` headers. Their values are
  now always logged as `<redacted tool argument, len=N>`, with the header
  name kept. Before, only headers whose names looked like credentials were
  masked.
- **Bug fix found by gate 2c:** `_log_http_response` read only the first 500
  bytes of every non-2xx body. That left the stream consumed, so the SDK
  collapsed a JSON-RPC error into a generic one. The hook now handles error
  responses in three ways, mirroring the SDK's own handlers:
  - **Redirects (3xx):** the body is never read. Only the `Location` is
    logged, because the SDK follows or rejects a redirect from its headers
    alone.
  - **Bodies the SDK reads** (`_sdk_reads_error_body`) are read in full.
    httpx caches the body, so the SDK reads the same bytes. There are three
    cases:
    - a JSON reply to a JSON-RPC request;
    - any reply to an OAuth token request (form-encoded with
      `grant_type=`);
    - any reply to a dynamic-registration request (RFC 7591 client
      metadata), which the SDK needs for `OAuthRegistrationError`.
  - **Every other error body,** including status-only cases such as the
    standalone SSE `GET` or a JSON-RPC notification, keeps the bounded
    500-byte read.

  This bug predates the migration; two things depended on the fix:
  - `Client.call_tool` could not see `HEADER_MISMATCH` (-32020), so the
    gate 2c recovery never ran.
  - A token refresh rejected with a JSON body crashed the connection,
    because the SDK's refresh handler hit a consumed stream, instead of
    failing gracefully.

**Gates**

| Gate | Result | Test |
|---|---|---|
| 2a.1 Expired token refreshed through `OAuthClientProvider` and persisted | Pass. One `grant_type=refresh_token` call. The new tokens are on disk, and the `server/discover` probe carried `Bearer fresh-access`. A prior `refresh_rejected` is cleared. | `test_expired_token_is_refreshed_and_persisted` |
| 2a.2 A token-endpoint 401 is not proof | Pass. The refresh fails, the connection still succeeds against an anonymous endpoint, and `refresh_rejected` survives. The URL-matcher unit tests also still pass. | `test_token_endpoint_401_does_not_clear_refresh_rejected` |
| 2a.3 CLI login | Phase 3 | — |
| 2b.1 Rejected probe, `auto`, connects fast | Pass. `2025-11-25` in under 3 s, over HTTP and stdio. | `TestNegotiation` |
| 2b.2 Silent probe, `legacy`, connects | Pass. No `server/discover` sent, over HTTP and stdio. | `TestSilentProbe` |
| 2b.3 Silent probe, `auto`, fails within budget with a hint | Pass. Discovery gives up at `discovery_timeout` (5 s), and the log names the server and `protocol: legacy`, over HTTP and stdio. | `TestSilentProbe` |
| 2b.4 CLI honors `protocol` | Phase 3 | — |
| 2b.5 Docs | Pass. `docs/adapters/mcp-agent.md` ("Protocol versions", the settings table, troubleshooting) and the `protocol` comment in `config/mcp_clients.yaml`. | — |
| 2c `x-mcp-header` tool on a fresh connection | Pass. With `pool_size: 0` the wire shows `server/discover`, then `tools/call` without the header (rejected -32020), `tools/list`, and the resent `tools/call` with `Mcp-Param-Region: eu`. A pooled connection that already listed tools sends the header on the first try. | `TestHeaderMirroringOnFreshConnection` |

The extra round trip in gate 2c is one `tools/list` on the first call to a
header-annotated tool, on a 2026-07-28 connection that never listed tools.
Pooled connections that ran discovery don't pay it. ORBIT's own `/mcp`
exposes no header-annotated tools. Accepted as is.

**Tests**

- New `server/tests/test_services/test_mcp_protocol_negotiation.py`, with
  12 tests against real servers:
  - uvicorn on a free port for HTTP;
  - the new handshake-only stdio fixture
    `server/tests/test_services/mcp_stdio_legacy_server.py`;
  - a minimal token endpoint for OAuth.
- `mcp_http_test_server.py` gained:
  - a `discover` mode (`accept | reject | ignore`, also a `--discover` CLI
    flag);
  - a `route` tool with an `x-mcp-header` argument;
  - server `instructions`;
  - a request log.
- `test_mcp_client_service.py`:
  - The 14 tests that patched `mcp.client.session.ClientSession` now patch
    `mcp.client.Client` through a shared `_fake_client`.
  - 7 tests cover the `protocol` setting.
  - The logging hook leaves JSON-RPC, token and registration error bodies
    readable. The registration test runs the SDK's own
    `handle_registration_response` afterwards. A redirect body is never
    read, and status-only bodies stay bounded. Each of these tests fails
    against the hook version it guards against.
  - `Mcp-Param-*` values are redacted in the request log.
- `test_admin_mcp_connection.py` gained 15 tests: the choice schema, a
  round trip, rejection of invalid values, `protocol_version` in both
  payloads, and test-connection honoring and validating `protocol`.
- Full suite: 5691 passed. The 24 failures and 2 errors are
  environment-only and unrelated to MCP: integration tests that need a live
  server on `:3000`, missing vLLM modules, DuckDB/OpenAI/provider-logging
  tests.

## Phase 3 — CLI OAuth login

`bin/orbit/commands/mcp.py:296-297` opens its own `ClientSession` and calls
`initialize()` to drive the OAuth flow. Move it onto the same `Client(...)`
construction as Phase 2 so the CLI negotiates exactly as the server does.
Read the server entry's `protocol` setting (gate 2b) and pass it
through: `auto` → `mode="auto"`, `legacy` → `mode="legacy"`. Otherwise
`orbit mcp login` would probe a server the operator has already marked as
legacy-only and time out. This is part of gate 2a: Phase 2 doesn't ship until
this works. Update the comment there ("`initialize`/`tools/list`
don't require credentials on…") to name `server/discover`. The server entry
is already loaded via `_load_server_config` (`bin/orbit/commands/mcp.py:53`),
so no new plumbing is needed to read `protocol`. Extend
`server/tests/test_services/test_mcp_cli_oauth.py` with both modes, including
a login against the silent-probe fixture with `protocol: legacy`, which must
complete without waiting on the probe.

## Phase 4 — Sample CRM server (`examples/mcp-server`): keep it legacy

The TypeScript SDK supports 2026-07-28 in v2, which is shipped as separate
packages (`@modelcontextprotocol/server`, 2.4.0 on npm as of this writing)
instead of the v1 `@modelcontextprotocol/sdk` the sample uses
(`examples/mcp-server/package.json:18`). Upgrading means migrating to a new
package and API, not bumping a version number.

- **Keep the sample on v1, handshake-only, for now.** It is the manual,
  real-world check of Phase 2's fallback path: after Phase 2, ORBIT should
  report `protocol_version: 2025-11-25` for `business-sample`.
- Add a note to `docs/tutorial/mcp-tool-calling.md` explaining that, so
  nobody reads `2025-11-25` in the admin panel as a bug.
- Track the v2 migration as its own follow-up (see Out of scope).

## Phase 5 — Deprecated-feature audit

2026-07-28 deprecates `roots`, server-initiated `sampling` (no back channel
for it in this revision, SEP-2322), and `logging/setLevel`.

- Client: ORBIT's `ClientSession(read, write)` registers no `sampling`,
  `roots`, `elicitation`, or `logging` callbacks today, so there is nothing
  to remove. Keep it that way when constructing `Client` in Phase 2 (pass
  none of those callbacks), and add one line to the `mcp-agent.md` docs.
- Server: `from_fastapi` reflects tools only, so there is nothing to remove
  here either. Make sure the Phase 0 modern run shows no
  deprecation-related failures.
- Watch the server logs for `MCPDeprecationWarning` during the Phase 1 and 2
  test runs, and fix any that come from ORBIT code (as opposed to the SDK).

## Phase 6 — Docs pass

- `docs/mcp_protocol.md`: covered in Phase 1.
- `docs/adapters/mcp-agent.md`: a short "Protocol version negotiation"
  section covering discover-then-handshake, the new `protocol_version` field
  in the admin panel, and the deprecated-feature note from Phase 5.
- `docs/tutorial/mcp-tool-calling.md`: the note from Phase 4 that the sample
  server is expected to stay on `2025-11-25`.

## Phase 3–6 results (2026-12-07)

**Status: done. All phases are complete.**

**Phase 3: CLI OAuth login**

- **Connection:** `MCPLoginCommand._login` connects through
  `Client(streamable_http_client(url, http_client=...), mode=protocol,
  cache=None)`, the same construction as the server.
- **Mode:** `execute()` resolves it with `_resolve_protocol`. That function
  reads the server entry, then the `mcp_clients`-level default, through
  `MCPClientManager.protocol_for` (made public for this). Precedence and the
  fallback for an invalid value therefore match the running server.
- **Comment:** the one on the login's tool call now names protocol
  negotiation (`server/discover` or `initialize`), not `initialize`.
- **Tests** (`test_mcp_cli_oauth.py`, 13 passing):
  - protocol resolution: the default, server entry, `mcp_clients` default,
    and invalid-value fallback;
  - `execute` passes the resolved mode to `_login`;
  - two real end-to-end logins. Each runs a full authorization-code flow
    (RFC 8414 metadata, PKCE, the `/token` exchange) against a fake
    authorization server in front of `mcp_http_test_server`. The browser
    and loopback callback are stubbed.
    - `protocol: legacy` against the server that ignores the probe: tokens
      are stored, `server/discover` is never sent, `initialize` comes first,
      and the login finishes in under 5 s.
    - `protocol: auto` against a 2026-07-28 server: tokens are stored,
      `server/discover` comes first, and no `initialize` is sent.
- **Gates closed:** 2a.3 and 2b.4.

**Phase 4: sample server.** The sample stays on the v1 TypeScript SDK.
Checked in `@modelcontextprotocol/sdk` 1.29.0
(`webStandardStreamableHttp.js`, `validateProtocolVersion`): a request with
an unsupported `MCP-Protocol-Version` gets an immediate
`400 / -32000 Unsupported protocol version`. The Python probe treats every
error except `-32022` as "fall back", so ORBIT connects at `2025-11-25`.
`docs/tutorial/mcp-tool-calling.md` now says this is expected.

**Phase 5: deprecated features.**
- Neither `_create_connection` nor the CLI passes sampling, roots,
  elicitation or logging callbacks, `log_level`, or `send_ping`. Nothing
  deprecated is offered.
- The server side reflects tools only. The Phase 0 2026-07-28 run had no
  deprecation-related failures; the suite simply drops those scenarios.
- No `MCPDeprecationWarning` (a `UserWarning` subclass) appears in the
  warnings summary of the MCP test files run with `-W always`.

**Phase 6: docs.**
- `docs/mcp_protocol.md` was done in Phase 1.
- `docs/adapters/mcp-agent.md`: "Protocol versions" (Phase 2), plus the CLI
  login note and the deprecated-feature note.
- `docs/tutorial/mcp-tool-calling.md`: the sample-server note.

**Review follow-up:**
- The CLI's `protocol` lookup now applies the server's `${VAR}` /
  `${VAR:-default}` expansion (`config_manager._process_env_vars`) to both
  the server entry and the `mcp_clients` default before resolving
  precedence. Before this, a placeholder the server read as `legacy` fell
  back to `auto` in the CLI. Only environment variables are expanded: the
  optional secrets backend is configured in `config.yaml`, which the CLI
  doesn't load.
- Fixed a bug that predates the migration: `orbit mcp login` closed its
  loopback listener only on Ctrl-C. It now closes it on success and failure
  too, including when `_login` binds the listener itself. The CLI tests run
  clean under `-W error::ResourceWarning`.
- Ctrl-C while waiting for the browser callback could still wait up to the
  callback timeout (300 s). `asyncio.run()` cancels the login task, then
  joins its executor before re-raising `KeyboardInterrupt`, so the callback
  worker has to stop by itself, in either of two states:
  - Waiting for a connection: it waits in 0.2 s slices and checks a stop
    flag between them.
  - Reading an accepted connection that never finishes its request (an idle
    socket, a partial request line): `_CallbackHTTPServer.interrupt()` sets
    the flag and calls `shutdown()` on that connection, so the blocked read
    returns EOF. A lock orders this against a connection that is just being
    accepted, and a request cut this way is never recorded as a callback.

  `_await_callback` calls `interrupt()` on cancellation, failure and timeout.
  The 300 s deadline is enforced there with `asyncio.wait_for`, on the event
  loop, because the worker can't check a clock while blocked in a read.
  Subprocess tests send a real SIGINT with no peer, an idle peer, and a
  partial request. Each exits with code 130 in under 3 s and the port can be
  bound again. In-process tests cover cancellation and the deadline with a
  stalled peer. Before the fix, every stalled-peer case hung.

**Noticed, not changed:** the `discover` result advertises `logging`,
  `prompts` and `resources` capabilities (with `subscribe: true`, while the
  handshake result says `false`). These are fastmcp defaults, and ORBIT
  defines none of them. The "Capabilities" section of `mcp_protocol.md`
  ("only tools") still describes what is actually served.

## Phase 2 — Client: negotiate 2026-07-28 with automatic fallback

The real migration. Change `MCPClientManager._create_connection`
(`server/services/mcp_client_service.py:720-722`) from an unconditional
`ClientSession.initialize()` to "probe `server/discover`, fall back to the
handshake." **Do not switch outbound connections to this by default until
gates 2a–2c below pass.**

**Approach: the public `mcp.client.Client` in `mode="auto"`, wrapped around
ORBIT's own transport.** `Client` accepts a user-supplied transport, so
ORBIT keeps building its HTTP stack exactly as it does today and hands it
over:

```python
http_client = ...  # unchanged: create_mcp_http_client(headers=..., auth=oauth_provider) + ORBIT's event hooks
client = await stack.enter_async_context(
    Client(streamable_http_client(url, http_client=http_client), mode="auto")
)
```

Verified against the installed SDK (`mcp` 2.3.0) with a standalone probe:
this negotiates `2026-07-28` against a `from_fastapi` server, and a request
hook on the supplied `http_client` saw every request (3 of 3, all stamped
`MCP-Protocol-Version: 2026-07-28`). So ORBIT's request/response logging
hooks, the `oauth_401_observed` signal, and the OAuth provider all stay on
the wire path. For stdio, `Client` accepts `StdioServerParameters` directly,
so the env-scrubbing in `_create_connection` carries over unchanged.

Why `Client` rather than calling `mcp.client._probe.negotiate_auto` on a raw
`ClientSession` (this plan's first draft):

- `_probe` is a private module. `Client(mode="auto")` is the public entry
  point for the same negotiation policy (`mcp/client/client.py:465`).
- `Client.call_tool()` recovers from `HEADER_MISMATCH` (`-32020`) on
  2026-07-28 connections: it re-lists tools and retries
  (`mcp/client/client.py:783-828`). A raw `ClientSession` does not. ORBIT
  needs that recovery because of its pooling; see gate 2c.

Integration points:

- **Pool:** `MCPConnection` holds the session as `Any`
  (`server/services/mcp_connection_pool.py:28`), and every pool op calls only
  `list_tools` and `call_tool`, which `Client` also provides. The pool itself
  shouldn't need to change. Confirm that `Client`'s context-manager
  lifecycle fits `MCPConnection`'s exit-stack teardown and `drain()`.
- **`instructions`:** read them from whichever negotiation result is set
  (discover or initialize; `DiscoverResult` also carries `instructions`) and
  pass them to `_record_server_instructions` unchanged.
- **Record the negotiated version** (`client.protocol_version`) per server,
  next to `_server_instructions`, and return it as `protocol_version` in the
  two admin MCP payloads that already return `instructions`
  (`server/routes/admin/mcp.py:733`, `:916`). That lets an operator answer
  "which protocol is ORBIT using with server X?" without reading code.
- **Comments:** update those that name `initialize` as the first request on
  the wire (`mcp_client_service.py:121`, around 631-635, 692).

### Gate 2a — OAuth refresh and CLI login, before adopting `Client`

The first request on the wire is now `server/discover`, sent through
`Client`'s lifecycle instead of ORBIT's direct `ClientSession` use. Before
anything else in this phase lands, prove these on the new path:

- An expired access token is refreshed through the `OAuthClientProvider`, and
  the refreshed token is persisted to `mcp_oauth_token_storage`.
- `_observe_oauth_401` still fires on a resource-endpoint 401 and only on
  that. It must not fire on a 401 from the token endpoint. The matcher is
  URL-based, so it should hold, but test it.
- The CLI login flow (Phase 3) completes end to end.

If any of these can't be made to work through `Client`, fall back to
`negotiate_auto` on a raw `ClientSession`. In that case, add a test that
imports `negotiate_auto` so an SDK bump that moves the private module fails
in CI, and implement `HEADER_MISMATCH` recovery in
`_call_tool_on_server` yourself (gate 2c).

### Gate 2b — Fallback timing (release gate)

ORBIT gives tool discovery `discovery_timeout: 5` seconds in total
(`mcp_client_service.py:124`, applied at `:560`). The SDK gives the
`server/discover` probe `DISCOVER_TIMEOUT_SECONDS = 10.0`
(`mcp/client/session.py:68`, `:748`) before it can fall back. A legacy server
that **ignores** the probe (no error, just never answers it) therefore loses
connectivity under ORBIT's budget, even if it would answer `initialize`
immediately. A server that **rejects** the probe quickly (method-not-found)
is fine, because the SDK falls back right away.

**Remedy: per-server override.** Add `protocol: auto | legacy` to server
entries in `config/mcp_clients.yaml` (default `auto`), plumbed through
`_OVERRIDABLE`. `legacy` maps to `Client(mode="legacy")`, which skips the
probe and sends `initialize` directly. Silent peers are expected to be rare: a
compliant legacy server answers an unknown method with an error, which `auto`
already handles.

**Pass conditions (all required)**, under ORBIT's real `discovery_timeout`:

1. **Rejected probe, `auto`:** a legacy server that rejects
   `server/discover` immediately connects at `2025-11-25` well inside 5 s,
   over HTTP **and** stdio.
2. **Silent probe, `legacy`:** a legacy server that never answers
   `server/discover` but answers `initialize` connects with
   `protocol: legacy` inside `discovery_timeout`, over HTTP **and** stdio.
3. **Silent probe, `auto`:** the same fixture in `auto` is **asserted to
   fail** within the budget, with a clear log line naming the server and
   suggesting `protocol: legacy`. This pins the known limitation so it can't
   change silently in either direction, and gives the operator a lead.
4. **CLI login:** `orbit mcp login` honors the same per-server `protocol`
   setting (Phase 3). Without that, an operator can't authenticate a server
   that needs `legacy`.
5. **Docs:** `docs/adapters/mcp-agent.md`, plus the comment for the key in
   `mcp_clients.yaml`, state the limitation plainly. In `auto` mode, a server
   that ignores `server/discover` without replying will not connect; set
   `protocol: legacy` for it.

**Not a fix:** raising `discovery_timeout` above 10 s. It would only hide a
slow fallback behind a slower startup for every server.

### Gate 2c — Modern tool calls on a fresh pooled connection

On 2026-07-28 connections, the SDK learns each tool's `x-mcp-header`
mappings from `tools/list` **on that session** (`_x_mcp_header_maps`,
`mcp/client/session.py:444`, populated around `:1301`). ORBIT discovers tools
on one session but can call them on another: `_call_tool_on_server`
(`mcp_client_service.py:842-856`) takes whichever pooled connection is free.
Pool growth, idle eviction, and the `retries=1` rebuild all produce a session
that never ran `tools/list`. That session sends a call without the required
headers, and the happy-path test still passes because it reuses one session.

Regression test: a test-server tool whose input schema declares an
`x-mcp-header` mapping. Discover it on connection A, force a fresh connection
B (`pool_size: 0`, or evict A), call the tool on B, and assert both that the
server received the header and that the call succeeded. With `Client`,
expect the first call on B to get `HEADER_MISMATCH` and recover through
`Client.call_tool`'s re-list. Assert on that behavior explicitly, and check
that the extra `tools/list` round-trip on cold connections is acceptable.

### Other tests

In `server/tests/test_services/` (the plan originally named
`test_middleware/test_mcp_client.py`, which is a manual chat-endpoint script,
not an MCP client test), using
`server/tests/test_services/mcp_http_test_server.py`:

- Add a legacy mode to the test server: (i) rejects `server/discover`, (ii)
  silently drops it. Do this instead of depending on the Node sample. Gate 2b
  needs both behaviors.
- Against a modern-capable server: negotiated version is `2026-07-28`, and
  instructions, tool discovery, and tool calls work.
- Against a handshake-only server: falls back to `2025-11-25`, and everything
  still works.
- Existing suites (`test_mcp_tool_loop.py`, `test_mcp_agent_step.py`,
  `test_llm_inference_mcp_tools.py`, `test_admin_mcp_reload.py`,
  `test_admin_mcp_connection.py`, `test_mcp_auth_policy.py`) pass unchanged.

### Phase 2 results (2026-12-07)

**Status: done for the server's client path.** Gate 2a's third item (CLI
login) and gate 2b's condition 4 (CLI honors `protocol`) are Phase 3 work.
The CLI (`bin/orbit/commands/mcp.py`) builds its own session and is not
affected by this phase. `protocol: auto` is the default for every server.

**What changed**

- `MCPClientManager._create_connection` builds ORBIT's transport as before,
  hands it to `mcp.client.Client(transport, mode=..., cache=None)`, and pools
  the `Client`.
  - `cache=None` turns off the SDK's ttlMs-driven response cache, so
    `refresh_tool_cache` always reaches the server.
  - The pool needed no change. `MCPConnection` holds the `Client`, and its
    exit stack closes it.
- **New per-server setting `protocol: auto | legacy`.** It goes through
  `_OVERRIDABLE`, so it can be set at the `mcp_clients` level or on a server
  entry.
  - An unknown value falls back to the next level with a warning.
  - `_protocol_for()` reads it from the config actually being dialed.
  - **Admin Test connection** sends the form's mode: the pending `protocol`
    edit, or else the server's saved or inherited value, and the default for
    a new server. `POST /admin/mcp/test-connection` validates it (422 on a bad
    value, before dialing) and dials with it. A pass counts only for the mode
    that was tested: changing the mode afterwards blocks saving a URL or
    headers edit until the connection is tested again.
- **Negotiated version:** recorded per server and exposed through
  `server_protocol_version()`. It appears as `protocol_version` in
  `GET /admin/mcp/servers` (`status`) and `GET /admin/mcp/tools`.
- **Admin panel:** a new `choice` setting type.
  - `_MCP_SETTING_CHOICES` validates the value; a bad one returns 422 and
    writes nothing.
  - The settings schema sends `type: "choice"` with `options`.
  - `tabs/mcp.js` renders a select.
- **Discovery timeout log:** in `auto` mode, a discovery timeout now logs
  the server name and suggests `protocol: legacy`.
- **Mirrored arguments redacted in the DEBUG request log:** 2026-07-28 copies
  `x-mcp-header` tool arguments into `Mcp-Param-*` headers. Their values are
  now always logged as `<redacted tool argument, len=N>`, with the header
  name kept. Before, only headers whose names looked like credentials were
  masked.
- **Bug fix found by gate 2c:** `_log_http_response` read only the first 500
  bytes of every non-2xx body. That left the stream consumed, so the SDK
  collapsed a JSON-RPC error into a generic one. The hook now handles error
  responses in three ways, mirroring the SDK's own handlers:
  - **Redirects (3xx):** the body is never read. Only the `Location` is
    logged, because the SDK follows or rejects a redirect from its headers
    alone.
  - **Bodies the SDK reads** (`_sdk_reads_error_body`) are read in full.
    httpx caches the body, so the SDK reads the same bytes. There are three
    cases:
    - a JSON reply to a JSON-RPC request;
    - any reply to an OAuth token request (form-encoded with
      `grant_type=`);
    - any reply to a dynamic-registration request (RFC 7591 client
      metadata), which the SDK needs for `OAuthRegistrationError`.
  - **Every other error body,** including status-only cases such as the
    standalone SSE `GET` or a JSON-RPC notification, keeps the bounded
    500-byte read.

  This bug predates the migration; two things depended on the fix:
  - `Client.call_tool` could not see `HEADER_MISMATCH` (-32020), so the
    gate 2c recovery never ran.
  - A token refresh rejected with a JSON body crashed the connection,
    because the SDK's refresh handler hit a consumed stream, instead of
    failing gracefully.

**Gates**

| Gate | Result | Test |
|---|---|---|
| 2a.1 Expired token refreshed through `OAuthClientProvider` and persisted | Pass. One `grant_type=refresh_token` call. The new tokens are on disk, and the `server/discover` probe carried `Bearer fresh-access`. A prior `refresh_rejected` is cleared. | `test_expired_token_is_refreshed_and_persisted` |
| 2a.2 A token-endpoint 401 is not proof | Pass. The refresh fails, the connection still succeeds against an anonymous endpoint, and `refresh_rejected` survives. The URL-matcher unit tests also still pass. | `test_token_endpoint_401_does_not_clear_refresh_rejected` |
| 2a.3 CLI login | Phase 3 | — |
| 2b.1 Rejected probe, `auto`, connects fast | Pass. `2025-11-25` in under 3 s, over HTTP and stdio. | `TestNegotiation` |
| 2b.2 Silent probe, `legacy`, connects | Pass. No `server/discover` sent, over HTTP and stdio. | `TestSilentProbe` |
| 2b.3 Silent probe, `auto`, fails within budget with a hint | Pass. Discovery gives up at `discovery_timeout` (5 s), and the log names the server and `protocol: legacy`, over HTTP and stdio. | `TestSilentProbe` |
| 2b.4 CLI honors `protocol` | Phase 3 | — |
| 2b.5 Docs | Pass. `docs/adapters/mcp-agent.md` ("Protocol versions", the settings table, troubleshooting) and the `protocol` comment in `config/mcp_clients.yaml`. | — |
| 2c `x-mcp-header` tool on a fresh connection | Pass. With `pool_size: 0` the wire shows `server/discover`, then `tools/call` without the header (rejected -32020), `tools/list`, and the resent `tools/call` with `Mcp-Param-Region: eu`. A pooled connection that already listed tools sends the header on the first try. | `TestHeaderMirroringOnFreshConnection` |

The extra round trip in gate 2c is one `tools/list` on the first call to a
header-annotated tool, on a 2026-07-28 connection that never listed tools.
Pooled connections that ran discovery don't pay it. ORBIT's own `/mcp`
exposes no header-annotated tools. Accepted as is.

**Tests**

- New `server/tests/test_services/test_mcp_protocol_negotiation.py`, with
  12 tests against real servers:
  - uvicorn on a free port for HTTP;
  - the new handshake-only stdio fixture
    `server/tests/test_services/mcp_stdio_legacy_server.py`;
  - a minimal token endpoint for OAuth.
- `mcp_http_test_server.py` gained:
  - a `discover` mode (`accept | reject | ignore`, also a `--discover` CLI
    flag);
  - a `route` tool with an `x-mcp-header` argument;
  - server `instructions`;
  - a request log.
- `test_mcp_client_service.py`:
  - The 14 tests that patched `mcp.client.session.ClientSession` now patch
    `mcp.client.Client` through a shared `_fake_client`.
  - 7 tests cover the `protocol` setting.
  - The logging hook leaves JSON-RPC, token and registration error bodies
    readable. The registration test runs the SDK's own
    `handle_registration_response` afterwards. A redirect body is never
    read, and status-only bodies stay bounded. Each of these tests fails
    against the hook version it guards against.
  - `Mcp-Param-*` values are redacted in the request log.
- `test_admin_mcp_connection.py` gained 15 tests: the choice schema, a
  round trip, rejection of invalid values, `protocol_version` in both
  payloads, and test-connection honoring and validating `protocol`.
- Full suite: 5691 passed. The 24 failures and 2 errors are
  environment-only and unrelated to MCP: integration tests that need a live
  server on `:3000`, missing vLLM modules, DuckDB/OpenAI/provider-logging
  tests.

## Phase 3 — CLI OAuth login

`bin/orbit/commands/mcp.py:296-297` opens its own `ClientSession` and calls
`initialize()` to drive the OAuth flow. Move it onto the same `Client(...)`
construction as Phase 2 so the CLI negotiates exactly as the server does.
Read the server entry's `protocol` setting (gate 2b) and pass it
through: `auto` → `mode="auto"`, `legacy` → `mode="legacy"`. Otherwise
`orbit mcp login` would probe a server the operator has already marked as
legacy-only and time out. This is part of gate 2a: Phase 2 doesn't ship until
this works. Update the comment there ("`initialize`/`tools/list`
don't require credentials on…") to name `server/discover`. The server entry
is already loaded via `_load_server_config` (`bin/orbit/commands/mcp.py:53`),
so no new plumbing is needed to read `protocol`. Extend
`server/tests/test_services/test_mcp_cli_oauth.py` with both modes, including
a login against the silent-probe fixture with `protocol: legacy`, which must
complete without waiting on the probe.

## Phase 4 — Sample CRM server (`examples/mcp-server`): keep it legacy

The TypeScript SDK supports 2026-07-28 in v2, which is shipped as separate
packages (`@modelcontextprotocol/server`, 2.4.0 on npm as of this writing)
instead of the v1 `@modelcontextprotocol/sdk` the sample uses
(`examples/mcp-server/package.json:18`). Upgrading means migrating to a new
package and API, not bumping a version number.

- **Keep the sample on v1, handshake-only, for now.** It is the manual,
  real-world check of Phase 2's fallback path: after Phase 2, ORBIT should
  report `protocol_version: 2025-11-25` for `business-sample`.
- Add a note to `docs/tutorial/mcp-tool-calling.md` explaining that, so
  nobody reads `2025-11-25` in the admin panel as a bug.
- Track the v2 migration as its own follow-up (see Out of scope).

## Phase 5 — Deprecated-feature audit

2026-07-28 deprecates `roots`, server-initiated `sampling` (no back channel
for it in this revision, SEP-2322), and `logging/setLevel`.

- Client: ORBIT's `ClientSession(read, write)` registers no `sampling`,
  `roots`, `elicitation`, or `logging` callbacks today, so there is nothing
  to remove. Keep it that way when constructing `Client` in Phase 2 (pass
  none of those callbacks), and add one line to the `mcp-agent.md` docs.
- Server: `from_fastapi` reflects tools only, so there is nothing to remove
  here either. Make sure the Phase 0 modern run shows no
  deprecation-related failures.
- Watch the server logs for `MCPDeprecationWarning` during the Phase 1 and 2
  test runs, and fix any that come from ORBIT code (as opposed to the SDK).

## Phase 6 — Docs pass

- `docs/mcp_protocol.md`: covered in Phase 1.
- `docs/adapters/mcp-agent.md`: a short "Protocol version negotiation"
  section covering discover-then-handshake, the new `protocol_version` field
  in the admin panel, and the deprecated-feature note from Phase 5.
- `docs/tutorial/mcp-tool-calling.md`: the note from Phase 4 that the sample
  server is expected to stay on `2025-11-25`.

## Phase 3–6 results (2026-12-07)

**Status: done. All phases are complete.**

**Phase 3: CLI OAuth login**

- **Connection:** `MCPLoginCommand._login` connects through
  `Client(streamable_http_client(url, http_client=...), mode=protocol,
  cache=None)`, the same construction as the server.
- **Mode:** `execute()` resolves it with `_resolve_protocol`. That function
  reads the server entry, then the `mcp_clients`-level default, through
  `MCPClientManager.protocol_for` (made public for this). Precedence and the
  fallback for an invalid value therefore match the running server.
- **Comment:** the one on the login's tool call now names protocol
  negotiation (`server/discover` or `initialize`), not `initialize`.
- **Tests** (`test_mcp_cli_oauth.py`, 13 passing):
  - protocol resolution: the default, server entry, `mcp_clients` default,
    and invalid-value fallback;
  - `execute` passes the resolved mode to `_login`;
  - two real end-to-end logins. Each runs a full authorization-code flow
    (RFC 8414 metadata, PKCE, the `/token` exchange) against a fake
    authorization server in front of `mcp_http_test_server`. The browser
    and loopback callback are stubbed.
    - `protocol: legacy` against the server that ignores the probe: tokens
      are stored, `server/discover` is never sent, `initialize` comes first,
      and the login finishes in under 5 s.
    - `protocol: auto` against a 2026-07-28 server: tokens are stored,
      `server/discover` comes first, and no `initialize` is sent.
- **Gates closed:** 2a.3 and 2b.4.

**Phase 4: sample server.** The sample stays on the v1 TypeScript SDK.
Checked in `@modelcontextprotocol/sdk` 1.29.0
(`webStandardStreamableHttp.js`, `validateProtocolVersion`): a request with
an unsupported `MCP-Protocol-Version` gets an immediate
`400 / -32000 Unsupported protocol version`. The Python probe treats every
error except `-32022` as "fall back", so ORBIT connects at `2025-11-25`.
`docs/tutorial/mcp-tool-calling.md` now says this is expected.

**Phase 5: deprecated features.**
- Neither `_create_connection` nor the CLI passes sampling, roots,
  elicitation or logging callbacks, `log_level`, or `send_ping`. Nothing
  deprecated is offered.
- The server side reflects tools only. The Phase 0 2026-07-28 run had no
  deprecation-related failures; the suite simply drops those scenarios.
- No `MCPDeprecationWarning` (a `UserWarning` subclass) appears in the
  warnings summary of the MCP test files run with `-W always`.

**Phase 6: docs.**
- `docs/mcp_protocol.md` was done in Phase 1.
- `docs/adapters/mcp-agent.md`: "Protocol versions" (Phase 2), plus the CLI
  login note and the deprecated-feature note.
- `docs/tutorial/mcp-tool-calling.md`: the sample-server note.

**Review follow-up:**
- The CLI's `protocol` lookup now applies the server's `${VAR}` /
  `${VAR:-default}` expansion (`config_manager._process_env_vars`) to both
  the server entry and the `mcp_clients` default before resolving
  precedence. Before this, a placeholder the server read as `legacy` fell
  back to `auto` in the CLI. Only environment variables are expanded: the
  optional secrets backend is configured in `config.yaml`, which the CLI
  doesn't load.
- Fixed a bug that predates the migration: `orbit mcp login` closed its
  loopback listener only on Ctrl-C. It now closes it on success and failure
  too, including when `_login` binds the listener itself. The CLI tests run
  clean under `-W error::ResourceWarning`.
- Ctrl-C while waiting for the browser callback could still wait up to the
  callback timeout (300 s). `asyncio.run()` cancels the login task, then
  joins its executor before re-raising `KeyboardInterrupt`, and the callback
  worker was blocked in a single `handle_request()`. Now the worker waits in
  0.2 s slices and checks a stop flag, which `_await_callback` sets when it
  is cancelled. A subprocess test sends a real SIGINT while the worker is
  blocked: the process exits with code 130 in under 3 s and the port is
  released. Before the fix, it was still running when the test gave up
  after 10 s.

**Noticed, not changed:**
- The 2026-07-28 `discover` capabilities advertise fastmcp defaults
  (logging, prompts, resources); see Phase 1 results.

## Out of scope / explicitly deferred

- **Dropping handshake-era support** on either side. The ecosystem (including
  the Node SDK at the time of writing) is mixed. Revisit only once handshake
  traffic is negligible, and only together with the SDK's own legacy-path
  removal (`TODO(L29)` in `mcp/server/runner.py:198`).
- **Migrating the CRM sample to TypeScript SDK v2**
  (`@modelcontextprotocol/server`). This is a package and API migration, so
  track it separately. Once a second, modern-era fixture exists, the v1 sample
  can stop being the manual fallback check. Until then it stays on v1 (Phase 4).
- **New MCP server capabilities on `/mcp`** (resources, prompts, declaring
  `x-mcp-header` annotations on ORBIT's own tools). This plan only moves the
  protocol version forward. The client side must still *honor* other servers'
  `x-mcp-header` annotations; that is gate 2c and in scope.
- **CI wiring of the conformance suite.** Still not set up
  (`docs/mcp_protocol.md#ci-integration-not-yet-wired-up`). When it is, run
  both eras.
