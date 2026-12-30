# MCP Agent Skill

## Overview

The **MCP agent** skill (`mcp-agent`) lets ORBIT connect *outward* to external [Model Context Protocol](https://modelcontextprotocol.io) (MCP) servers, discover their tools, and let the LLM call them in a multi-step agentic loop — all within a single request.

Concretely: the user asks a question, the model decides to call an MCP tool (e.g. a GitHub server's `search_issues`, a filesystem server's `read_file`), ORBIT executes it, feeds the result back to the model, and repeats until the model produces a final answer. Tool invocations are surfaced in the `sources` array of the response for transparency.

This is the inverse of ORBIT's existing MCP *server* role (which exposes ORBIT's own tools to external clients). The MCP agent skill makes ORBIT an MCP *client*.

Key properties:

- **Agentic loop** — the model may call multiple tools across several rounds before answering (bounded by `max_tool_iterations`).
- **Provider-agnostic** — works with any inference provider that supports native tool calling: `openai`, `anthropic`, `gemini`, `xai`, `ollama`, `ollama_cloud`, `llama_cpp`, and `vllm` (see [Supported Inference Providers](#supported-inference-providers)).
- **Skill-based routing** — exposed as the `mcp-agent` skill; any adapter that lists it in `available_skills` can invoke it.
- **Admin-configured servers** — MCP server URLs/commands are set in `config/mcp_clients.yaml`, never supplied at request time.

---

## How It Works

```
Client: POST /v1/chat
  { "messages": [...], "skill": "mcp-agent" }
  X-API-Key: <key for an adapter with mcp-agent in available_skills>

   1. API key authenticates → adapter = "simple-chat"
   2. RequestContextBuilder detects skill="mcp-agent"
   3. Checks: "mcp-agent" ∈ simple-chat's available_skills  ✓
   4. Skill swap: context.adapter_name = "mcp-agent-chat"
   5. Pipeline runs as "mcp-agent-chat":
        MCPAgentStep executes (adapter type = mcp_agent)
        LLMInferenceStep is skipped
   6. MCPAgentStep loop:
        a. Discover tools from configured MCP servers
        b. Call provider.generate_with_tools(messages, tools)
        c. If tool_calls → execute each via MCP, append results → go to b
        d. If final text → done
   7. Response: { "response": "...", "sources": [{...}] }
```

Tool names are namespaced as `<server_name>__<tool_name>` (e.g. `github__search_issues`) to avoid collisions across servers.

---

## Supported Inference Providers

The tool-calling loop works with any provider that implements `generate_with_tools`. A provider that doesn't will raise a clear `generate_with_tools not implemented` error at request time.

| Provider | Tool calling | Notes |
|----------|--------------|-------|
| `openai` | ✅ | `chat.completions` with `tools` + `tool_choice="auto"` |
| `anthropic` | ✅ | Messages API; OpenAI↔Anthropic message conversion handled internally |
| `gemini` | ✅ | `FunctionDeclaration`; strips JSON-Schema meta-fields and preserves thinking signatures across rounds |
| `xai` | ✅ | OpenAI-compatible (Grok) |
| `ollama` | ✅ | `/api/chat` with `tools=`. Requires a **tool-capable model** — e.g. `qwen2.5`, `qwen3`/`qwen3.5`, `llama3.1+`, `mistral-nemo`, or `functiongemma`. Models without a tool template just return plain text (the loop exits cleanly). |
| `ollama_cloud` | ✅ | Managed Ollama Cloud via the `ollama` SDK. Same tool-capable-model requirement; `gpt-oss` works well. |
| `llama_cpp` | ✅ API · ⚠️ direct | **API mode** (llama-server, OpenAI-compatible) recommended. **Direct mode** (in-process GGUF) only works for chat formats that implement function calling; with a plain `chatml` format the model ignores tool schemas. |
| `vllm` | ✅ API only | **API mode** requires the vLLM server be started with `--enable-auto-tool-choice --tool-call-parser <parser>` (e.g. `hermes`, `llama3_json`, `mistral`). **Direct/in-process mode is not supported** and raises `NotImplementedError`. |

> **Model capability matters as much as provider support.** Tool selection is a reasoning task. The hosted frontier models (`GPT-5.6`, `claude-sonnet-4-6`, `gemini-3.1-pro`) are the most reliable at picking the right tool and chaining calls. Small local models (functiongemma, Gemma 4 E2B, 1–4B Ollama models) work but are less reliable when many tools are visible or the query is ambiguous — scope them with `mcp_servers` (see [Scoping tools](#scoping-tools-with-the-mcp_servers-allowlist)).

---

## Prerequisites

1. **ORBIT version** — requires the `mcp_agent` adapter type, `MCPAgentStep`, and `generate_with_tools` provider methods (see [Implementation Reference](#implementation-reference)).
2. **Inference provider** — the `mcp-agent-chat` adapter must point to a provider with native tool calling: `openai`, `anthropic`, `gemini`, `xai`, `ollama`, `ollama_cloud`, `llama_cpp` (API mode), or `vllm` (API mode). See [Supported Inference Providers](#supported-inference-providers).
3. **`mcp` Python SDK** — already a dependency (`mcp` ≥ 1.27.1).
4. **MCP server runtime** — for stdio servers (e.g. `@modelcontextprotocol/server-github`), `npx` or the appropriate runtime must be on `$PATH`.

---

## Configuration

### Step 1 — Enable MCP and configure servers (`config/mcp_clients.yaml`)

```yaml
mcp_clients:
  enabled: true

  # Defaults — every server below inherits these unless it overrides them.
  tool_timeout: 30          # seconds before a tool call is aborted
  max_tool_iterations: 5    # maximum tool-calling rounds per request

  servers:
    - name: "github"
      transport: "stdio"
      command: "npx"
      args: ["-y", "@modelcontextprotocol/server-github"]
      env:
        GITHUB_TOKEN: "${GITHUB_TOKEN}"   # expanded at runtime from environment
      enabled: true
      tool_timeout: 60      # per-client override: GitHub search is slower

    - name: "docs-search"
      transport: "http"
      url: "https://mcp.example.com/mcp"
      headers:
        Authorization: "Bearer ${INTERNAL_MCP_TOKEN}"
      enabled: true

    - name: "my-http-server"
      transport: "http"
      url: "http://127.0.0.1:9999/mcp"
      headers:
        Authorization: "Bearer ${MCP_TOKEN}"
      enabled: true
```

MCP defines two standard transports: **stdio** and **Streamable HTTP**. ORBIT
supports exactly those two — the legacy HTTP+SSE transport is not configurable:

| ORBIT value | MCP status | When to use | Required fields |
|-------------|------------|-------------|-----------------|
| `stdio` | Standard | Local subprocess (`npx`, `uvx`, `python -m` …) | `command`, optionally `args`, `env` |
| `http` | Standard | Remote Streamable HTTP endpoint | `url`, optionally `headers` |

**`http` transport specifics** — uses the MCP Streamable HTTP protocol (POST + optional SSE response). ORBIT automatically adds `Accept: application/json, text/event-stream`. Configure authentication and other request metadata as HTTP headers:

```yaml
- name: "my-http-server"
  transport: "http"
  url: "http://127.0.0.1:9999/mcp"
  headers:
    Authorization: "Bearer ${MCP_TOKEN}"
  enabled: true
```

> **`http` is for remote integrations.** Streamable HTTP replaced the old
> HTTP+SSE transport in MCP; ORBIT does not configure the legacy `sse`
> transport at all. An SSE stream may still be used *within* a Streamable HTTP
> response — that's an implementation detail of `http`, not a separate
> transport. See the [MCP transport
> specification](https://modelcontextprotocol.io/specification/draft/basic/transports).

**OAuth 2.0 servers (browser login, no pre-minted token)** — some hosted MCP
servers (Google Drive, Cloudflare, Firecrawl, Microsoft 365, and similar)
don't accept a static bearer token at all; they require a one-time
browser-based OAuth login. ORBIT stores the resulting token and
auto-refreshes it **when the authorization server issues a
`refresh_token`** — not every provider does by default (Google's web OAuth
flow, for example, only returns one when offline access is explicitly
requested; see [playbook-mcp-oauth-login.md](playbook-mcp-oauth-login.md)
for the current limitation this creates). Use `auth:` instead of `headers:`
for these — the two are mutually exclusive on the same server:

```yaml
- name: "google-drive"
  transport: "http"
  url: "https://drivemcp.googleapis.com/mcp/v1"
  auth:
    type: "oauth2"
    scopes: ["https://www.googleapis.com/auth/drive"]
    client_id: "${GOOGLE_OAUTH_CLIENT_ID}"
    client_secret: "${GOOGLE_OAUTH_CLIENT_SECRET}"
    # client_id/client_secret and redirect_port are optional in general —
    # omit client_id to let a provider that supports RFC 7591 dynamic
    # client registration register one automatically. Google does not, so
    # both are required here — see playbook-mcp-oauth-login.md for the
    # exact Google Cloud Console setup this example needs.
  enabled: true
```

Then run the login once from the CLI:

```bash
./bin/orbit.sh mcp login google-drive   # opens a browser, completes the OAuth flow
./bin/orbit.sh mcp status               # shows whether a token is stored (not whether it's still valid)
```

No config field ever holds a raw access/refresh token — those live only in
`~/.orbit/mcp_oauth/<server_name>.json`, written by `mcp login` and read/
refreshed automatically by the running server. See
[playbook-mcp-oauth-login.md](playbook-mcp-oauth-login.md) for the full
setup and verification walkthrough, including what a missing/expired login
looks like in the logs.

Secret values should always use `${ENV_VAR}` syntax — they are expanded at startup and never written to logs.

> **Import into main config** — if `mcp_clients.yaml` is a standalone file, import it from `config/config.yaml`:
>
> ```yaml
> import:
>   - "mcp_clients.yaml"
> ```

### Admin changes and hot reload

The admin MCP panel applies saves without restarting ORBIT. In a single-worker
deployment, editing, adding, or removing one server updates and re-discovers
only that server; testing a server re-discovers that server without reloading
configuration. Global MCP defaults and the top-level enabled switch reload
every configured server because they affect all effective settings.

With `performance.workers > 1`, the worker that serves the admin request uses
the same scoped behavior. Other workers reload the complete MCP configuration
and refresh their tool caches on the next cross-worker poll (up to five
seconds). This full sibling reload guarantees that all workers converge after
multiple closely-spaced saves.

### MCP tool-skill playbooks

The `mcp-agent` skill described above is an adapter-routing skill. MCP
**tool-skill playbooks** are a separate feature: they provide procedural
instructions associated with namespaced MCP tools through `mcp_tools` glob
patterns such as `business-sample__*`.

File-authored playbooks live under `config/skills/<name>/SKILL.md` by default.
The directory is configurable from the root configuration, and a relative path
is resolved from the directory where ORBIT starts:

```yaml
tool_skills:
  directory: "config/skills"
```

Each file uses YAML frontmatter followed by a Markdown procedure:

```markdown
---
name: crm-pipeline-playbook
description: Safe CRM pipeline lookup and presentation procedure.
mcp_tools:
  - "business-sample__search_opportunities"
  - "business-sample__summarize_pipeline"
enabled: true
version: "1"
priority: 10
---

Always keep `search_opportunities.limit` at or below 25.
```

`name`, `description`, and a non-empty `mcp_tools` list are required. Names are
case-sensitive lowercase slugs; bindings use case-sensitive `fnmatch` patterns.
The `orbit__` namespace is reserved. `enabled`, `version`, and `priority` are
ORBIT extensions; `version` is numeric metadata made of digits separated by dots
(for example `1.0` or `1.2.3`), rather than revision history.

The model receives playbooks progressively:

1. A capped catalog of matching names and descriptions is appended after the
   prompt-cache breakpoint.
2. The model may call `orbit__load_tool_skill` to load one surfaced playbook
   before invoking its MCP tool.
3. If it does not, the first invocation of a bound MCP tool automatically
   attaches the matching playbook to that tool's result for the next model
   round.

Level 3 is deliberately just-in-time but cannot change the arguments of the
first tool call—the tool has already run when the playbook arrives. It can
guide retries, subsequent calls, and output formatting. Likewise, sibling tool
calls emitted together in one assistant message cannot influence one another.
Use Level 2 when first-call constraints matter, and choose a tool-capable model
reliable enough to load the catalog entry.

For multi-step requests that span several tool domains, keep
`mcp_clients.tool_selection.max_tools` high enough to retain those candidate
tools (the shipped default is 15). A temporary value of `1` is useful for
selector/token experiments but can make a pipeline impossible because only one
real MCP tool is exposed to the model for the turn.

Level 1/2 surface at most 10 skills per turn, ordered by descending priority
then name. Level 2 and Level 3 share an idempotent injection budget of three
skills and 24 KB per turn; each body is limited to 24 KB of UTF-8 data so every
accepted skill can fit by itself. Level 3 considers the
full matched set, while the catalog and loader use the capped surfaced set.
Loaded bodies are trusted admin-authored procedural context but remain in the
tool-role message—they never become system instructions. Responses record
loads as `{"type": "tool_skill_load", "skill": "...", "version": "..."}`
without exposing the body through an MCP result preview.

Priority `0` is the default. When skills have the same priority—including when
all skills use the default—the tie is resolved deterministically by the skill
name in ascending, case-sensitive order (skill names are normally lowercase
slugs). This ordering controls the catalog and loader enum, and also determines
which skills win when the three-skill/24 KB injection budget is oversubscribed;
the model's tool-call order does not change the result. For example, with four
priority-`0` skills named `billing`, `crm`, `sales`, and `support`, the catalog
lists them in that order; assuming their bodies fit the byte cap, a full budget
admits `billing`, `crm`, and `sales`.

Authoring guardrails apply equally to file- and database-backed skills: names
are at most 64 characters, descriptions 500 characters, and each skill may
declare at most 64 `mcp_tools` patterns of at most 256 characters each. The
database may contain at most 10,000 enabled skills; disabled drafts can be
stored beyond that ceiling, but creating or re-enabling an active skill returns
HTTP 409 until another active skill is disabled or deleted. There is no hard
per-tool authoring limit because glob bindings and discovered tools change over
time. Instead, discovery and registry refresh log warnings when one tool
matches more than the 10-entry catalog or three-skill/24 KB injection budget.

Use `capabilities.tool_skills` to narrow an adapter's eligible playbook names:

```yaml
capabilities:
  mcp_servers: ["business-sample"]
  tool_skills: ["crm-pipeline-playbook"]
```

The binding and both allowlists apply together. `tool_skills: []` denies every
playbook without removing MCP tool access. Omitting the field allows every
playbook matching a tool the adapter can reach, which is convenient for a
trusted single-tenant installation but security-sensitive in governed or
multi-tenant deployments.

For an end-to-end validation procedure, see
[Manual/Integration Check: MCP Tool Skills](playbook-mcp-tool-skills.md).

#### File and database name collisions

Playbooks can come from either:

- files under `config/skills/*/SKILL.md`; or
- database records created on the admin panel's **Skills** tab.

A playbook's lowercase-slug `name` is its identity across both sources. When
an enabled database playbook and a file playbook have the same name, ORBIT
treats the database record as an intentional override:

1. File playbooks are loaded first.
2. Enabled database playbooks are merged second.
3. On a matching name, the database playbook completely replaces the file
   playbook at runtime. Individual fields are not merged.

The file remains unchanged on disk while it is shadowed. Disabling or deleting
the database record restores the file version after the tool-skill registry
refreshes; admin CRUD triggers that refresh immediately in one worker and
propagates it through the normal cross-worker reload mechanism. Adapter
`capabilities.tool_skills` allowlists continue to reference the same playbook
name, so no adapter configuration change is needed when an override appears or
is removed.

Other duplicate cases are handled deterministically:

- Database names are unique. Creating a second database record with the same
  name is rejected.
- If multiple file playbooks declare the same name, files are inspected in
  sorted path order; the first valid enabled file is retained and ORBIT logs a
  warning for later duplicates.
- Disabled or invalid database records do not shadow a valid file playbook.

The Skills tab currently lists database-authored records only, and the
MCP tab's **Playbooks** section is likewise a database-authored cross-reference.
A file-authored playbook may therefore still be active at runtime even when it
does not appear in either list. When deliberately overriding a bundled file
playbook, use exactly the same name; use a distinct name when both playbooks
should remain independently eligible.

#### Database CRUD and backend initialization

Database-authored playbooks are managed through the Skills tab or the
`config.manage`-protected admin API:

| Method | Endpoint | Behavior |
|---|---|---|
| `POST` | `/admin/skills` | Create; duplicate database names return `409` |
| `GET` | `/admin/skills` | List database records only; supports `name_filter`, `limit`, and `offset` |
| `GET` | `/admin/skills/{id}` | Read one database record |
| `PUT` | `/admin/skills/{id}` | Partially update fields; `name` is immutable |
| `DELETE` | `/admin/skills/{id}` | Delete and restore a same-name file fallback, if present |
| `POST` | `/admin/skills/validate` | Validate fields without persisting |

Create/update/delete refresh the current worker synchronously. With multiple
workers, siblings converge through the shared reload-generation poll, normally
within five seconds. Named `admin.tool_skill.create/update/delete` audit events
record the resource id and safe routing metadata but intentionally exclude the
procedural body.

SQLite and PostgreSQL create the `tool_skills` table and unique name index
during normal service initialization, including when upgrading an existing
database. New SQLite installations also receive the schema through
`install/orbit.db.default`. MongoDB creates/uses its collection normally and
stores `mcp_tools` as a native array, so it requires no schema migration;
SQLite/PostgreSQL store that list as JSON text transparently. See
[SQLite schema](../sqlite-schema.md#tool_skills) and
[PostgreSQL schema](../postgres-schema.md#tool_skills).

### Per-client overrides

Everything under `mcp_clients:` other than `enabled` is a **default**. Any entry
under `servers:` may redeclare any of those keys to override it for that server
alone — so a slow internal HTTP server can get a longer `tool_timeout` without
loosening the budget for a fast local filesystem server:

| Setting | Default | Scope when overridden |
|---------|---------|-----------------------|
| `tool_timeout` | `30` | Applied to each call to that server's tools |
| `discovery_timeout` | `5` | That server's tool-discovery dial |
| `discovery_retry_interval` | `30` | That server's retry deadline after a failed discovery — a flaky remote no longer throttles retries for a healthy one |
| `tool_result_max_chars` | `8000` | Truncation of that server's tool results before they enter the model context |
| `allow_opportunistic` | `false` | Whether that server's tools are exposed on ordinary conversational turns (see [Opportunistic Mode](#opportunistic-mode-mcp_tools-capability)) |
| `max_tool_iterations` | `5` | See below |
| `pool_size` | `2` | Warm connections (subprocess+session for stdio, HTTP session for http) kept per server and reused across calls. `0` disables pooling — every call opens and tears down its own one-shot connection |
| `pool_idle_timeout` | `300` | Seconds a pooled connection may sit idle before it is discarded and rebuilt on next use. `0` disables idle eviction |
| `protocol` | `auto` | How ORBIT negotiates the MCP protocol version with that server. See [Protocol versions](#protocol-versions) |

A tool result reaches the model as text. Text and embedded text files are passed
on, and a resource link is given by name and URI. Images, audio and binary files
are only named, with their type and size.

`enabled` is **not** overridable in this sense: the top-level `mcp_clients.enabled`
gates MCP entirely, while each server's own `enabled` toggles that one server.

### Protocol versions

ORBIT speaks both generations of MCP to the servers it connects to:

- **`protocol: auto`** (default): ORBIT first sends the 2026-07-28
  `server/discover` probe. A server that supports 2026-07-28 answers it, and
  every later request carries the 2026-07-28 headers and `_meta`. A server
  that only speaks the older protocol answers the probe with an error, and
  ORBIT falls back to the `initialize` handshake (`2025-11-25` with current
  servers). This fallback is immediate, so older servers need no changes.
- **`protocol: legacy`**: ORBIT skips the probe and sends `initialize`
  directly.

**Limitation of `auto`:** a server that *ignores* `server/discover`
(sends no reply at all, rather than an error) will not connect. The MCP SDK
waits 10 seconds for the probe before falling back, which is longer than
`discovery_timeout` (5 seconds by default). ORBIT logs:

```
MCP server '<name>': tool discovery timed out after 5s. If this server ignores the
2026-07-28 `server/discover` probe, set `protocol: legacy` on its mcp_clients.yaml entry.
```

Set `protocol: legacy` on that server's entry (or from the admin panel's
**Protocol** setting). Raising `discovery_timeout` instead is not
recommended: it would hide a 10-second fallback behind slower discovery for
that server on every dial.

The version each server actually negotiated is shown as `protocol_version`
in the admin panel's server status (`GET /admin/mcp/servers`) and in
`GET /admin/mcp/tools`.

`./bin/orbit.sh mcp login <server>` reads the same `protocol` setting (the
server entry, then the `mcp_clients` default), so an OAuth login against a
`legacy` server never sends the probe either.

ORBIT's MCP client registers no sampling, roots, elicitation or logging
callbacks, so the features the 2026-07-28 revision deprecates (roots,
server-initiated sampling, `logging/setLevel`) are never offered to a
server, in either protocol era.

Two settings are per-request rather than per-call, so they resolve across every
server a request can reach:

- **`allow_opportunistic`** — filters the tool list. On an ordinary turn, only
  tools from servers that opted in are shown to the model; if none of the
  servers the adapter may reach opted in, the turn falls back to plain
  generation.
- **`max_tool_iterations`** — the **most permissive** participating server wins.
  A request that can reach a server allowing 8 rounds and one allowing 5 gets 8.

```yaml
mcp_clients:
  enabled: true
  allow_opportunistic: false     # default: opt in per server
  tool_timeout: 30
  max_tool_iterations: 5

  servers:
    - name: "filesystem"         # inherits every default above
      transport: "stdio"
      command: "npx"
      args: ["-y", "@modelcontextprotocol/server-filesystem", "/orbit/docs"]
      enabled: true

    - name: "business-sample"    # slower, and safe enough to run inline
      transport: "http"
      url: "http://127.0.0.1:8080/mcp"
      headers:
        Authorization: "Bearer ${MCP_TOKEN}"
      enabled: true
      allow_opportunistic: true
      tool_timeout: 60
      max_tool_iterations: 8
```

Unrecognized keys in a server entry are ignored with a startup warning, so a
misspelled override does not silently fall back to the default unnoticed.

### Step 2 — Choose inference provider (`config/adapters/mcp-agent.yaml`)

Edit the pre-shipped adapter file to point at the provider and model you want to use for the tool-calling loop:

```yaml
adapters:
  - name: "mcp-agent-chat"
    enabled: true
    type: "mcp_agent"
    datasource: "none"
    adapter: "conversational"
    implementation: "implementations.passthrough.conversational.ConversationalImplementation"
    inference_provider: "openai"    # openai | anthropic | gemini | xai | ollama | ollama_cloud | llama_cpp | vllm
    model: "GPT-5.4-mini"

    capabilities:
      expose_as_skill: true
      skill_name: "mcp-agent"
      skill_description: "Use external MCP server tools to answer (agentic tool calling)"
      retrieval_behavior: "none"
      formatting_style: "standard"
      requires_api_key_validation: false
      # Optional: restrict which servers this adapter may call.
      # Omit to allow all enabled servers.
      # mcp_servers:
      #   - "github"
```

The `mcp_servers` allowlist under `capabilities` is optional. When present, the step only passes tools from those servers to the model — useful if you have multiple skill adapters that should each access a different subset of servers.

> **The skill always uses `mcp-agent-chat`'s own model, not the invoking
> adapter's.** When a client sends `skill: "mcp-agent"`, the request is
> routed to `mcp-agent-chat`, which has its own `inference_provider`/`model`
> above. Any per-request `"model"` override the client also sent (resolved
> against the *invoking* adapter's `allowed_models`, e.g. `simple-chat`) is
> discarded — the tool-calling loop always runs on `mcp-agent-chat`'s
> configured model, regardless of which model the conversation was otherwise
> using. For example, sending `{"model": "claude", "skill": "mcp-agent"}` to
> an adapter whose `allowed_models` includes `claude` still runs the tool
> loop on `mcp-agent-chat`'s `openai`/`GPT-5.4-mini` — not Claude. If you
> want the skill to run on a different model, change `inference_provider`/
> `model` here, not the invoking adapter's `allowed_models`.
>
> (This only applies because `mcp-agent-chat` has its own configured LLM.
> Skills with no LLM of their own, like `fetch`, instead keep using the
> invoking adapter's resolved provider/model.)

### Step 3 — Register the adapter (`config/adapters.yaml`)

The import is already added:

```yaml
import:
  - "adapters/mcp-agent.yaml"
```

### Step 4 — Allow the skill on consumer adapters

Add `"mcp-agent"` to the `available_skills` list of any adapter whose users should be able to invoke it:

```yaml
- name: "simple-chat"
  ...
  capabilities:
    available_skills:
      - "image-generation"
      - "web-search"
      - "mcp-agent"       # ← add this
```

---

## Opportunistic Mode (mcp_tools capability)

### Overview

Everything above requires the client to explicitly send `skill: "mcp-agent"`,
which swaps the whole request to a dedicated `mcp-agent-chat` adapter for that
one turn. **Opportunistic mode** lets an ordinary conversational/passthrough
adapter (e.g. `simple-chat-with-files`) decide, on any turn, whether an MCP
tool is needed — no `skill` field, no adapter swap, same adapter and thread
throughout the conversation. This is the same native tool-calling loop
described above (`generate_with_tools`), just running inline inside
`LLMInferenceStep`'s normal call instead of inside the dedicated
`MCPAgentStep`.

Because it removes the per-request client opt-in, opportunistic mode is
gated by **two** switches that must both be true — a global admin gate and a
per-adapter capability flag — rather than the skill mechanism's single
`skill:` field.

> **Why "opportunistic"?** The name describes *when* a tool gets called: the
> tools are made available on every turn, but the **model** decides, turn by
> turn, whether the current question presents an actual *opportunity* to use
> one — it isn't forced to, and the client never signals it in advance. Ask a
> question it can answer directly and it just answers (no tool, no `sources`);
> ask something that needs live data and it seizes the opportunity and calls
> the tool. This is the middle ground between the two other possible modes:
> **explicit/on-demand** (the `mcp-agent` skill — the *client* decides up
> front by sending `skill: "mcp-agent"`) and a hypothetical **forced** mode
> (a tool call on every turn regardless of need). The term follows the
> established computing sense — as in "opportunistic encryption" or
> "opportunistic locking" — meaning *do it when conditions make it useful,
> but don't require or force it*. It's the same per-turn, model-decides
> behavior ChatGPT and Claude exhibit natively.

### How It Works

```
Client: POST /v1/chat
  { "messages": [...] }              ← no "skill" field
  X-API-Key: <key for simple-chat-with-files>

   1. API key authenticates → adapter = "simple-chat-with-files"
   2. Adapter capabilities: mcp_tools=true, mcp_servers=[...]
   3. At least one of those servers must set allow_opportunistic: true,
      or mcp_tools is ignored for this turn
   4. LLMInferenceStep runs the same tool-calling loop MCPAgentStep uses:
        a. Discover tools from the adapter's mcp_servers allowlist,
           narrowed to servers with allow_opportunistic: true
        b. Call provider.generate_with_tools(messages, tools)
        c. If tool_calls → execute each via MCP, append results → go to b
        d. If final text → done (model chose not to use any tool)
   5. Response: { "response": "...", "sources": [...] }   ← sources only
      present if a tool was actually invoked this turn
```

### Configuration

| Field | Location | Default | Description |
|-------|----------|---------|--------------|
| `allow_opportunistic` | `config/mcp_clients.yaml`, per server (or as a shared default) | `false` | Admin gate: this server's tools may be used on ordinary turns. At least one reachable server must set it for an adapter's `mcp_tools: true` to have any effect |
| `capabilities.mcp_tools` | adapter YAML | `false` | Per-adapter opt-in: run the tool-calling loop inline on every turn |
| `capabilities.mcp_servers` | adapter YAML | `null` (all servers) | Allowlist of MCP servers whose tools are exposed; shared with the `mcp-agent` skill mechanism |

The two switches are independent and both required: the admin decides *which
servers* may ever be reached inline, the adapter decides *whether* to reach
them.

```yaml
# config/mcp_clients.yaml
mcp_clients:
  enabled: true
  allow_opportunistic: false     # default — opt in per server below
  servers:
    - name: "filesystem"
      transport: "stdio"
      command: "npx"
      args: ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/docs"]
      enabled: true
      allow_opportunistic: true  # only this server's tools run inline
```

Setting `allow_opportunistic: true` at the `mcp_clients:` level instead makes it
the default for every server — convenient, but it opts in servers added later
too. Prefer opting in per server.

```yaml
# config/adapters/multimodal.yaml
- name: "simple-chat-with-files"
  ...
  capabilities:
    ...
    mcp_tools: true
    mcp_servers:
      - "filesystem"
```

### Examples

A plain message, no `skill` field, that triggers a tool call:

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <key for simple-chat-with-files>" \
  -H "X-Session-ID: <session-id>" \
  -d '{"messages":[{"role":"user","content":"What files are in the docs directory?"}]}'
```

```json
{
  "response": "The docs directory contains: adapters/, prototypes/, ...",
  "sources": [
    {"type": "mcp_tool_call", "tool": "filesystem__list_directory", "arguments": {"path": "..."}, "result_preview": "..."}
  ]
}
```

A plain message that does *not* need a tool — the model declines to call one,
`sources` is absent, and the response looks exactly like a normal
conversational answer:

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <key for simple-chat-with-files>" \
  -H "X-Session-ID: <session-id>" \
  -d '{"messages":[{"role":"user","content":"What is retrieval-augmented generation?"}]}'
```

### Model/Provider Requirements

Same requirement as the explicit skill — see
[Supported Inference Providers](#supported-inference-providers). ORBIT logs a
startup warning (not a hard failure) if an adapter sets `mcp_tools: true`
while its `inference_provider` isn't in that known-capable set, since some
providers' support is mode-dependent (e.g. vLLM API vs. direct).

Unlike the explicit skill — where tool schemas are only sent on requests the
client already opted into — opportunistic mode sends tool schemas on **every**
conversational turn for that adapter, including turns that never call a
tool. Keep `mcp_servers` narrow; in opportunistic mode this is closer to a
requirement than an optimization tip.

### Runtime model overrides and tool support

The provider requirement above applies to whichever provider is **actually
resolved for the request**, not just the adapter's static `inference_provider`.
If the adapter defines `allowed_models` and the client sends a `"model"`
field that maps to a provider without `generate_with_tools` support (e.g.
`openrouter`, `deepseek`, `cohere` — not in the
[Supported Inference Providers](#supported-inference-providers) table), the
tool loop is skipped for that request even though the adapter's default
provider fully supports it:

```yaml
# config/adapters/multimodal.yaml
allowed_models:
  - name: "gemini"
    provider: "gemini"          # ✅ tool calling works
  - name: "nemotron-3-ultra"
    provider: "openrouter"      # ❌ falls back to plain generation
```

**This fallback is silent to the client.** The response still returns
`200 OK` with normal-looking text and no error field — there is no `sources`
array and nothing in the JSON response tells the caller that tools were
skipped. The model still answers the question, but without ever calling a
tool, so it may fabricate plausible-looking data (fake customer records,
invented metrics, etc.) instead of saying it lacks the information. The only
visible signal is a server-side log line:

```
WARNING - Adapter '<adapter>' has mcp_tools enabled but provider '<provider>'
does not support generate_with_tools; falling back to plain generation.
```

If responses seem to be inventing data instead of reflecting real tool
results, check this log line first, and confirm which provider the request
actually resolved to (the adapter's default, or a `"model"` override) before
assuming the MCP server or tool discovery is broken.

### Interaction with the `mcp-agent` skill

`mcp_tools` (opportunistic) and `"mcp-agent"` in `available_skills` (explicit)
are independent, non-conflicting access paths to the same MCP servers — they
never fire on the same request, since skill routing fully swaps
`context.adapter_name` before the pipeline runs. They can coexist on the same
adapter: use `mcp_tools: true` for lightweight, narrowly-scoped tools you
want available with zero client-side ceremony (e.g. a filesystem allowlist
for a docs assistant); keep the `mcp-agent` skill for heavier, broader, or
cost-sensitive tool access you want the client to explicitly request per
message (e.g. a GitHub server you don't want queried on every casual chat
turn).

---

## Examples

### Public research — search and fetch in one turn

Use a dedicated MCP agent adapter to find public sources, open a result, and cite it in the same answer. This example uses the inference model's tool calling and works with models that lack built-in web search. It is opt-in and requires no Parallel account or API key.

1. Ensure `config/config.yaml` imports `mcp_clients.yaml` and `config/mcp_clients.yaml` has `mcp_clients.enabled: true`. Append this entry to its existing `mcp_clients.servers` list.

   ```yaml
   - name: "parallel"
     transport: "http"
     url: "https://mcp.parallel.ai/mcp?tools=web_search,web_fetch"
     headers:
       User-Agent: "ORBIT"
     enabled: true
     allow_opportunistic: false
   ```

2. Save this as `config/adapters/parallel-public-research.yaml` and add `"adapters/parallel-public-research.yaml"` to the existing `import` list in `config/adapters.yaml`. Set the provider and model to ones you've configured that support tool calling.

   ```yaml
   adapters:
     - name: "parallel-public-research"
       enabled: true
       type: "mcp_agent"
       datasource: "none"
       adapter: "conversational"
       implementation: "implementations.passthrough.conversational.ConversationalImplementation"
       inference_provider: "ollama"
       model: "qwen3:8b"
       capabilities:
         retrieval_behavior: "none"
         mcp_servers: ["parallel"]
   ```

3. Restart ORBIT and [create an ORBIT API key](../tutorial/creating-api-keys.md) for `parallel-public-research`. Set `ORBIT_RESEARCH_KEY` to that key in your shell and send a request to `/v1/chat`.

   ```bash
   curl http://localhost:3000/v1/chat \
     -H "Content-Type: application/json" \
     -H "X-API-Key: ${ORBIT_RESEARCH_KEY}" \
     -H "X-Session-ID: $(python3 -c 'import uuid; print(uuid.uuid4())')" \
     -d '{"messages":[{"role":"user","content":"Use web_search to find NASA’s Apollo 11 mission overview, then use web_fetch to verify the landing date. Give the date and cite the NASA URL."}]}'
   ```

Check the answer for a NASA link and the response's `sources` for `parallel__web_search` and `parallel__web_fetch` tool calls. If either call fails, check the MCP tab or server logs for connectivity and rate-limit errors before relying on the answer.

Enabling the server sends discovery requests to Parallel. Tool calls then send model-generated search objectives, queries, and URLs. Use public inputs only: private chat text or links can be copied into tool arguments. Parallel gets the fixed `User-Agent: ORBIT` header. Anonymous Search and Fetch have [lower rate limits](https://docs.parallel.ai/integrations/mcp/quickstart#authentication). The ORBIT API key authenticates the local chat request.

`allow_opportunistic: false` keeps Parallel out of ordinary conversational turns. The example adapter is scoped to Parallel. If you also run explicit MCP agent adapters with no server allowlist, set their `mcp_servers` lists before enabling Parallel so those adapters keep their existing scope.

### Filesystem — list the repo root

The simplest test. Requires `@modelcontextprotocol/server-filesystem` configured in `mcp_clients.yaml`.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "What files are in the root of the orbit repo?"}
    ],
    "skill": "mcp-agent"
  }'
```

**Response:**

```json
{
  "response": "The root of the orbit repo contains the following files and directories:\n\nFiles:\n- .env\n- .gitignore\n- CHANGELOG.md\n- CLAUDE.md\n- README.md\n- ruff.toml\n...\n\nDirectories:\n- bin\n- config\n- docs\n- server\n- ...",
  "sources": [
    {
      "type": "mcp_tool_call",
      "tool": "filesystem__list_directory",
      "arguments": {"path": "/Users/youruser/orbit"},
      "result_preview": "[DIR] bin\n[DIR] config\n[FILE] README.md\n..."
    }
  ]
}
```

> **Note on self-correction:** If the model first attempts `path: "/"` (outside the allowed directory), the MCP server returns an access-denied error. The model receives this as a tool result and automatically retries with the correct absolute path. This is normal agentic behaviour — errors from tools are fed back into the loop rather than surfacing as API errors.

---

### Filesystem — read and summarize a file

Two-step: the model first lists the directory to confirm the file exists, then reads it.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "What does CONTRIBUTING.md say about running tests?"}
    ],
    "skill": "mcp-agent"
  }'
```

The `sources` array will show a `filesystem__read_file` call:

```json
"sources": [
  {
    "type": "mcp_tool_call",
    "tool": "filesystem__read_file",
    "arguments": {"path": "/Users/youruser/orbit/CONTRIBUTING.md"},
    "result_preview": "# Contributing to ORBIT\n\n## Running Tests\n\n```bash\n..."
  }
]
```

---

### Filesystem — multi-step exploration

The model can chain directory listings and file reads autonomously.

```bash
-d '{
  "messages": [
    {"role": "user", "content": "Find all YAML files in the config directory and tell me which adapters are enabled"}
  ],
  "skill": "mcp-agent"
}'
```

Typical loop:
```
Round 1 → filesystem__list_directory(path=".../config")
Round 2 → filesystem__list_directory(path=".../config/adapters")
Round 3 → filesystem__read_file(path=".../config/adapters/passthrough.yaml")
Round 4 → final answer
```

---

### Filesystem — compare two files

```bash
-d '{
  "messages": [
    {"role": "user", "content": "Compare the adapter configs for web-search and mcp-agent. What are the key differences?"}
  ],
  "skill": "mcp-agent"
}'
```

The model reads both files in separate tool calls and synthesizes a comparison.

---

### GitHub — list open bugs (requires `GITHUB_TOKEN`)

Once the GitHub MCP server is configured and `GITHUB_TOKEN` is set:

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "How many open issues labeled bug are in the schmitech/orbit repo?"}
    ],
    "skill": "mcp-agent"
  }'
```

**Response:**

```json
{
  "response": "There are 3 open issues labeled 'bug' in schmitech/orbit: ...",
  "sources": [
    {
      "type": "mcp_tool_call",
      "tool": "github__search_issues",
      "arguments": {"owner": "schmitech", "repo": "orbit", "labels": ["bug"], "state": "open"},
      "result_preview": "[{\"number\": 42, \"title\": \"Fix streaming timeout\"}, ...]"
    }
  ]
}
```

---

### GitHub — multi-step issue investigation

```bash
-d '{
  "messages": [
    {"role": "user", "content": "Find open bugs in schmitech/orbit and check if any of them reference issue #100"}
  ],
  "skill": "mcp-agent"
}'
```

```
Round 1 → github__search_issues(owner=schmitech, repo=orbit, labels=[bug], state=open)
Round 2 → github__get_issue(owner=schmitech, repo=orbit, issue_number=100)
Round 3 → final answer
```

---

### Floo — deploy and manage apps (requires `FLOO_KEY`)

[Floo](https://getfloo.com/docs/guides/mcp) lets agents build and run production web apps: hosting, Postgres, auth, scheduled jobs and storage, managed through MCP. Enable the shipped `floo` entry in `config/mcp_clients.yaml` (it is disabled by default) and set `FLOO_KEY` to your Floo API key:

```yaml
- name: "floo"
  transport: "http"
  url: "https://api.getfloo.com/mcp"
  headers:
    Authorization: "Bearer ${FLOO_KEY}"
  enabled: true
```

Floo's tools include writes (for example `floo__create_app`, `floo__plan_deploy`, `floo__set_env_var`), so the shipped entry keeps `allow_opportunistic: false`: reach it through the explicit `mcp-agent` skill rather than on ordinary conversational turns.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "List my Floo apps and show the latest deploy status for each one"}
    ],
    "skill": "mcp-agent"
  }'
```

Typical loop:

```
Round 1 → floo__list_apps()
Round 2 → floo__list_deploys(app=<each app>)
Round 3 → final answer
```

---

### Magic Hour — generate images and video (requires `MAGIC_HOUR_API_KEY`)

[Magic Hour](https://docs.magichour.ai/integration/model-context-protocol) generates and edits images, video and audio. Enable the shipped `magic-hour` entry in `config/mcp_clients.yaml` (it is disabled by default) and set `MAGIC_HOUR_API_KEY` to a key from the [Magic Hour developer page](https://magichour.ai/developer):

```yaml
- name: "magic-hour"
  transport: "http"
  url: "https://mcp.magichour.ai/?profile=core"
  headers:
    Authorization: "Bearer ${MAGIC_HOUR_API_KEY}"
  enabled: true
  tool_timeout: 330
```

Generation tools (for example `magic-hour__generate_image`, `magic-hour__create_video_from_text`) spend Magic Hour credits, so the shipped entry keeps `allow_opportunistic: false`: reach it through the explicit `mcp-agent` skill rather than on ordinary conversational turns.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "Generate one square product photo of a ceramic mug and give me the download link"}
    ],
    "skill": "mcp-agent"
  }'
```

Typical loop:

```
Round 1 → magic-hour__generate_image(...)   returns a project id
Round 2 → magic-hour__wait_for_image_project(id, include_inline_downloads=false)   returns the download URL
Round 3 → final answer
```

`include_inline_downloads=false` leaves out the base64 image preview, which would otherwise count toward `tool_result_max_chars`.

If a wait times out, the job is still running. Wait again with the same id instead of generating again. The server also lists its tools when the key is wrong, so if discovery works but every call returns "Authentication required", check `MAGIC_HOUR_API_KEY`.

---

### MartLLM — make videos, pictures, music and speech (requires `MARTLLM_API_KEY`)

[MartLLM](https://martllm.com/docs/mcp) makes videos, pictures, music and speech from one account. Enable the shipped `martllm` entry in `config/mcp_clients.yaml` (it is disabled by default). It reads the same `MARTLLM_API_KEY` as the MartLLM inference provider, a key from the [MartLLM keys page](https://martllm.com/dashboard/keys):

```yaml
- name: "martllm"
  transport: "http"
  url: "https://api.martllm.com/mcp"
  headers:
    Authorization: "Bearer ${MARTLLM_API_KEY}"
  enabled: true
  tool_timeout: 60
```

Generation tools (for example `martllm__generate_image`, `martllm__start_video`, `martllm__make_speech`) spend the account's MartLLM balance, so the shipped entry keeps `allow_opportunistic: false`: reach it through the explicit `mcp-agent` skill rather than on ordinary conversational turns. `martllm__quote` prices a request without making anything, and `martllm__list_models` lists what can be called now.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [
      {"role": "user", "content": "Make a 5 second video of a ceramic mug on a wooden table and give me the link"}
    ],
    "skill": "mcp-agent"
  }'
```

Typical loop for a video:

```
Round 1 → martllm__start_video(...)                 returns a job id
Round 2 → martllm__wait_job(job_id, timeout_seconds=50)   done=false while it runs
Round 3 → martllm__wait_job(job_id, timeout_seconds=50)   done=true, returns the file links
Round 4 → final answer
```

A picture is one call: `martllm__generate_image` answers with the links and what it cost. If `wait_job` comes back with `done: false`, the job is still running: wait again with the same id instead of starting a new one. A wrong key fails on the first request (`initialize` answers 401). With no key the server still lists its tools, but every tool call answers 401 with "Sign in to MartLLM ... or send your MartLLM key", so check `MARTLLM_API_KEY` if you see that.

---

### SocialScrape — social media data (requires `SOCIALSCRAPE_API_KEY`)

[SocialScrape](https://socialscrape.dev/docs/mcp) returns profiles, posts, comments, search results, ad libraries and transcripts from social platforms in one JSON format. Enable the shipped `socialscrape` entry in `config/mcp_clients.yaml` (it is disabled by default) and set `SOCIALSCRAPE_API_KEY` to a key from your SocialScrape account:

```yaml
- name: "socialscrape"
  transport: "http"
  url: "https://api.socialscrape.dev/mcp"
  headers:
    x-api-key: "${SOCIALSCRAPE_API_KEY}"
  enabled: true
  tool_timeout: 60
```

Successful calls spend the account's credits (100 are free at sign-up, then it is paid), so the shipped entry keeps `allow_opportunistic: false`: reach it through the explicit `mcp-agent` skill rather than on ordinary conversational turns.

---

### Health Vietnam — multilingual clinical & WHO Asia-Pacific tools (no API key required)

[Health Vietnam](https://healthvietnam.com/ai-agent) ([repo](https://github.com/healthvietnam/healthvietnam.com)) exposes a keyless read-only Streamable HTTP MCP endpoint (`https://healthvietnam.com/mcp`) exposing 12 read-only tools across 60 clinical calculators & screeners (WHO Asia-Pacific BMI/waist, CKD-EPI 2021 eGFR, AHA PREVENT 2024, FIB-4, Sampson-NIH 2020 lipids, and more), 52 interactive health quiz methodologies, medical knowledge graphs, and Vietnam medical facility directory lookup across 8 live languages. Tools are educational/non-diagnostic reference only; never transmit patient-identifiable data (PHI) because tool arguments are sent to the remote server. Enable the shipped `healthvietnam` entry in `config/mcp_clients.yaml` (disabled by default):

```yaml
- name: "healthvietnam"
  transport: "http"
  url: "https://healthvietnam.com/mcp"
  headers:
    User-Agent: "ORBIT-MCP-Client/1.0"
  enabled: true
```

See `examples/healthvietnam-mcp/` for a standalone read-only probe and `pytest` suite (`--mock` offline or live).

---

### Streaming response

All of the above work with `"stream": true`. Tool calls still happen server-side before the first text chunk.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: <session-id>" \
  -d '{
    "messages": [{"role": "user", "content": "Summarize the README.md"}],
    "skill": "mcp-agent",
    "stream": true
  }'
```

```
data: {"response": "ORBIT (Open Retrieval-Based Inference Toolkit) is", "done": false}
data: {"response": " a self-hosted AI gateway...", "done": false}
data: {"done": true, "sources": [{"type": "mcp_tool_call", "tool": "filesystem__read_file", ...}]}
```

The `sources` array appears in the final `{"done": true}` chunk.

---

## Multi-step Tool Calls

A single request may involve several tool-calling rounds, all resolved server-side within that one request/response cycle — the client never has to make a follow-up call to "continue" a chain. Each round appends the tool result to the conversation before the next model call. The loop is bounded by `max_tool_iterations` (default 5); if that limit is reached without a final answer, one last model call is made (with an empty tool list, forcing text output) to synthesize a response from the accumulated context.

Optional global budgets in `mcp_clients` apply to both the explicit agent and
opportunistic tool loops, without per-server or per-adapter overrides:

```yaml
mcp_clients:
  max_total_tokens: 50000
  max_duration_seconds: 60
```

Both default to `null` (disabled). Zero skips tool rounds and goes straight to
the final synthesis call. Values must be non-negative; the token budget must
be an integer and the duration must be finite. Budgets are checked before each
round. The token count includes cumulative reported input and output tokens
(including cached tokens and any tool-selection usage already accumulated).
The elapsed-time budget starts when the tool loop begins, after discovery,
selection, and initial message construction.

These are **soft thresholds**, not hard cost or request-time caps: an active
round completes its tool calls, and final synthesis still runs with no tools.
Both can exceed the budgets; synthesis usage is included in reported totals.
Token enforcement works even without a caller-provided usage accumulator, but
cannot account for usage a provider does not report. Elapsed-time checks do
not interrupt stalled awaits; configure provider timeouts and `tool_timeout`
separately. Existing `tool_result_max_chars` limits individual MCP result size.

**Admin panel** — these two budgets are also editable from the MCP tab's
**Defaults** pane, under a **Global loop budgets** section (they don't appear
in the per-server settings list, since they aren't overridable per server):

| Admin panel field | Config key | What it does |
|---|---|---|
| Total token budget | `max_total_tokens` | Stops starting new tool-calling rounds once cumulative reported tokens (input + output, including cached and tool-selection usage) reach this value, and moves straight to final synthesis. |
| Loop time budget | `max_duration_seconds` | Stops starting new tool-calling rounds once this many seconds have elapsed since the loop began (after discovery/selection/message construction), and moves straight to final synthesis. |

Both fields are blank by default (disabled). Entering `0` skips tool rounds
entirely and goes straight to synthesis; any other value must be a
non-negative number (whole number for the token budget). Clearing a field
back to blank removes the budget. As noted above, these are soft
thresholds — an in-flight round and the final synthesis call are not
interrupted and may push actual usage past the configured value.

The model handles tool errors gracefully — if a tool call fails (access denied, network error, invalid arguments, etc.), the error message is injected into the conversation and the model can retry with corrected arguments or explain the limitation in its final answer.

### No external agent framework — plain Python loop over native tool calling

The entire chaining mechanism is implemented as a single, bounded Python loop —
`run_tool_calling_loop()` in `server/inference/pipeline/mcp_tool_loop.py`.
There is **no LangChain, AutoGen, CrewAI, or any other agent-orchestration
library** involved, and none is required to get multi-step behavior. The
function has zero framework dependencies beyond `asyncio`/`logging`/`typing`:

```python
for iteration in range(max_iterations):
    result = await provider.generate_with_tools(messages, tools)   # native provider API
    if not result.tool_calls:
        return result.text                                         # done — final answer
    messages.append(result.assistant_message)
    for tool_call in result.tool_calls:
        tool_result = await mcp_manager.call_tool(tool_call.name, tool_call.arguments)
        messages.append({"role": "tool", "content": tool_result})  # fed back for next round
# iterations exhausted → one final call with tools=[] forces a text answer
```

(Simplified for illustration — the real implementation additionally handles
cancellation, per-tool error wrapping, and result truncation; see the linked
file for the exact code.) Everything the loop needs — the ability to describe
tools as JSON schemas and have the model request calls against them — is
already native to each supported provider's own API (OpenAI `tools`,
Anthropic `tool_use`, Gemini `FunctionDeclaration`, etc.). ORBIT's own code
is just the glue: build the tool list, call the provider, execute whatever
the model asks for via MCP, append the result, repeat.

This same loop is used **identically** by both invocation paths, so
multi-step chaining behaves the same way regardless of how the request got
there:

- the explicit `mcp-agent` skill (`MCPAgentStep`, `skill: "mcp-agent"`)
- [opportunistic mode](#opportunistic-mode-mcp_tools-capability) (`LLMInferenceStep`'s inline path, no `skill` field)

The only other dependency involved is the official [`mcp`](https://pypi.org/project/mcp/) Python SDK, which is a thin client for the Model Context Protocol itself (session/transport handling, tool discovery, `call_tool`) — not an agent framework, and it was already a project dependency before this feature existed.

### Real example: self-correcting multi-step chain

This is not just a theoretical loop — it self-corrects in practice. A live
test against the sample CRM server in `examples/mcp-server` produced this
sequence for a single user turn (server log, timestamps trimmed):

```
Round 1 → business-sample__search_opportunities(limit=100)
          ← MCP error: "Invalid arguments for tool search_opportunities:
             limit: too_big, maximum 25"
Round 2 → business-sample__search_opportunities(limit=25)   ← self-corrected
          ← success
Round 3 → final answer, synthesized from the returned opportunities
```

The model's first attempt used an out-of-range `limit`; the tool's
validation error was fed back as the tool result (wrapped in `<tool_result>`
tags to reduce prompt-injection risk), and the model corrected its own
argument on the very next round — no retry logic, no error-recovery code, no
external framework involved. This is the same self-correcting behavior
already shown in [Exploratory behaviour](#exploratory-behaviour) with the
filesystem server, just triggered by a tool-side validation error instead of
an access-denied error.

Two other useful multi-tool examples with the sample CRM server:

- *"Find the EMEA customer with the lowest health score and build a
  renewal-save account plan for them."* — requires `list_customers` to find
  the customer, then `build_account_plan` with that customer's id; two
  **different** tools chained in one turn based on reasoning over the first
  tool's result.
- *"Summarize the pipeline for EMEA and separately for APAC."* — may produce
  two `summarize_pipeline` calls (one per region) in the same turn.

See `examples/mcp-server/README.md` to run this server locally, and
`playbook-mcp-conversation.md` at the repo root for a fuller set of
multi-step, error-handling, and edge-case scenarios to test against it.

### Verifying it yourself

- Unit tests: `server/tests/test_inference/test_mcp_tool_loop.py` —
  `TestRunToolCallingLoop::test_single_tool_call_then_final_answer` and
  `test_exhaustion_forces_final_call_without_tools` assert the loop chains
  multiple rounds and correctly forces a final answer when
  `max_tool_iterations` is reached.
- Live check: any multi-step response includes one `sources` entry
  per tool call (see [Multi-step issue investigation](#github--multi-step-issue-investigation)
  for the shape), so you can count rounds directly from the response without
  reading server logs.

---

## How Tool Selection Works

There is no hardcoded routing or keyword matching in ORBIT. The model receives every available tool schema and decides on its own which tool to call, what arguments to pass, and whether to chain tools across multiple rounds.

### What the model sees

On every call to `generate_with_tools`, ORBIT sends the full list of available tool schemas alongside the conversation messages:

```json
{
  "messages": [...],
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "filesystem__list_directory",
        "description": "Get the contents of a directory at the specified path...",
        "parameters": {
          "type": "object",
          "properties": {
            "path": { "type": "string", "description": "Absolute path to the directory" }
          },
          "required": ["path"]
        }
      }
    },
    {
      "type": "function",
      "function": {
        "name": "filesystem__read_file",
        "description": "Read the complete contents of a file at the specified path...",
        ...
      }
    },
    {
      "type": "function",
      "function": {
        "name": "github__search_issues",
        ...
      }
    }
  ]
}
```

The model reads the descriptions and parameter schemas and selects the best-fitting tool — or no tool, if it can answer directly. ORBIT executes the selection and feeds the result back. All reasoning happens inside the model.

### What drives good (or bad) tool selection

| Factor | Impact |
|--------|--------|
| **Tool description quality** | The MCP server's description is what the model reads. Vague descriptions lead to wrong picks or missed tools — this is the single biggest lever and it's set by the MCP server, not ORBIT |
| **Number of tools visible** | More tools = more tokens consumed per round + higher chance of confusion when tools overlap. Use the `mcp_servers` allowlist to scope what the model sees |
| **Model capability** | GPT-5.6, Claude Sonnet, and Gemini Pro reliably select correct tools in complex multi-step scenarios. Smaller models (GPT-5.4-mini, Gemma 4 E2B, llama.cpp direct) are less reliable when many tools are available or the query is ambiguous |
| **System prompt** | You can guide tool preference in the adapter's system prompt: *"When asked about files, use the filesystem tools. When asked about code, use the GitHub tools."* |
| **Query specificity** | `"List files in /config"` → deterministic single-tool call. `"Tell me about the project"` → the model may explore with multiple tools across several rounds |

### Exploratory behaviour

The model often uses one tool to orient itself before calling a more targeted one. This is intentional and expected — it mirrors how a developer would navigate an unfamiliar codebase. In the live test earlier:

```
Query: "What files are in the root of the orbit repo?"

Round 1 → filesystem__list_directory(path="/")          ← access denied
Round 2 → filesystem__list_directory(path="/Users/.../orbit")  ← correct
Round 3 → final answer
```

The model received the access-denied error as a tool result and corrected its own argument on the next round, without any intervention from ORBIT.

### Scoping tools with the `mcp_servers` allowlist

If you have multiple servers configured, every tool from every server is visible to the model by default. For a query like *"what's in the config directory?"* the model will likely pick the right tool, but it's burning tokens on irrelevant GitHub and Slack schemas.

Scope what the model sees using `mcp_servers` in the adapter config:

```yaml
# config/adapters/mcp-agent.yaml
capabilities:
  mcp_servers:
    - "filesystem"   # model only sees filesystem tools for this adapter
```

You can run multiple skill adapters with different scopes and expose each one as a separate skill:

```yaml
# filesystem-only skill adapter
- name: "mcp-files-chat"
  type: "mcp_agent"
  capabilities:
    skill_name: "mcp-files"
    mcp_servers: ["filesystem"]

# GitHub-only skill adapter
- name: "mcp-github-chat"
  type: "mcp_agent"
  capabilities:
    skill_name: "mcp-github"
    mcp_servers: ["github"]
```

This keeps context windows lean and makes tool selection more deterministic.

### Model recommendations by use case

| Use case | Recommended provider/model |
|----------|---------------------------|
| Complex multi-server, multi-step tasks | `openai` / `GPT-5.6`, `anthropic` / `claude-sonnet-4-6` |
| Single-server tasks, cost-sensitive | `openai` / `GPT-5.4-mini`, `gemini` / `gemini-3.1-flash` |
| Local via Ollama (CPU/GPU) | `ollama` / `qwen3.5-4b-cpu` or `qwen2.5-3b-cpu` *(good balance)*, `functiongemma-cpu` *(fastest tool selection, thin final answers)* |
| Self-hosted GPU server, high throughput | `vllm` (API mode, server started with `--enable-auto-tool-choice --tool-call-parser <parser>`) |
| Private / offline, API mode (llama-server) | `llama_cpp` / `gemma4-e2b-api` |
| Private / offline, direct mode | `llama_cpp` / `gemma4-e2b-direct-cpu` *(less reliable on complex tool selection)* |

---

## Security Considerations

MCP servers can execute arbitrary commands (stdio) or reach external networks
(Streamable HTTP). ORBIT treats them as privileged:

- **Admin-only configuration.** Server URLs and commands are set in YAML, never accepted from request bodies.
- **Per-adapter allowlist.** The `mcp_servers` capability limits which servers a given skill adapter can reach.
- **Secrets via environment variables.** Use `${VAR}` — values are never logged or included in responses.
- **Timeouts and iteration cap.** `tool_timeout` aborts hung calls; `max_tool_iterations` bounds cost and loop risk. Both are per-client, so raising them for one slow server does not loosen the bound on the rest — and note `max_tool_iterations` resolves to the *most permissive* server a request can reach, so keep the `mcp_servers` allowlist narrow.
- **Result truncation.** Tool result previews in `sources` are capped at 2 000 characters to prevent leaking large payloads.
- **Prompt-injection risk.** Tool results are untrusted text injected into the model context. Keep MCP servers narrowly scoped and consider result size limits for production deployments.
- **Opportunistic mode widens exposure.** It moves from per-request opt-in (client sends `skill: "mcp-agent"`) to per-adapter default-on for every conversational turn. Leave `allow_opportunistic` at its `false` default and opt in one server at a time, rather than setting it as a shared default under `mcp_clients:` (which would also opt in servers added later).
- **Always pair `mcp_tools: true` with a narrow `mcp_servers` allowlist** — in opportunistic mode, tool schemas are sent on every message the adapter receives, not only on messages that end up invoking a tool.

---

## Troubleshooting

### "MCP client is not enabled"

Set `mcp_clients.enabled: true` in `config/mcp_clients.yaml` (or wherever `mcp_clients` is configured).

### "No MCP tools available"

- Check that at least one server entry has `enabled: true`.
- For stdio servers, verify the command is on `$PATH` (e.g. `which npx`).
- Check server startup logs — the manager logs `MCP server '<name>': discovered N tools` on first use.

### Tool discovery times out on a server that works with other clients

If the log shows `tool discovery timed out ... set protocol: legacy`, the
server most likely ignores the 2026-07-28 `server/discover` probe. Set
`protocol: legacy` on its entry. See [Protocol versions](#protocol-versions).

### Tool calls time out

Increase `tool_timeout` — set it on the specific server entry rather than at the `mcp_clients:` level, so the rest keep the tighter budget. For stdio servers using `npx -y`, the first call may be slow due to npm package download; subsequent calls (with a warm npm cache) are faster.

### Model calls the wrong tool or ignores tools entirely

- **Too many tools:** scope the adapter to fewer servers with `mcp_servers` in capabilities.
- **Weak tool descriptions:** the MCP server's `description` field drives selection — nothing in ORBIT can compensate for a vague description. Check what `list_tools()` returns from the server.
- **Model too small:** switch to a larger model. Tool selection is a reasoning task — GPT-5.4-mini and Gemma 4 E2B struggle when multiple tools have overlapping descriptions.
- **System prompt:** add tool-use hints to the adapter's system prompt to steer the model.

### "generate_with_tools not implemented" error

The configured `inference_provider` does not support native tool calling. Use one of: `openai`, `anthropic`, `gemini`, `xai`, `ollama`, `ollama_cloud`, `llama_cpp` (API mode recommended), or `vllm` (API mode). Note `vllm` in **direct/in-process mode** raises this error on purpose — switch it to API mode. See [Supported Inference Providers](#supported-inference-providers).

### Tool results look wrong / server errors

The MCP server returns `isError: true`. The error message is passed back to the model as the tool result, so the model can acknowledge the failure in its final answer. Check the server-side logs for the underlying cause.

### `mcp_tools` capability has no effect / model never calls tools opportunistically

Opportunistic mode is disabled by default even if the adapter sets
`mcp_tools: true` — check that at least one server the adapter can reach sets
`allow_opportunistic: true` in `config/mcp_clients.yaml`. Both switches are
required, and the server-side one is per-client: if the adapter's `mcp_servers`
allowlist names only servers that did not opt in, the turn falls back to plain
generation (with the "no opportunistic MCP tools were discovered" warning in the
logs). See [Opportunistic Mode](#opportunistic-mode-mcp_tools-capability).

### Every response is slower / costs more, even when no tool is used

In opportunistic mode, tool schemas are sent to the model on every
conversational turn, not only turns that end up calling a tool. Narrow the
adapter's `mcp_servers` allowlist, or consider whether the explicit
`mcp-agent` skill (client opts in per-request) is a better fit than
always-on opportunistic mode for this adapter.

### HTTP transport: 401 Unauthorized

- Verify `headers.Authorization` in `mcp_clients.yaml` matches what the server expects.
- Use `${ENV_VAR}` syntax and confirm the variable is set in the environment before starting ORBIT.
- For servers that require a specific scheme, set the header value directly:
  ```yaml
  headers:
    Authorization: "ApiKey ${MY_API_KEY}"
  ```

### "requires OAuth login" error / `oauth2` server never discovers tools

The server logs a clear message pointing at `./bin/orbit.sh mcp login <name>`
whenever an `auth: {type: oauth2}` server has no valid stored token (never
logged in, or a rejected/revoked refresh token). Run `mcp login <name>`,
then `mcp status` to confirm a token is stored, and retry. See
[playbook-mcp-oauth-login.md](playbook-mcp-oauth-login.md) for the full
walkthrough and troubleshooting.

### HTTP transport: connection refused or timeout

- Confirm the server is reachable at the configured `url`.
- The HTTP transport (`streamable_http_client`) uses POST requests — ensure the endpoint accepts POST, not GET.
- Some servers require the path to end in `/mcp` or a specific route; check the server's documentation.

---

## Testing the HTTP Transport

A self-contained FastMCP test server ships at `server/tests/test_services/mcp_http_test_server.py`. It exposes three tools over HTTP (`echo`, `add`, `fail_always`) and optionally enforces Bearer-token auth. Use it to verify the `http` transport end-to-end without needing an external service.

### Start the test server

```bash
# No auth
python server/tests/test_services/mcp_http_test_server.py --port 9999

# With Bearer-token enforcement
python server/tests/test_services/mcp_http_test_server.py --port 9999 --token test-secret
```

### Run the built-in smoke test

The `--smoke-test` flag connects to a running server via `MCPClientManager`, discovers tools, calls each one, and asserts on the results:

```bash
python server/tests/test_services/mcp_http_test_server.py --smoke-test --port 9999 --token test-secret
```

Expected output:

```
Discovering tools …
  Found: ['test-server__echo', 'test-server__add', 'test-server__fail_always']
Calling echo …
  Result: 'hello MCP'
Calling add …
  Result: '10'
Calling fail_always (expect Tool error) …
  Result: 'Tool error: intentional test failure'

All smoke tests passed.
```

### Point an ORBIT adapter at the test server

```yaml
# config/mcp_clients.yaml
servers:
  - name: "test-server"
    transport: "http"
    url: "http://127.0.0.1:9999/mcp"
    headers:
      Authorization: "Bearer test-secret"
    enabled: true
```

Then send requests through ORBIT with `"skill": "mcp-agent"` — the model will pick from `test-server__echo`, `test-server__add`, and `test-server__fail_always`:

```bash
# Triggers test-server__echo
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: test-1" \
  -d '{"messages":[{"role":"user","content":"Echo back the message: hello from orbit"}],"skill":"mcp-agent"}'
```

```bash
# Triggers test-server__add
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: test-2" \
  -d '{"messages":[{"role":"user","content":"What is 42 plus 58?"}],"skill":"mcp-agent"}'
```

```bash
# Triggers test-server__fail_always (tests error-path handling)
curl -X POST http://localhost:3000/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "X-Session-ID: test-3" \
  -d '{"messages":[{"role":"user","content":"Call the fail_always tool and tell me what happened"}],"skill":"mcp-agent"}'
```

A successful `add` response will include a `sources` entry showing the tool call and its result:

```json
{
  "response": "42 + 58 = 100",
  "sources": [
    {
      "type": "mcp_tool_call",
      "tool": "test-server__add",
      "arguments": {"a": 42, "b": 58},
      "result_preview": "100"
    }
  ]
}
```

> For a production configuration, replace `test-secret` with an environment
> variable reference such as `${MCP_TOKEN}`, and ensure it is set where ORBIT
> runs. Also list `test-server` in the `mcp-agent-chat` adapter's
> `mcp_servers` allowlist when that adapter should be restricted to it.

### Unit tests

Transport selection and header construction are covered by the unit-test suite:

```bash
# From repo root:
/path/to/venv/bin/python -m pytest server/tests/test_services/test_mcp_client_service.py -v
```

Key test classes:

| Class | What it verifies |
|-------|-----------------|
| `TestExpandHeaders` | Header env-var expansion and explicit authorization handling; legacy `token` is ignored |
| `TestOpenSessionTransportSelection` | `http` routes to `streamable_http_client`, correct `Accept` header injected, unknown transport raises |

---

## Implementation Reference

| Component | File | Role |
|-----------|------|------|
| MCP client manager | `server/services/mcp_client_service.py` | Singleton; connects to servers, caches tool schemas, executes `call_tool`. `setting(server, key)` resolves per-client overrides over the `mcp_clients:` defaults; `opportunistic_servers()` and `max_tool_iterations_for()` resolve the two per-request settings |
| Shared tool-calling loop | `server/inference/pipeline/mcp_tool_loop.py` | `run_tool_calling_loop()`; used by both `MCPAgentStep` and `LLMInferenceStep`'s inline path |
| Agent pipeline step | `server/inference/pipeline/steps/mcp_agent.py` | `MCPAgentStep`; explicit-skill entry point, delegates to `run_tool_calling_loop()` |
| LLM step guard | `server/inference/pipeline/steps/llm_inference.py` | Skips LLM for `type == mcp_agent` (line ~78); `_should_run_mcp_tools`/`_run_inline_mcp_tools` implement opportunistic mode |
| Pipeline registration | `server/inference/pipeline/pipeline.py` | `MCPAgentStep` added before `ImageGenerationStep`; streaming `done` payloads include `sources` for both the explicit and opportunistic paths |
| `AdapterCapabilities.mcp_tools` / `.mcp_servers` | `server/adapters/capabilities.py` | Opportunistic-mode capability flags; `mcp_servers` allowlist shared with the `mcp-agent` skill |
| `ToolCallingResult` | `server/ai_services/services/inference_service.py` | Normalized result type returned by `generate_with_tools` |
| OpenAI tool calling | `server/ai_services/implementations/inference/openai_inference_service.py` | `generate_with_tools` via `chat.completions` |
| Anthropic tool calling | `server/ai_services/implementations/inference/anthropic_inference_service.py` | `generate_with_tools` + OpenAI↔Anthropic message conversion |
| Gemini tool calling | `server/ai_services/implementations/inference/gemini_inference_service.py` | `generate_with_tools` via `FunctionDeclaration` |
| xAI tool calling | `server/ai_services/implementations/inference/xai_inference_service.py` | `generate_with_tools` (OpenAI-compatible) |
| Ollama tool calling | `server/ai_services/implementations/inference/ollama_inference_service.py` | `generate_with_tools` via `/api/chat`; `_normalize_messages_for_ollama` for loop history |
| Ollama Cloud tool calling | `server/ai_services/implementations/inference/ollama_cloud_inference_service.py` | `generate_with_tools` via the `ollama` SDK; reuses `_normalize_messages_for_ollama` |
| llama.cpp tool calling | `server/ai_services/implementations/inference/llama_cpp_inference_service.py` | `generate_with_tools` for API and direct modes |
| vLLM tool calling | `server/ai_services/implementations/inference/vllm_inference_service.py` | `generate_with_tools` (API mode only; direct mode raises `NotImplementedError`) |
| Skill adapter config | `config/adapters/mcp-agent.yaml` | `mcp-agent-chat` adapter; exposes as `mcp-agent` skill |
| Server config template | `config/mcp_clients.yaml` | Defaults plus example server definitions and per-client overrides |
| Adapter registry | `config/adapters.yaml` | Imports `mcp-agent.yaml` |
| OAuth login/status CLI | `bin/orbit/commands/mcp.py` | `mcp login`/`mcp status`; local-filesystem-only, no admin API involved |
| OAuth token storage | `server/services/mcp_oauth_token_storage.py` | `FileTokenStorage`; shared by the CLI and the running server |
| OAuth connection wiring | `server/services/mcp_client_service.py` | `MCPClientManager._build_oauth_provider`, `_find_oauth_error` |
| Design document | `docs/adapters/mcp-client-skill.md` | Original architecture design and phased plan |
| Admin panel OAuth UI | `server/admin/admin_panel/tabs/mcp.js` | Create/edit OAuth 2.0 servers, `oauth_status`/`connection_status` indicators; see `docs/roadmap/complete/mcp-oauth-admin-panel.md` |

### `ProcessingContext` additions

| Field | Type | Description |
|-------|------|-------------|
| `sources` | `List[Dict]` | Populated by `MCPAgentStep` (or `LLMInferenceStep`'s opportunistic path) with one entry per tool call: `{type, tool, arguments, result_preview}` |
| `mcp_tools` | `bool` | Opportunistic-mode capability flag, resolved from the (possibly skill-swapped) adapter's `capabilities.mcp_tools` |
| `mcp_servers_allowlist` | `Optional[List[str]]` | Opportunistic-mode server allowlist, resolved from `capabilities.mcp_servers` |

### `ToolCallingResult` fields

| Field | Type | Description |
|-------|------|-------------|
| `text` | `Optional[str]` | Final model answer (`None` when the model made tool calls) |
| `tool_calls` | `Optional[List[Dict]]` | Parsed tool calls: `[{id, name, arguments}]` |
| `assistant_message` | `Dict` | OpenAI-format message to append to the conversation history |
| `finish_reason` | `str` | Provider stop reason (`"stop"`, `"tool_calls"`, etc.) |

---

## Future Work

- **Human-in-the-loop approval** — annotate tools as read-only vs. write, and surface a confirmation step for state-changing calls.
- **Resources and prompts** — v1 supports tools only. `list_resources` and `list_prompts` are future additions.
- **User-supplied MCP servers** — v1 restricts server configuration to admins. Allowing trusted users to supply their own servers at request time is a future capability.
- **Streaming tool-call progress events** — emit an SSE event for each tool invocation so the client can show "Calling github__search_issues…" in the UI before the final answer arrives.
