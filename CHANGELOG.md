# Changelog

## [Unreleased]

### Security
- **Metrics endpoints accepted a password without 2FA**: with `auth.two_factor` enabled, HTTP Basic on `/metrics`, `/metrics/json` and `/ws/metrics` let in accounts enrolled in 2FA, or in a `required_for_roles` role, on their password alone. These accounts are now refused and must use a session. ([GHSA-mqv8-x7rr-m2xh](https://github.com/schmitech/orbit/security/advisories/GHSA-mqv8-x7rr-m2xh))
  - **Breaking:** a Prometheus scraper using such an account will get 401. Give it its own `auditor` account without 2FA. [Details](docs/authentication.md#two-factor-authentication-2fatotp)
- **TOTP codes could be reused**: with `auth.two_factor` enabled, someone with an account's password and a current code could reuse that code to open more sessions, and simultaneous requests could complete one pending login several times. Each code, including the one that confirms enrollment, now works once, and each pending login creates one session. The new `mfa_used_totp` table is created at startup; no upgrade step. ([GHSA-9pqm-3gq6-v9cw](https://github.com/schmitech/orbit/security/advisories/GHSA-9pqm-3gq6-v9cw))
- **Revoked API keys could still delete their files**: `DELETE /admin/conversations/{session_id}` deleted files without checking that the key was still active, unexpired and allowed for the caller. It now returns 401 before deleting anything, like `/api/files/*`.
- **Conversation deletes ignored the login requirement**: `DELETE /admin/conversations/{session_id}` and `DELETE /admin/chat-history/{session_id}` accepted an API key alone even when `auth.require_authenticated_user`, or the adapter's `requires_authenticated_user`, requires a user. They now return 401 without a valid user token; an adapter that opts out still allows anonymous deletes. An invalid key on the chat-history route now returns 401 instead of 500.
- **Query cache could return another caller's reply**: with `internal_services.cache.query_cache.enabled` on (the shipped default is off), two callers sending the same message to the same adapter within the TTL (30s by default) shared one cached reply, which could contain the first caller's conversation history. Entries are now reused only for the same API key, user and session, and streamed replies are no longer served to non-streaming requests. The cache is also off when `query_cache.enabled` is not set; it used to be on. ([GHSA-7wgm-pv9g-hm9x](https://github.com/schmitech/orbit/security/advisories/GHSA-7wgm-pv9g-hm9x))

### Core Features
- **SearchApi web search provider**: Added `searchapi` as an external search backend for Google results (`server/web_search/providers/searchapi.py`, registered in `registry.py`), with a disabled `web-search-searchapi` adapter. Requires `SEARCHAPI_API_KEY`. No default changes.

### Bug Fixes
- **Query cache returned the wrong reply for changed requests**: with `query_cache.enabled` on, regenerating a reply, or repeating a message with another `language`, `source_language` or `target_language`, or with `return_audio`, within the TTL returned the earlier cached reply. Regenerating now always produces a new reply, languages are cached separately, and audio requests skip the cache.
- **Deleting a conversation kept its messages for user-restricted keys**: with an API key limited by `allowed_user_ids` or `allowed_emails`, history was never cleared, although `DELETE /admin/conversations/{session_id}` reported success. The logged-in user is now passed along, so messages, and the vector chunks of the conversation's files, are deleted.
- **Failed conversation deletes no longer report success**: `DELETE /admin/conversations/{session_id}` returned 200 when the messages could not be deleted, for example on a database error. It now returns 500; files already deleted stay deleted, and the request can be retried.
- **File deletes and reprocessing for email-restricted keys**: with an API key limited by `allowed_emails`, the `/api/files` delete and reprocess routes could not resolve the key's adapter, so they used the global provider settings and could leave old vector chunks behind.
- **File indexing timeouts are reported to the uploader**: a file that times out during processing now shows `failed` with the timeout message in its status. Other errors show a generic message. ([#498](https://github.com/schmitech/orbit/issues/498), [#499](https://github.com/schmitech/orbit/pull/499))
- **Reprocessed files no longer show an old error**: reprocessing a file now clears the error from its previous run, and a failure stores its error before marking the file `failed`. A status check no longer reports an earlier timeout as the cause of a new failure.
- **Semantic chunking no longer misses splits on empty embeddings**: with `use_advanced` on, an all-zero embedding produced a `NaN` similarity, so topic boundaries near it could be missed. It now counts as no similarity (`0.0`). ([#501](https://github.com/schmitech/orbit/pull/501))

## [2.3.5] - 2026-12-21

### Security
- **Operator role could still run commands through adapter files**: deleting or toggling an adapter rewrote its file line by line without re-checking it, so a crafted multi-line value could leave a top-level `mcp_clients:` block with a stdio command behind. Both routes now reject the edit with 422, and the server ignores (with a warning) any top-level key except `adapters:` in a file under `config/adapters/`, however it was written. ([GHSA-95j5-cvrx-mpcq](https://github.com/schmitech/orbit/security/advisories/GHSA-95j5-cvrx-mpcq))

## [2.3.4] - 2026-12-19

### Security
- **Operator role could leak server secrets through MCP servers and adapters**: a `${VAR}` reference in an HTTP MCP server's or adapter's url, headers or auth was expanded from the server's environment and secrets and sent to a url the operator chose. Only `admin` may now add secret references or credential fields, or change the url of a server or adapter that has credentials; other edits return 403. Malformed adapter YAML (repeated names, deep nesting, alias cycles) now returns 422. ([GHSA-xv37-8qqc-j674](https://github.com/schmitech/orbit/security/advisories/GHSA-xv37-8qqc-j674))
- **Skills bypassed their adapter's login requirement**: a key for a public adapter could call a skill whose adapter requires an authenticated user, without a user token. Skills now apply that adapter's `requires_authenticated_user`, on every chat route, autocomplete and A2A. ([GHSA-2gwv-mqj8-v8gj](https://github.com/schmitech/orbit/security/advisories/GHSA-2gwv-mqj8-v8gj))
  - **Breaking:** the message queue, whose messages carry no user, now refuses adapters that require one. Under strict mode, set `requires_authenticated_user: false` on the adapters the queue should serve.

## [2.3.3] - 2026-12-18

### Security
- **`user-manager` could take over admin accounts**: it could reset an existing admin's password and sign in as them, or create or promote an admin. A caller can now only assign roles, and only manage accounts, whose permissions it already holds; anything beyond that returns 403. Covered: register, role changes, password reset, delete, deactivate, activate and 2FA reset. `admin` is unaffected. ([GHSA-gv84-pf58-vjf8](https://github.com/schmitech/orbit/security/advisories/GHSA-gv84-pf58-vjf8))
- **Promoted users kept their old session**: each session now records the user's authorization version, which every role change increments in the same write. Older sessions are rejected, so a promoted account must log in again and pass the 2FA its new role requires. A delegated change also applies only if the account's roles haven't changed since the check, so an admin promoting the account at the same moment can't turn it into a change to an admin.
  - **Upgrade step (SQLite, Postgres):** new `authz_version` column on `users` and `sessions`. Add it to an existing database, without losing data, with `ALTER TABLE users ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;` and `ALTER TABLE sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;`. Until then the server logs these statements and refuses all logins and sessions. MongoDB needs no step. [SQLite schema](docs/sqlite-schema.md#version-history)

## [2.3.2] - 2026-12-16

### Security
- **Operator role could still execute code on the host** through adapter configs. Intent templates now render in a sandbox, and two related routes are closed. ([GHSA-mvw5-76xr-v5h2](https://github.com/schmitech/orbit/security/advisories/GHSA-mvw5-76xr-v5h2))
  - **Breaking:** adapter files saved or imported through the admin API may only contain `adapters:` at the top level.
  - **Breaking:** custom circuit breaker event handlers must be listed in `fault_tolerance.allowed_event_handlers` in `config.yaml`.

### Core Features
- **SQL intent adapters can require their configured embedding model**: set `require_configured_embedding: true` to fail at load instead of falling back to Ollama. [Configuration reference](docs/tutorial/adapter-configuration-reference.md)

### Bug Fixes
- **Embedding config changes no longer reuse an old client**: changing a provider's config now creates a new client. Already loaded adapters pick it up on reload.

## [2.3.1] - 2026-12-14

### Bug Fixes
- **Uploaded audio files are recognized again in chat**: with reranking enabled, the transcript of an uploaded audio file reached the LLM without its filename label, so the model replied that no audio file was provided. The `Content extracted from [filename]` label now survives reranking, and the filename is read from chunk metadata.
- **Reranking no longer changes how context is formatted**: reranked context now uses the same formatter, adapter and token budget as retrieval, so threaded skill requests keep the original adapter's format, custom formatters and `context_max_tokens` still apply, and truncation notices stay accurate ("Showing N of M"), counted per source for side-by-side composite results. The upload label is only added to uploaded-file content. [Plan](docs/roadmap/complete/reranker-context-formatting-parity.md)
- **OpenRouter speech-to-text works again**: with `openrouter` SDK 1.3.213, transcribing an uploaded audio file failed with `TypeAliasType.__call__() got an unexpected keyword argument 'data'`, because the SDK's `STTInputAudio` is now a type alias rather than a class. ORBIT now sends audio with the SDK's `STTInlineInputAudio` class.
- **Ollama now uses the configured thread count**: `num_threads` in Ollama presets was never sent, so local models could run slowly on every CPU thread. It now applies to chat, vision and model warm-up. Presets that already set it will start using that value.
- **Docker flavor images**: every flavor now loads the `simple-chat` adapter, so the bundled `default-key` no longer returns 401, and running containers report healthy instead of "unhealthy".

## [2.3.0] - 2026-12-13

### Security
- **Keyless callers can no longer read or write keyed chat sessions**: each session now has an owner record, and every read, write, edit and delete is checked against it, on chat, voice, A2A, threads and feedback. A change in ownership also cancels deletes and edits that were in progress. **Breaking:** keyless requests get 403 on sessions created with a key.
- Edits are stored as new versions (message ids unchanged). A delete also removes the conversation's threads and generation memory, and feedback requires the message to be visible to the caller.
- A warning is logged at startup when `api_keys.allow_default` is on while API keys are issued.
- New admin commands `orbit sessions release-ownership` and `orbit sessions resolve-denied` change who owns a chat session, with a required history choice, a preview and an audit record.
- New adapter capability `requires_api_key: true` refuses keyless callers of that adapter under `api_keys.allow_default` (HTTP chat, autocomplete, threads, feedback and `/ws/voice`); no effect when API keys are disabled. `requires_api_key_validation` now only controls passing the key to retrievers. **Deprecated:** realtime voice adapters relying on `requires_api_key_validation: true` to refuse keyless callers still do for this release, with a startup warning; switch them to `requires_api_key: true`. [Capability reference](docs/adapters/capabilities/capability-reference.md)
- The shipped realtime voice adapters (OpenAI Realtime, Gemini Live, and the grounded realtime adapters) set `requires_api_key: true`: with `api_keys.allow_default`, keyless callers can no longer open paid realtime sessions. Deployments with `api_keys.enabled: false` are unaffected.
- **Revoked API keys lose access to their uploaded files**: every `/api/files/*` route now checks that the key is still active, unexpired and allowed for the caller, not just upload. Previously a deactivated or expired key could still list, read, query, reprocess and delete the files it had uploaded. Artifacts generated in keyless chat (images, video, documents, audio) are now returned inline only, with no download URL; they used to be stored under a shared placeholder owner. ([GHSA-36fr-cpmp-q22r](https://github.com/schmitech/orbit/security/advisories/GHSA-36fr-cpmp-q22r))

### Maintenance
- **Breaking schema change (SQLite, Postgres):** new `chat_session_owners` table and new `chat_history` columns. Databases created before this release must be recreated (chat history is not kept); until then chat history answers 503. The seed `install/orbit.db.default` has the new schema. [SQLite schema](docs/sqlite-schema.md#chat_session_owners)
- **Upgrade step (MongoDB with existing history):** stop every ORBIT server and worker, run `orbit migrate session-owners`, then start only upgraded servers. Until the migration has run, chat history answers 503. [Cutover procedure](docs/roadmap/complete/session-ownership-keyless-lanes.md#backfill-and-cutover)


## [2.23.2] - 2026-12-12

### Security
- **Realtime voice WebSocket now requires a valid API key**: `/ws/voice/{adapter_name}` skipped API-key validation when the adapter was named in the URL, letting anonymous callers use paid OpenAI Realtime / Gemini Live sessions and write into another tenant's `session_id`, locking its owner out. Connections now need a valid key (unless `api_keys.enabled: false` or `allow_default` is set), the `session_id` must belong to that key, and rejected handshakes get a proper 401/403/503. `GET /voice/status` also requires a valid API key. ([GHSA-3rf4-wv64-52j3](https://github.com/schmitech/orbit/security/advisories/GHSA-3rf4-wv64-52j3))
- **Operator role can no longer execute code on the host**: the non-admin `operator` role (`config.manage` / `adapters.manage`) could get remote code execution by registering a stdio MCP server with an arbitrary `command`, by setting an adapter `implementation` to any importable class (e.g. `subprocess.Popen`), or by rewriting `config.yaml` and restarting. Now creating a stdio MCP server or changing its `command`/`args`/`env` needs the admin role, as do writes to `config.yaml` (`PUT /admin/config` and `PUT /admin/config/sections/{key}`). Operators can still read the config and turn existing MCP servers on or off. Adapter `implementation` must be a class defined under `retrievers.implementations.` or `implementations.`; the loader enforces this, so it covers every way of writing an adapter config. ([GHSA-w4cx-pc8q-3cf3](https://github.com/schmitech/orbit/security/advisories/GHSA-w4cx-pc8q-3cf3))

## [2.23.1] - 2026-12-12

### Security
- **`/mcp` now restricted by client IP**: a spoofed `Host: localhost` header let remote callers invoke every MCP tool. `/mcp` now requires a loopback client or one in the new `security.mcp.allowed_client_networks`; forwarding headers count only from trusted proxies. **Breaking:** remote MCP clients and Docker host-to-container access must be listed in `allowed_client_networks`. ([GHSA-4jqg-h6hg-7wgv](https://github.com/schmitech/orbit/security/advisories/GHSA-4jqg-h6hg-7wgv))
- **Client-IP resolution behind proxies hardened** (rate limiting, admin allowlist and audit, login limiter, `/mcp`): `X-Forwarded-For` is read right to left past `trusted_proxies`, and malformed or proxy-only chains resolve to `unknown`. List every proxy hop in `trusted_proxies`. [Details](docs/rate-limiting-architecture.md#ip-address-extraction)
- **Launcher runs Uvicorn with `proxy_headers=False`** so ORBIT's own proxy policy decides the client IP; `X-Forwarded-Proto` is still honored from trusted proxies. If you run Uvicorn yourself, pass `--no-proxy-headers`.

## [2.23.0] - 2026-12-07

### Core Features
- Added **WebRouter** for keyless web search with optional full-page reading via `fetch_pages`. The adapter is disabled by default. ([#472](https://github.com/schmitech/orbit/pull/472), [#473](https://github.com/schmitech/orbit/pull/473))
- Added **Atlas Cloud** image and video generation. Disabled by default and requires `ATLASCLOUD_API_KEY`. ([#469](https://github.com/schmitech/orbit/pull/469))
- Added **MCP 2026-07-28 protocol support** for both ORBIT's `/mcp` server and its MCP client, while still working with older MCP servers and clients. The client tries 2026-07-28 first and falls back to the older handshake automatically. For a server that ignores the new probe, set `protocol: legacy` on its `mcp_clients.yaml` entry or in the admin panel. `orbit mcp login` uses the same setting, and the admin panel shows the version each server negotiated. The sample CRM server (`examples/mcp-server`) now uses the v2 TypeScript MCP SDK and serves both protocol versions. [Details](docs/roadmap/complete/mcp-2026-07-28-protocol-migration.md)

### Bug Fixes
- **MCP client**: a rejected OAuth token refresh or client registration now fails with the right error instead of a generic connection failure, because error-response logging no longer consumes response bodies the SDK needs.
- **`orbit mcp login`**: the loopback OAuth listener is now closed after every login attempt, Ctrl-C while waiting for the browser exits immediately instead of after the 300 s callback timeout, and the login's `protocol` setting now expands `${VAR}` placeholders the same way the server does.
- **Admin panel MCP tab**: a header or environment variable typed into the add row without clicking **+** is now used by Test connection, Create, and Save changes instead of being silently dropped. Previously Test connection ran without it, so a server needing an API-key header always failed the test and Create stayed disabled. A value with no name, a duplicate name, or an invalid name is now rejected with a specific message, and header names are compared case-insensitively (`X-API-Key` and `x-api-key` are the same header).
- **WebRouter** reuses search clients, fixes domain filtering, and accepts API keys only for named backends. Page reads handle redirects, skip duplicates, and respect the search timeout and text limits. [WebRouter settings](docs/adapters/web-search.md)
- **OpenRouter** skips empty messages to avoid Google AI Studio's `INVALID_ARGUMENT` error.

## [2.22.1] - 2026-12-03

### Security
- **Fixed query injection in Elasticsearch, MongoDB and HTTP intent adapters**: values extracted from a user's question could change the generated query or request path and read data outside the template's intended scope. Values that could alter a query's structure (quotes, backslashes, or control characters in JSON queries; `/`, `\`, `?`, `#`, `%`, `.` or `..` in URL paths) are now rejected, and a query that fails to render or parse now returns an error instead of falling back to an unfiltered search. `{% filter %}` blocks are no longer allowed in these templates. String request bodies for agent HTTP tools accept a new `body_format: json | text` option. SQL adapters were not affected. ([GHSA-8rc6-xvj3-j4pj](https://github.com/schmitech/orbit/security/advisories/GHSA-8rc6-xvj3-j4pj))
- **Fixed cross-tenant adapter access via A2A and message-queue adapter override**: an API key could set `metadata.adapter`/`skill` (A2A) or `adapter` (MQ) to query another adapter's datasource. The override must now match the key's adapter; otherwise A2A returns 403 and MQ publishes a `failed` envelope. It only selects a different adapter when API-key auth is disabled. **Breaking:** clients that used one key to reach several adapters need a key per adapter. ([GHSA-q34c-4jj4-w6rg](https://github.com/schmitech/orbit/security/advisories/GHSA-q34c-4jj4-w6rg))

### Core Features
- **SpecStream web search provider**: Added `specstream` as an external search backend (`server/web_search/providers/specstream.py`, registered in `registry.py`), with a disabled `web-search-specstream` adapter. Requires `SPECSTREAM_API_KEY`. No default changes.

## [2.22.0] - 2026-11-24

### Security
- **Fixed cross-tenant file access via `file_ids` in `/v1/chat`**: file ownership is now verified before searching a referenced file's collection. ([GHSA-xxrm-2pxg-6j3f](https://github.com/schmitech/orbit/security/advisories/GHSA-xxrm-2pxg-6j3f))

### Core Features
- **Laya decision provider**: Added `laya` as a fourth `decision_model` provider, running in-process instead of over HTTP. See `docs/adapters/decision-models.md`.
- **Keenable web search provider**: Added `keenable` as an external search backend, with a disabled `web-search-keenable` adapter.
- **Webz.io web search provider**: Added `webz` as a new external search backend, with a `web-search-webz` adapter. See `docs/adapters/web-search.md`. ([#453](https://github.com/schmitech/orbit/issues/453))
- **Configurable web search endpoints**: `httpx`-based web search providers now accept an `endpoint_url` override. See `docs/roadmap/complete/configurable-web-search-endpoints.md`.

### Maintenance
- PRs: #455 (wizard gemini model)

## [2.21.7] - 2026-11-23

### Maintenance
- Consolidated shared file-processing logic and simplified chunker setup. [Details](docs/roadmap/complete/file-processing-service-simplification.md)
- Unified extraction results while preserving compatibility with custom processors. Docling now converts each document once per extraction, and AI-OCR usage is billed to the correct request during concurrent extraction. [Details](docs/roadmap/complete/file-processing-unified-extraction-result.md)
- PRs: #454 (vertexai), #451 (claude models)

## [2.21.6] - 2026-11-22

### Maintenance
- **File processing service cleanup**: Simplified adapter-config lookup and processor-fallback logic in the hot path. No behavior change.
- **Completed the UberLLM → MartLLM rename**: Finished renaming the provider's module, class, and test file (previously only user-facing strings were renamed). No behavior change.

### Bug Fixes
- **OpenAI text-to-speech migration**: Streaming and downloads now use `gpt-realtime-2.1-mini` via the Realtime API; existing configs on retired TTS model IDs migrate automatically. ([#449](https://github.com/schmitech/orbit/issues/449))

## [2.21.5] - 2026-11-19

### Core Features
- **Hierarchical chunking strategy**: Added `HierarchicalChunker`, selectable via `chunking_strategy: "hierarchical"`. Chunks each document into one or more nested parent levels (optionally more than two, via `chunking_options.intermediate_chunk_sizes`) narrowing down to fine-grained leaf sentences; only leaves are embedded/searched, and a leaf hit's immediate parent text is attached as extra context at query time. See `docs/roadmap/complete/hierarchical-chunking.md`.
- **Context-enriched chunk metadata**: Every chunking strategy now stamps each chunk's metadata with `preceding_context`/`following_context` snippets from its neighboring chunks, plus `word_count`/`char_count`, via a new post-processing pass (`add_context_metadata()`) applied after chunking regardless of strategy. Improves retrieval context and debugging without requiring a new chunker. See `docs/roadmap/chunking/chunking-strategies.md`.
- **Recursive sentence chunking strategy**: Added `RecursiveSentenceChunker`, selectable via `chunking_strategy: "recursive_sentence"`. Prioritizes sentence boundaries ahead of paragraphs, falling back to clause-level (`,`/`;`) splitting and then words for an oversized single sentence — better suited than the default `recursive` strategy for prose-heavy or legal/academic documents with few paragraph breaks.

## [2.21.4] - 2026-11-16

### Bug Fixes
- **SQL retriever `initialize()` could crash on a fresh connection**: `connection` had no setter, so assigning a newly created connection to it raised `AttributeError` instead of storing it. Fixed on the shared base class for all SQL backends.
- **Firecrawl templates with a parameter always failed silently**: a base-class step meant to stay off for Firecrawl was re-enabling itself and extracting empty parameters, so every template candidate "failed" with no useful error.
- **Firecrawl template schema and v2 API support**: the template schema rejected several fields the retriever legitimately uses (`wait_for`, `mobile`, `screenshot`, etc.), and scrape requests used v1-only fields (`waitTime`, a top-level `screenshot` flag) that Firecrawl's v2 API now rejects.

### Maintenance
- **SQL connection-handling cleanup (MySQL/Postgres)**: Audited production reachability of each SQL retriever's connection-lifecycle methods, extracted shared `MySQLConnectionMixin`/`PostgreSQLConnectionMixin` so the `intent/`/`relational/` variants of each backend no longer duplicate connection setup/teardown, and deduplicated the repeated SELECT/WITH query-type check across all 8 SQL retrievers. No behavior change except one documented fix: Postgres's pooled path now always reuses its existing pool instead of silently falling back to an unpooled connection. Added 48 new regression tests. Full details: `docs/roadmap/complete/sql-connection-dedup-and-firecrawl-reconciliation.md`.
- **Firecrawl retriever reconciled with the base HTTP intent retriever**: Adopted search-cancellation support and a missing-required-parameter check (both were bugs in Firecrawl's version), and now tries the next template candidate on an empty result instead of stopping. Added 17 new regression tests.

## [2.21.3] - 2026-11-15

### Bug Fixes
- **Pinecone retriever embedded and searched twice per query**: `PineconeRetriever.get_relevant_context` called the shared base pipeline, discarded its result, then independently re-embedded the query and re-ran the vector search — doubling embedding-provider and Pinecone request volume (and cost) for every query. It now uses the shared base pipeline directly; results also gain the base pipeline's truncation/diagnostic metadata alongside Pinecone's `score`.

### Maintenance
- **Retrievers implementations cleanup**: Removed dead code and deduplicated repeated logic (file-database-path resolution, collection-not-found handling, collection-name resolution, SQL placeholder-style conversion, HTTP retry loops) across the SQL/vector/HTTP intent retrievers into shared helpers, and cached two previously-recomputed-per-request values (agent tool schemas, value-extractor regex patterns). Two regressions caught by review in the SQL placeholder-conversion consolidation were fixed with tests before release. No behavior change otherwise. Full details and remaining phased work: `docs/roadmap/retrievers-implementations-cleanup.md`.

## [2.21.2] - 2026-11-09

### Core Features
- **Atlas Cloud provider**: Added the OpenAI-compatible `atlascloud` inference provider. Configure it in `config/inference.yaml` with `ATLASCLOUD_API_KEY`.
- **MartLLM provider**: Added the OpenAI-compatible `martllm` inference provider. Configure it in `config/inference.yaml` with `MARTLLM_API_KEY`.

### Maintenance
- **Multimodal passthrough config cleanup**: Simplified redundant config construction when initializing the file retriever in the multimodal conversational implementation, with no behavior change.
- **Pipeline steps cleanup**: Deduplicated adapter-type checks, provider/rewrite-provider resolution, and MCP manager/tool-skill-registry lookups that were copy-pasted across the generation steps and MCP agent step, and replaced several ad hoc adapter-type checks with new `AdapterCapabilities` flags (`calls_main_llm`, `needs_text_inference_provider`, `uses_native_chat_format`, `prompt_rewrite_enabled`, the last also settable directly under an adapter's `capabilities:` section). No behavior change for existing adapters. Full plan and details in `docs/roadmap/complete/pipeline-steps-cleanup.md`.

## [2.21.1] - 2026-11-04

### Maintenance
- **Chat response post-processing cleanup**: Conversation and audit logging now happen concurrently instead of one after another, slightly reducing per-request latency. Minor cleanup of unused code paths in response handling, with no behavior change.
- **Conversation threading permission now reads from one place**: Whether an adapter can offer the "continue conversation" option was previously decided by two different mechanisms that could disagree. It now comes from a single, explicit setting per adapter, and every built-in adapter configuration declares it directly instead of relying on a guess based on the adapter's name.
- **More reliable "did this query actually return data?" signal**: SQL-based adapters now report explicitly whether a query returned data, rather than that being inferred indirectly, making the "continue conversation" option more consistently accurate for those adapters.

### Bug Fixes
- **Conversation threading could stay on for genuinely empty results**: A source explicitly reporting zero matching rows was sometimes treated as if no row count had been reported at all, which could let the "continue" threading option appear even though the query returned nothing.
- **Multilingual "no results" detection simplified and hardened**: Consolidated three separately maintained lists of "no results" phrases (across 7 languages) into one, removing drift between them, and fixed a couple of related false positives/negatives along the way — including a reply that said data was unavailable not always correctly ending the conversation thread.

## [2.21.0] - 2026-10-28

### Core Features
- **Follow-up query rewriting**: SQL/HTTP intent adapters can rewrite follow-up questions using the previous turn's query and parameters. Opt in with `supports_followup_rewrite: true`; compatible with intent clarification. Enabled on seven example adapters. See `docs/sql-retriever-architecture.md`.
- **Cheaper Inference provider**: Added the OpenAI-compatible `cheaperinference` provider, disabled by default. Configure it in `config/inference.yaml` with `CHEAPERINFERENCE_API_KEY`.

### Maintenance
- **Shared prompt parsing**: Consolidated message parsing across 11 OpenAI-compatible inference providers into a shared helper, with no behavior change.
- **API-key admin panel reads `id` only**: The admin panel's API-key tab now reads the canonical `id` field exclusively instead of the legacy `_id` field the list/detail endpoints also send, normalizing it once where responses are loaded.
- **Dropped the legacy `_id` field from API-key list/detail responses**: `GET /admin/api-keys` and `GET /admin/api-keys/{id}/detail` now return `id` only, completing `docs/roadmap/api-keys-drop-legacy-id-field.md`. The admin panel already reads `id` exclusively (previous entry); its `normalizeKeyRecord()` still tolerates a legacy `_id` from an older server as a transition fallback, with no functional effect now that the backend no longer sends it.

### Bug Fixes
- **New API-key controls**: Create responses now include the record ID, fixing Test Key, Rename, quota, renew, and deactivate/delete actions immediately after creation.
- **API-key prompt validation**: Key creation now returns 404 when the supplied system prompt does not exist.
- **Dark-mode toast**: Fixed the unreadable icon background in the Test Key success toast.

## [2.20.3] - 2026-10-25

### Maintenance
- **AI service reliability**: Improved concurrent batching for Gemini embeddings and OpenAI reranking, and moved blocking translation, image, and video work off the event loop.
- **Provider cleanup**: Consolidated common error logging, connection checks, reasoning settings, audio configuration lookup, and other duplicated code without changing provider-specific behavior. Provider errors containing braces no longer disrupt error handling.
- **Gemini client sharing**: Gemini services using the same API key now share a client, with safe concurrent creation and cleanup when services close.
- **Shared temperature/token-parameter capability hooks**: The OpenAI and Azure vision providers' duplicated logic for picking the right token-count parameter (`max_tokens`/`max_completion_tokens`/`max_output_tokens`) and for deciding whether a model accepts a custom `temperature` now lives on `OpenAIBaseService`/`AzureBaseService` instead of being copied per service. No behavior change; `azure_openai_inference_service.py`'s own hardcoded parameters are intentionally left as-is pending a separate decision.

## [2.20.2] - 2026-10-24

### Maintenance
- **Admin route cleanup**: Consolidated repeated pagination, configuration, adapter lookup, reload-job, and API-key state handling. Adapter operations now avoid repeated directory scans, and independent admin lookups run concurrently. Cost-report API-key labels use targeted, paginated, deduplicated queries while preserving suffix-collision handling. Adapter-reference detection (used by adapter delete) and adapter capability checks (template reload / test-query eligibility) moved out of the route layer into the adapter-config and capabilities modules, removing a duplicated inline check. A spike into the admin YAML editors (adapters/MCP/config.yaml) found the one genuinely shared primitive already shared and the rest genuinely different granularities, so no further unification there. `mcp.py`'s `list_mcp_servers` now resolves every HTTP-transport server's OAuth status concurrently via `asyncio.gather` instead of one at a time — and `FileTokenStorage`'s file reads/writes (`services/mcp_oauth_token_storage.py`) now run via `asyncio.to_thread`, since without that the `gather` didn't actually overlap the blocking file I/O each status check does. The remaining Phase 3 items (MCP config write lock granularity, caching resolved adapter capability tuples, `config.py` section load/parse redundancy) were each left as-is per their own roadmap wording — none has a triggering condition (frequent/bulk writes, measured latency, a tight-loop caller) that has actually occurred. No API behavior changes. `docs/roadmap/admin-routes-cleanup.md` is now complete.

### Bug Fixes
- **Code block chunking**: Fixed fenced-code detection for prose containing backticks, tilde fences, and nested or unmatched fences. Streaming chunking also respects longer backtick fences instead of closing them early.

## [2.20.1] - 2026-10-23

### Security
- **Health endpoints now require admin authentication**: `/health` exposed eleven endpoints with no credential required, including two that changed server state — resetting an adapter's circuit breaker and toggling thread-pool log verbosity — plus nine read endpoints disclosing adapter topology, circuit-breaker history, and cache/thread-pool statistics to anyone. Only the bare liveness check (`GET /health/`) remains anonymous; every other endpoint now requires the same admin session or credentials used elsewhere in the dashboard. Error responses on these endpoints no longer leak raw exception text, and the surface is no longer excluded from rate limiting (GHSA-5wx2-h979-qq6w).
- **Fetch pipeline step now blocks CGNAT and multicast addresses**: The `fetch` adapter type's SSRF guard checked a hand-picked list of `ipaddress` properties that didn't include the 100.64.0.0/10 carrier-grade NAT range, letting a `fetch` request reach cloud metadata services hosted there (e.g. Alibaba Cloud's 100.100.100.200). The guard now uses `ipaddress`'s own public-routability check plus an explicit multicast check, closing that gap without regressing any previously blocked range (GHSA-263m-vjvx-mmph).

### Maintenance
- **Resolved ruff B008 warnings across the route layer**: FastAPI's `Depends(...)`/`Body(...)` argument-default idiom was tripping bugbear's mutable-default-argument check in 131 places across the admin and auth routes. `ruff.toml` now lists these as immutable calls (`extend-immutable-calls`) so the pattern no longer flags, with no changes to route code itself.

### Bug Fixes
- **Streaming sentence detector no longer splits sentences on words that end like abbreviations**: The TTS sentence boundary check matched any text ending in a known abbreviation suffix (e.g. `ed.`, `ms.`, `co.`), so sentences ending in words like "finished.", "items.", or "Mexico." were never flagged as complete and got merged with the following sentence. The check now compares the whole last word (stripped of leading punctuation such as quotes, brackets, or dashes) against the abbreviation list instead.
- **Markdown clean-up no longer rewrites code inside fenced code blocks**: Chat response formatting applied its list-marker, bold/italic, and heading fixes to the entire message, including fenced code blocks, so code like `a * b * c` was mangled into `a *b* c`. List-marker spacing was also too broad, inserting a space into `**bold**`/`*italic*` markers, `---` rules, and negative numbers like `-5` as if they were list items. Prose fixes now skip fenced code blocks entirely, and the list-marker fix only applies before a letter.

## [2.20.0] - 2026-10-22

### Core Features
- **Automatic model selection ("Auto" routing)**: Adapters can now offer an "Auto" option in the model picker, alongside their regular model choices. When selected, ORBIT uses a lightweight decision model to judge how much reasoning a request needs and automatically routes it to a cheaper/faster or more capable model accordingly — similar to GitHub Copilot's "Auto" model picker. If routing can't make a confident decision for any reason, the request just uses the adapter's normal default model, so it never fails or hangs the request. See `docs/adapters/auto-model-selection.md`.

## [2.19.1] - 2026-10-21

### Security
- **Chat audit trail no longer trusts a client-supplied IP**: The chat endpoints now resolve the client IP the same trusted way the rate limiter and admin IP allowlist already do, instead of taking it from a header the caller controls. This keeps audit logs, request logs, and chat history attributing requests to the real client rather than whatever address was sent in (GHSA-vmr6-q95v-7f9q).
- **Metrics endpoints now require admin authentication**: `/metrics` and `/metrics/json` previously returned resource usage, request/error rates, and internal endpoint paths to anyone, with no login required. They now require the same admin session or credentials already used elsewhere in the dashboard, matching the real-time metrics WebSocket, which was already protected (GHSA-8vxv-44px-mpw4).

## [2.19.0] - 2026-10-20

### Core Features
- **OpenAI decision model provider**: Added `openai` as a third `decision_model` provider alongside Ollama and TypeSafe, calling OpenAI's hosted Decisions API (`gpt-6-luna`) over plain HTTP. ORBIT converts the shared `choice`/`noul`/`score` question and answer shape to and from OpenAI's own wire format, so an adapter can switch providers by changing one line. Configured in `config/decision.yaml` (`decision_models.openai`, using the existing `OPENAI_API_KEY`); a `ticket-triage-openai` example adapter is included.

### Security
- **No more hardcoded default admin password in Docker images**: The Docker and flavor images baked in a constant `ORBIT_DEFAULT_ADMIN_PASSWORD=ChangeMe!2026` and shipped a seed database with a pre-created `admin` account using that password, giving anyone who read the Dockerfile a pre-auth path to a fully privileged admin login. The entrypoints now generate a random, policy-compliant password on first boot (printed once to the container log) and remove any `admin` row still carrying the known default hash, including on upgrades of existing data volumes. Restarting a container that already has an admin account no longer requires the generated password to be re-supplied (GHSA-x7j2-phmx-4wmj).
- **Uploaded files no longer stored with a plaintext API key**: File ownership and storage paths previously kept the raw uploader API key around in the database and on disk. Both now use a one-way hash instead, closing an at-rest exposure in the file upload feature (GHSA-mqqp-549x-j92q).
- **File upload no longer accepts path traversal in filenames**: An uploaded file's name is now reduced to a safe basename before use, and the storage layer rejects any path that would land outside the uploads directory, closing a write-outside-storage-root issue in the file upload feature (GHSA-f946-p3h8-h2f2).

## [2.18.7] - 2026-10-19

### Core Features
- **MCP server picker for adapter creation**: "Allowed MCP servers" on the passthrough, multimodal, and MCP agent create forms is now a pick-from-a-list chip picker, instead of typing exact server names by hand. For passthrough/multimodal it only lists servers usable for opportunistic tool calling and is disabled (selection preserved) until "Enable opportunistic MCP tool calling" is turned on; the MCP agent form lists every enabled server since its allowlist is always active.
- **DeepSeek web search provider**: Added `deepseek` as a new external search backend for the `web-search` adapter type, alongside DuckDuckGo, Brave, Serper, Tavily, SearXNG, Google PSE, and Perplexity.

## [2.18.6] - 2026-10-18

### Core Features
- **Skill picker for adapter creation**: When creating a passthrough or multimodal adapter in the admin panel, "Available skills" and "Auto-routable skills" are now pick-from-a-list checkboxes populated from the skills already configured elsewhere, instead of typing comma-separated names by hand. The list always reflects the adapter configuration currently in effect, including changes made by other workers in a multi-worker deployment.

## [2.18.5] - 2026-10-17

### Core Features
- **OpenRouter vision provider**: Added image analysis, description, text extraction, object detection, and multimodal prompts through OpenRouter.
- **MCP OAuth credential status**: OAuth-protected MCP servers now track login/credential health (`not_logged_in`, `ready`, `needs_relogin`) separately from reachability, surfaced via the admin API, `mcp status`/`mcp login`, and the admin panel's MCP servers page. A config change (URL, client ID, scopes, redirect port) safely invalidates the old credential instead of silently reusing it, and switching a server off OAuth (or deleting it) cleans up its stored token. Admin API responses no longer return a configured client secret in plain text. The panel can now create and edit an OAuth 2.0 server directly — scopes, client ID/secret, redirect port — alongside the existing static-header option, with a clear warning before switching a server off OAuth since that permanently deletes its stored credential.
- **Redesigned MCP admin panel**: The MCP servers list is now a sortable, paginated table matching the styling used across the admin panel (API Keys, Users), with server details shown in a panel below the list on selection instead of inline. Global MCP defaults (tool calling on/off, loop budgets, per-setting defaults) moved out of the servers table into their own "Settings" tab under the MCP section, so the servers table now lists only actual configured servers.

### Security
- **MCP OAuth hardening**: Closed several edge cases where a stale, mismatched, or previously-rejected OAuth credential could be trusted again too eagerly — including unresolved environment/secrets references, and an endpoint that accepts unauthenticated requests masking an actual credential failure.

## [2.18.4] - 2026-10-12

### Core Features
- **Table-aware document chunking**: Tables are now kept intact when chunking documents and split along row boundaries when they exceed the size limit. The new strategy is available in configuration and documented for file adapters.
- **Moderation audit records**: Content moderation blocks now appear in the admin panel's Audit Ledger and Costs views, with the provider and model attributed to the moderator that handled the request.

## [2.18.3] - 2026-10-11

### Core Features
- **Table rendering in file query results**: File queries now display extracted tables in readable Markdown format, including for encrypted files, and fall back to the indexed text when table data is incomplete.
- **Page citations for file results**: Query results now include page numbers or page ranges when the source document provides them.
- **Decision model usage in the admin panel**: Decision model calls can now be filtered and reviewed separately in the Audit Ledger and Costs views.

## [2.18.2] - 2026-10-10

### Core Features
- **Docling Table Extraction, Wired Up and Persisted (Phases 1.1–1.2 of Document Understanding Enhancements)**: `do_table_structure` was built but never passed to `DocumentConverter()`, so Docling's table structure was silently discarded and a table's cells were only ever retrievable as flattened prose. `DocumentConverter` now enables `do_table_structure`, and extracted tables (cells, row/column counts, page attribution) are persisted as their own chunks — stripped out of the flattened prose text so a table is never indexed twice — with a vector-store-safe scalar payload (`content_type`, `table_index`, row/column counts, page number/range) kept separate from a DB-only payload holding the full cell grid, each encrypted independently when encryption is enabled. Query-time table rendering (Phase 1.3) remains outstanding.

## [2.18.1] - 2026-10-06

### Security
- **A2A task ownership**: API keys can now access or cancel only tasks they created.
- **Safer API key pepper rotation**: A dry run reports affected keys, and startup warns if rotation will invalidate active keys. API key hashing and admin logging were also clarified.

### Bug Fixes
- **Audit usage labels**: Chat requests without provider-reported usage are now correctly labeled as chat instead of embedding calls.
- **Database and sync reliability**: Fixed pepper-rotation state storage for SQLite and Postgres, and prevented auth-backend sync failures from discarding already-synced rows.

## [2.18.0] - 2026-10-04

### Breaking Changes
- **Removed automatic database migrations**: ORBIT no longer upgrades an existing SQLite/Postgres database's schema or data in place on startup, including the legacy plaintext-API-key fallback and the auto-expiration assigned to old keys. New installs are unaffected; upgrading an existing database now requires recreating it rather than starting the server against it.

## [2.17.17] - 2026-10-02

### Core Features
- **Decision model adapters**: Added fast, structured decision models for tasks such as triage and routing, with a demo and message-queue support.
- **Prompt rewriting control**: Image, video, and audio generation can now bypass prompt rewriting through configuration.

### Security
- **Admin/API security improvements**: Added default rate limits for sensitive admin routes, hash-based ownership checks for uploaded files, configurable SSRF protection for saved MCP servers, and faster datastore-backed audit search.

### Bug Fixes
- **Unavailable message-queue adapters**: Requests naming an unknown or disabled adapter now fail clearly instead of falling back to the default model.
- **Service shutdown**: Image, video, and decision service caches are now closed during shutdown.

## [2.17.16] - 2026-09-27

### Security
- **API key protection**: API keys are now stored as hashes and revealed only once at creation. Existing keys migrate when next used.
- **Admin route security**: Hardened authorization, MCP connection checks, file path handling, and links in the admin preview.
- **Auth database sync**: Updated sync tools to handle hashed keys consistently across supported databases.

### Technical Improvements
- **CLI key management**: `orbit key status` and `list` show record IDs and masked keys for safer identification.

## [2.17.15] - 2026-09-26

### Security
- **Admin API-Key Privilege Escalation**: Administrative management routes now require bearer-token users with the appropriate RBAC permission; inference API keys can no longer authorize API-key, adapter, prompt, configuration, system, logs, audit, or conversation management requests. Stored API keys are masked in detail responses and can only be retrieved in plaintext once, when created.

## [2.17.14] - 2026-09-25

### Core Features
- **Cohere Parse OCR Provider**: Added native `cohere_parse` OCR through Cohere's Parse API. Configure it in `ocr.yaml`; PDFs are rasterized and processed page by page.
- **Language Detection Overhaul**: Detection now distinguishes languages that share scripts, abstains on messages without language evidence, and uses trusted conversation history for ambiguous follow-ups. Confidence is calibrated from full backend candidate distributions; prompt and retrieval language behavior now require a sufficiently confident, current-message decision. Per-backend-set calibration also covers partial deployments and timeouts. Mixed-language messages are now reported from detected spans (with offsets and secondary languages, as metadata only) instead of backend disagreement; 6 of 8 held-out mixed prompts are caught, with 2 of 158 single-language prompts falsely flagged. On the held-out benchmark, selective accuracy rose from 92.2% to 94.2% and high-confidence errors fell from 5 to 0. `fallback_language` is now `ambiguous_response_language` (the old key remains supported); see `docs/roadmap/language-detection-accuracy.md` for configuration changes and benchmark details.

### Technical Improvements
- **Language Detection Benchmark**: Added a versioned 334-prompt, 55-language benchmark with frozen tune/held-out splits, regression gates, checked-in baselines, and reproducible calibration fitting in `server/tests/language_eval/`.

## [2.17.13] - 2026-09-21

### Technical Improvements
- **Pipeline Streaming Structured-Event Contract — Scope (a) Implemented**: Implemented steps 1-5 of `docs/roadmap/complete/pipeline-streaming-structured-events.md`'s route/protocol-layer scope: characterization tests pinning down every existing stream payload shape and ordering quirk (including the cancellation-truncates-with-no-done-event behavior); a new discriminated `StreamEvent` union (`server/services/chat_handlers/streaming_events.py`) with lossless, byte-for-byte-compatible SSE round-tripping (including verbatim relay of unparseable/non-default-formatted chunks); `StreamingHandler` and `PipelineChatService` now produce structured events canonically (`process_stream_events`, `process_chat_stream_events`, `build_done_event`), with `process_stream`/`process_chat_stream` as thin SSE-formatting wrappers over them; and `openai_stream_generator` (`/v1/chat/completions`) and A2A's `tasks/sendSubscribe` now consume structured events directly, removing their per-chunk `json.loads`/`json.dumps` round trip. `/v1/chat` and `Pipeline.process_stream` are unchanged, per the scope decision — no client-visible behavior change.

## [2.17.12] - 2026-09-20

### Core Features
- **MCP OAuth 2.0 Login for Outbound Servers**: Outbound MCP servers that require browser-based OAuth (Google Drive, Cloudflare, Firecrawl, Microsoft 365, and similar) can now be configured via an `auth: {type: oauth2}` block in `config/mcp_clients.yaml`, alongside the existing static bearer-token `headers:` path. A new `./bin/orbit.sh mcp login <name>` / `mcp status` CLI pair handles the one-time browser login and reports token status; the server automatically persists and refreshes tokens afterward, with clear errors pointing back at `mcp login` when re-authentication is needed. Admin-panel support for editing `auth:` and viewing login status shipped separately — see `docs/roadmap/complete/mcp-oauth-admin-panel.md`.

### Bug Fixes
- **MCP Admin Panel: Unreliable Server URL Field**: The MCP server URL field could occasionally mangle what you typed (e.g. dropping a slash), and the "Ping" button could report stale, misleading results while a URL edit was still unsaved. The URL is now entered as a protocol picker plus a plain address field, and a new "Test connection" check must pass before an HTTP server's URL or headers can be saved.
- **MCP OAuth Login: Silent No-Op Login and Related Fixes**: `mcp login` only called the MCP handshake (`initialize`), which some OAuth-protected servers (e.g. Google Drive) answer without credentials — so the browser/token exchange never ran, yet the CLI still reported success with no token ever stored. It now drives an actual tool call to force the provider's real 401 challenge, and fails loudly if no token results. Alongside this: the CLI now loads `.env` (previously only the server process did, so a `${VAR}`-referenced `client_id`/`client_secret` silently expanded to nothing and Google rejected it as `invalid_client`); a Gemini `FunctionDeclaration` conversion error on MCP tool schemas carrying a `deprecated` JSON Schema keyword; a missing `auth` entry in the server config's known-keys list that logged a spurious "unrecognized config key" warning; a strict SDK issuer check that rejected Google's authorization-server metadata over a trailing-slash-only difference; and Ctrl-C during the browser wait hanging the CLI instead of exiting immediately.

## [2.17.11] - 2026-09-19

### Technical Improvements
- **Route Configurator Cleanup**: Consolidated lazy service dependencies, optional-router registration, API-key resolution, and session-authorization delegation; replaced the dependency closure dictionary with named configurator attributes and removed redundant route imports. Existing fallback rules, status mappings, and runtime behavior are unchanged, with expanded route regression coverage. Follow-up findings are documented in `docs/roadmap/complete/routes-configurator-cleanup.md`.
- **MCP Client Service Cleanup**: Unified connection initialization, protocol compatibility lookups, secret masking, and circuit-breaker checks. Tool discovery now uses concurrency-safe flattened caches and schema indexes, while unused curl-reproduction logging was removed. Runtime behavior remains unchanged.
- **Pipeline Streaming Structured-Event Contract**: Documented the structured-event refactor needed to remove parse-and-reserialize work from the OpenAI-compatible and A2A streaming boundaries. The scoping plan identifies the existing raw-stream API as the canonicalization point and records the contract, scope, compatibility, testing, and consumer-audit decisions required before implementation. No code change.

## [2.17.10] - 2026-09-15

### Bug Fixes
- **MCP Admin Panel: Pending Header/Env Var Changes**: Existing-server editors now detect and save uncommitted add-row values, with the same key-format validation used during server creation.

### Technical Improvements
- **MCP Instructions and Tool Annotations in Admin Panel**: Captured and exposed server instructions and tool hints from MCP discovery in the admin API and Tools section, clearly marked as unverified server-reported data. They remain diagnostic-only and are never sent to the model or used for tool decisions.
- **MCP HTTP Discovery Diagnostics**: Added DEBUG request logging with secret-masked headers and curl reproductions, plus WARNING logs containing status, reason, and bounded response bodies for failed HTTP discovery. Discovery behavior is unchanged.
- **Ruff Blind-Except Hardening — Complete**: Resolved all remaining production-code `BLE001` (blind-except) findings per `docs/roadmap/complete/ruff-blind-except-hardening.md`, finishing a plan that started at 1,517 findings. `venv/bin/ruff check server bin --select BLE001` now reports zero findings repo-wide. Catches with a known, verifiable exception surface were narrowed to specific types (JSON/dict parsing, datetime/base64 formatting, file I/O, SQL/ObjectId parsing, optional-dependency import fallbacks); the remainder carry a `# noqa: BLE001` with a one-line rationale — pluggable DB/vector-store/datasource/AI-provider client boundaries with unstable third-party exception hierarchies, FastAPI route handlers and websocket connections that must degrade gracefully instead of crashing, per-plugin/per-adapter isolation boundaries, and best-effort cleanup/cache/telemetry/audit paths. `server/tests/` is now covered by a scoped `ruff.toml` per-file ignore rather than individual annotations. No behavior change.
- **Chat History Service Cleanup and Follow-Ups**: Consolidated token estimation, retry configuration, task/error helpers, provider metadata, and database projections across MongoDB, SQLite, and PostgreSQL. Session listing and token-budget cleanup now use bounded DB-side aggregation with deterministic ordering, matching indexes, and concurrency-safe deletion; related cross-backend query bugs were fixed and covered by regression tests.

## [2.17.9] - 2026-09-13

### CLI & Tools
- **Python 3.11+ Support in Installer and Launchers**: `install/setup.sh`, `install/setup.bat`, `bin/orbit.sh`, `bin/orbit.bat`, and `bin/adapter-sdk.bat` now accept Python 3.11 as the minimum, with 3.12 still preferred wherever multiple interpreters are found. `bin/orbit.sh`'s version check replaced an unreliable `bc`-based float comparison (`3.9` sorted below `3.10`, and failed outright without `bc` installed) with a proper major/minor integer comparison, and the two Windows launcher `.bat` files gained a hard version-enforcement check they previously lacked, instead of only warning. Installation docs (`install/README.md`, `install/windows.md`) and the root `README.md` were updated to match.

### Bug Fixes
- **File Query Endpoint Rejected Valid Requests**: `create_file_router()`'s router-level auth dependency exposed an untyped `adapter_config` parameter to FastAPI's dependency resolution, which forced `POST /api/files/{file_id}/query` to wrap its JSON body as `{"query_request": ...}` instead of matching `QueryRequest` directly, so any normal flat-body client request failed with a `422`. Added a request-only wrapper (`require_authenticated_user_dependency`) for router-level use, leaving the underlying `require_authenticated_user` unchanged for its other callers.
- **Deprecated `datetime.utcnow()` in `ChunkManager`**: Replaced all four uses of the deprecated, timezone-naive `datetime.utcnow()` in `chunk_manager.py` with timezone-aware `datetime.now(UTC)`, removing the `DeprecationWarning`s raised across the chunking safeguards test suite.
- **Deprecated `datetime.utcfromtimestamp()` in Admin Logs**: Replaced the deprecated `datetime.utcfromtimestamp()` call in `routes/admin/logs.py`'s log-tail endpoint with timezone-aware `datetime.fromtimestamp(mtime, timezone.utc)`, removing the `DeprecationWarning` raised in the admin permission guard tests.
- **Deprecated `pythonjsonlogger.jsonlogger` Import**: `logging_configurator.py` imported `pythonjsonlogger.jsonlogger`, which the installed `python-json-logger` 4.2.0 has moved to `pythonjsonlogger.json` and warns on import. Updated to import `JsonFormatter` from the new module path, removing the `DeprecationWarning` raised across the test suite.

## [2.17.8] - 2026-09-08

### CLI & Tools
- **`orbit status` Redesign**: `status` now reports adapter readiness, request/error rates, latency percentiles, circuit-breaker issues, and an overall healthy/degraded/unhealthy verdict. It adds detailed and JSON output, live watch rendering, and clearly reports unavailable monitoring or admin sections.

### Bug Fixes
- **Chunking Safeguards (Phases 3–5)**: Hardened embedding fallback and recovery with model-aware budgets, structured provider-error handling, bounded retries/concurrency, deterministic idempotent ingestion, generation isolation, and safe Chroma retries. Retrieval output is now always budgeted, with truncation and partial-ingestion status disclosed.
- **Retriever and Fault-Tolerance Reliability**: Fixed truncated identifiers and related typos, including a circuit-breaker initialization failure that broke readiness and system health reporting.
- **Request Metrics Accuracy**: Admin, auth, and health routes now use full path templates and are excluded correctly from application metrics; CLI status probes no longer skew traffic statistics.
- **CLI Fixes**: Corrected one-shot CPU reporting and updated usage examples to invoke the platform-specific `bin/` wrapper.

## [2.17.7] - 2026-09-07

### Admin Panel
- **Two-Factor Authentication Management**: Added self-service TOTP enrollment, status, recovery-code display, and password-confirmed disable controls to My Account, plus per-user status and audited 2FA reset actions for administrators with `users.manage`. Dashboard sign-in now has a styled second-factor page supporting authenticator and recovery codes, remembered devices, and inline errors. The UI reflects when 2FA is globally disabled, rejects enrollment in that state, identifies existing enrollment as unenforced, and requires explicit typed confirmation before resetting an account whose role requires 2FA because the reset will prevent that user from signing in until an administrator changes the role or configuration.
- **API Key Expiration Management**: Added full Admin Panel support for API key expiration, including sortable/filterable status fields, server-default/custom/non-expiring options, and renewal controls. The UI loads all keys for accurate filtering, uses the configured warning threshold, and validates expiration dates and non-expiring justifications.
- **API Key Reactivation**: Added an Admin Panel action and API endpoint to reactivate deactivated API keys.

### Bug Fixes
- **Chunking Safeguards (Phase 2)**: Improved `ContentChunker` handling for preambles, heading-free documents, fenced code, source offsets, overlap, and embedding budgets without losing source content or duplicating chunks.
- **Firecrawl Adapter Template Path Drift**: `intent-firecrawl-webscrape` pointed `domain_config_path`/`template_library_path` at a since-moved directory, causing the domain config to silently fail to load and the adapter to crash on startup with an opaque `AttributeError: 'NoneType' object has no attribute 'domain_name'`. Fixed the paths, and `_rebuild_domain_components()` (shared by all HTTP/SQL/Elasticsearch intent retrievers) now raises a clear error naming the configured `domain_config_path` when domain config fails to load, instead of that opaque `AttributeError`. Also brought `firecrawl-webscrape.yaml`'s capabilities/config/fault_tolerance up to date with the patterns used in `customer-orders.yaml`/`mongodb-mflix.yaml` (reranker, `allowed_models`, clarification, extended fault tolerance settings).

### Technical Improvements
- **Ruff Blind-Except Hardening (in progress)**: Started resolving `BLE001` (blind-except) findings per `docs/roadmap/ruff-blind-except-hardening.md`, file-by-file rather than a repo-wide sweep. `redis_provider.py`, `chat_history_service.py`, and `auth_service.py` are done (70 of 1517 findings): a few catches were narrowed to the specific exceptions their operation can raise, the rest carry a `# noqa: BLE001` with a one-line rationale (DB/cache client boundaries, background worker loops, and best-effort cleanup paths that must not crash). No behavior change.
- **Ruff RUF010 Cleanup**: Replaced `str(e)`/`str(x)` inside f-strings with the explicit `!s` conversion flag across `server/` and `bin/`, resolving all 751 `RUF010` findings via `ruff check --fix`. Purely mechanical, no behavior change.

## [2.17.6] - 2026-09-06

### Bug Fixes
- **Chunking Safeguards (Phase 1)**: Added a shared, model-aware embedding budget for Firecrawl chunking and submission, with overlap validation, token-count estimates, and safe splitting of oversized content.
- **Chunking Safeguards (Phase 1b)**: Applied the shared budget to uploaded files, re-splitting oversized chunks and preserving sequential indexes and parent metadata. Standardized fallback token estimates and tokenizer interfaces.
- **MCP Tool Loop Budgets (#363)**: Added optional global token and time limits for MCP tool loops, configurable in `mcp_clients.yaml` and the MCP Admin Panel, with validation and support for disabling or skipping tool rounds.
- **Thread Dataset Expiration Parsing**: Fixed cached thread dataset retrieval for database-native and legacy expiration timestamp formats, with clear errors for unsupported values.

## [2.17.5] - 2026-09-05

### Security
- **Feedback Session Ownership**: API-key requests must own a feedback session before reading or writing it, preventing cross-tenant access while preserving standalone feedback when key enforcement is disabled.
- **API Key Expiration (Authentication Phase 8)**: Added finite API-key lifetimes with configurable defaults and limits, expiration enforcement, renewal and justified non-expiring exceptions, legacy-key migration, auditing, and CLI/Admin Panel visibility.
- **Two-Factor Authentication (Authentication Phase 7)**: Added opt-in TOTP enrollment, recovery codes, two-step login, remembered devices, role-based requirements, administrator resets, encrypted secrets, and clear configuration errors.
- **Admin IP Allowlisting (Authentication Phase 6)**: Added configurable IP/CIDR restrictions for admin routes, managed through the API or CLI, with loopback access and self-lockout safeguards.

### Admin Panel
- **Costs Tab Data Labels**: Added value and percentage labels to the Costs tab charts.
- **Help-Tooltip Field Pattern**: Added consistent help tooltips across Admin Panel forms, fixed related mobile and MCP layouts, and improved Costs grouping labels.

## [2.17.4] - 2026-09-04

### Security

- **Authentication Audit Coverage (Authentication Phase 4)**: Added redacted audit events for failed, locked-out, and unauthorized logins, with a fixed reason taxonomy and protection against credential or account-disclosure leaks.
- **Session Monitoring (Authentication Phase 5)**: Added session IP, user-agent, and activity tracking, plus administrator-wide session listing and revocation with audit logging.

### Technical Improvements
- **Python Typing Modernization**: Replaced deprecated typing generics and imports across the server and CLI, resolving the related Ruff findings.

## [2.17.3] - 2026-09-02

### Security
- **Login Rate Limiting**: Added cache-backed fixed-window throttling for password and SSO login surfaces with independent IP and normalized-username buckets, in-memory fallback behavior, standard rate-limit headers, and configurable lockout thresholds.
- **Login Rate-Limit Auditing**: Rate-limited authentication attempts now produce `auth.login.rate_limited` administrative audit events without recording credentials, alongside HTTP 429 responses.
- **Configurable Local Password Policy**: Added configurable password length, character-class, and common-password requirements across local account creation, password changes, resets, and default-admin provisioning. The active policy is available to authenticated clients so the Users panel can provide matching guidance before submission.
- **Durable Local Account Lockout (Authentication Phase 3)**: Added configurable automatic lockout after consecutive failed local-password logins, with durable per-user counters, automatic expiry, and a stale-failure reset window. Lockout is enforced consistently for password login and WebSocket Basic authentication, while external SSO identities remain unaffected. SQLite, PostgreSQL, and MongoDB persist failure increments and lockout decisions atomically, preventing concurrent attempts from bypassing the configured threshold.

### Bug Fixes
- **Generation Follow-up Memory**: Restored prior prompt/spec context in the packaged image, video, and document rewrite templates so refinements in fresh installs and Docker images build on the previous generation.
- **OrbitChat Skill Picker Discovery**: Restored the `/` skill menu by separating public adapter-skill discovery from the authenticated Tool Skill CRUD route, eliminating the `/admin/skills` route collision introduced in 2.17.2.
- **MCP 2 / FastMCP 4 Outbound Client Compatibility**: Updated the external MCP client for MCP 2's two-stream HTTP transport and snake_case tool/result fields, while retaining MCP 1 compatibility. Fresh installs now resolve FastMCP 4 and MCP 2 within bounded major-version ranges, preventing the HTTP tool-discovery unpacking failure seen with unbounded upgrades.

## [2.17.2] - 2026-08-29

### Core System Updates
- **MCP Tool Skills (Phase 1)**: Added file-authored `SKILL.md` procedural playbooks that bind to MCP tools and are progressively disclosed to `mcp-agent` adapters. Each turn receives a compact, capped catalog and can call an enum-scoped `orbit__load_tool_skill` loader to attach one trusted playbook to the matching tool-result message. Loading is authorized against the turn's surfaced set and idempotent, while tool output remains untrusted and provenance records playbook loads separately from MCP calls.
- **MCP Tool Skills (Phase 2)**: Added just-in-time playbook injection after a bound MCP tool's first call and extended the catalog, loader, and injection behavior to opportunistic MCP tool calling. Adapters can now restrict playbooks through `capabilities.tool_skills`; a shared per-turn budget caps trusted context while precomputing priority-based admission so a higher-priority skill can no longer be crowded out by lower-priority skills invoked first.
- **MCP Tool Skills (Phase 3)**: Added database-backed tool-skill CRUD through `/admin/skills` and the Tool Skills admin tab. Database skills override same-named file skills without modifying them, become live immediately after a mutation, and propagate across workers through the existing reload-generation mechanism. The MCP tab now shows matching playbooks for each server.
- **MCP Tool-Skill Guardrails**: Added shared limits for names, descriptions, tool-pattern lists, individual patterns, and 24 KB UTF-8 playbook bodies; capped enabled database skills at 10,000 while allowing disabled drafts and returning 409 at capacity; made over-cap reloads deterministic; and added discovery-time warnings plus regression coverage for catalog/injection overlap.
- **Tool-Skill Authoring & Editing UX**: Refined the Tool Skills form with a full-width description editor and live character count, compact version/priority metadata controls, inline enabled state, and editable skill names for correcting typos. Names, descriptions, dotted numeric versions, and priority values are validated consistently in the browser, API, database service, and file-skill loader; priorities are capped to the two-character `-1` through `99` range and explicitly explain that larger values load first.

### Documentation & Configuration
- **MCP Tool Skills Example Library**: Split the bundled example CRM playbook into four scoped tool skills (pipeline, support tickets, churn risk, sales performance) to exercise multiple simultaneous playbooks and priority ordering live, fixing an overly broad binding that had caused the model to wrongly decline valid ticket-creation requests.
- **MCP Tool Skills Phase 3 Playbook and SQL Schemas**: Documented the database CRUD, precedence, hot-reload, and admin-panel checks, and added the `tool_skills` schema to the SQLite and PostgreSQL references.
- **NIST Compliance & AI Security Guardrails**: Documented ORBIT's alignment with NIST SP 800-53 Rev. 5 controls (AC, AU, IA, SC, SI), NIST AI Risk Management Framework (AI RMF 1.0), and OWASP Top 10 for LLMs mitigations in `docs/security/nist-sp800-53-and-ai-security.md`.
- **MCP Tool Skills Operations Reference**: Expanded the MCP agent, adapter configuration, admin tour, multi-worker, roadmap, and integration documentation with authoring, disclosure limits, scoping, collision precedence, CRUD/audit behavior, and database upgrade guidance. Added an isolated database-skill verification procedure with a copy-ready telemetry playbook and an unambiguous response marker.

### Bug Fixes & Technical Improvements
- **Ollama Cloud Billing Errors**: Safely handle rejected Ollama Cloud requests, including past-due subscription responses, without exposing raw provider details or traceback chains to clients or standard server logs.
- **Tool-Skill SQL Initialization and MCP Playbook Refresh**: Create the `tool_skills` table and unique name index during SQLite/PostgreSQL initialization (including the bundled SQLite database), serialize SQL `mcp_tools` values safely, and invalidate the MCP playbook cache after Tool Skills CRUD operations.
- **Tool-Skill Audit, Diagnostics, and Playbook Matching**: Record named body-redacted audit events for tool-skill CRUD, warn after discovery/registry refresh when an adapter exceeds the catalog cap, and make the MCP Playbooks view match already-namespaced tools with backend-equivalent glob forms.
- **MCP Playbook Visibility & Discovery Reliability**: The MCP server list now returns already-cached tool schemas so associated database playbooks appear on first view without a manual ping. The panel automatically discovers uncached servers through the same per-server ping state, and tool discovery retries one transient connection or startup failure before reporting a server unavailable.
- **Tool-Skill Edit Reliability**: Fixed saved descriptions appearing empty when reopening the editor by initializing textarea values correctly; renamed database skills now update the live registry immediately and reject duplicate names cleanly.

## [2.17.1] - 2026-08-28

### Security
- **External JWT Role Capping**: Provider JWT authentication now always returns baseline `user` permissions for chat and API clients, including identities with an elevated stored role. Admin-panel opaque sessions retain their stored roles and permissions.

### Bug Fixes & Technical Improvements
- **Server Ruff Compliance**: Removed unused imports and locals, clarified the public inference-service export, and normalized minor style issues across server code and tests so `ruff check server` passes cleanly.
- **MCP Tool-Skill Loader Namespace Collision**: Prevented the synthetic `orbit__load_tool_skill` loader from shadowing a real MCP tool with the same namespaced name. Tool skills are suppressed for colliding turns and dispatch falls through to the real MCP server when no surfaced skills are available.
- **MCP Reload Crash on Empty `servers:` List**: Fixed `MCPClientManager` construction raising `'NoneType' object is not iterable` when `mcp_clients.yaml` has a `servers:` key with every entry commented out (YAML parses that as `null`, not `[]`) — a shape that ships in the default install config. Applied the same `or []`/`or {}` guard to per-server `env`, `args`, and `headers` reads for the same class of issue.

## [2.17.0] - 2026-08-27

### Breaking Changes
- **External Identity Allowlist**: External Entra ID and Auth0 identities are now deny-by-default when `auth.providers.enabled` is on: `auth.providers.access_control` defaults to `allowlist`. Pre-clear each identity or pattern with an allowlist rule (or `admin_users`), grandfather reviewed existing identities with `orbit user allowlist seed-from-existing`, or explicitly set `access_control: open` to retain the prior IdP-only admission model.

### Core System Updates
- **Azure Image Generation**: Added Azure OpenAI image-generation support for GPT-Image and DALL-E deployments, with explicit model-family/version configuration, image-safe initialization, runtime options, retries, and usage reporting.
- **Azure Embeddings**: Added Azure OpenAI embedding support with embedding-safe initialization and explicit model-family configuration so custom deployment names correctly honor supported dimensions.
- **Azure Vision and OCR**: Added Azure OpenAI vision and OCR support for native and Foundry Catalog deployments, including model/deployment overrides and compatibility handling for legacy and modern token parameters.

### Security
- **External Identity Pre-Clearing**: Added pattern-based identity allowlisting for external logins, managed through the Admin Panel, `orbit user allowlist`, and `/auth/allowlist`. Rules support email, user-ID, and provider-subject matching; blacklist rules continue to take precedence. Uncleared identities are refused before JIT provisioning, and removing or narrowing a rule revokes affected sessions.
- **SSO Session Withdrawal Enforcement**: Allowlist clearance is rechecked for both provider JWTs and database-backed opaque dashboard sessions, so a session created by an in-flight SSO callback after a rule is removed cannot remain usable after the worker's rule-cache TTL.
- **Admin SSO Identity Hardening**: `admin_users` email entries now require a provider-verified email when configured (default on for Auth0); provider-subject entries retain exact, case-sensitive OIDC subject matching while normalizing only the provider prefix.
- **Configured MongoDB Revocation Collections**: Blacklist and allowlist revocation scans and session deletion now honor configured MongoDB `users_collection` and `sessions_collection` names. Previously, custom collection deployments could silently report successful revocation without finding users or deleting sessions.

### Documentation & Configuration
- **Allowlist Migration and Verification Guidance**: Documented allowlist modes, migration/seed workflow, rule semantics, opaque-session withdrawal behavior, admin SSO email verification, and a manual integration playbook covering provider round-trips, multi-worker cache propagation, and custom MongoDB collection revocation.

### Bug Fixes & Technical Improvements
- **Azure Mistral OCR Endpoint Handling**: Fixed Azure Mistral OCR requests for full Target URIs by removing the SDK-appended route suffix, and resolved the documented `AZURE_OCR_API_KEY` environment variable with backward-compatible fallback support.

## [2.16.0] - 2026-08-25

### Breaking Changes
- **Audit Chat Call Type**: Renamed text-generation audit values from `inference` to `chat`, including `source=chat`, audit fields, and the usage API filter. Clients using the old values must update.

### Core System Updates
- **Intent Template Retrieval**: Completed production metrics and an Admin Panel Misses view with candidate scores and diagnostic re-tests. Added opt-in confidence-based disambiguation and slot-fill clarification with bounded session state, streaming support, and dedicated telemetry.
- **Audit and Retention Updates**: Updated Audit and Costs terminology to classify text generation as Chat, enabled configurable audit-store clearing on startup, and added independent admin-event retention controls (disabled by default).

### Security
- **Presidio PII Moderation**: Added opt-in Presidio REST-based PII detection with bounded, safe batch processing.
- **Admin Security Hardening**: API-key renames now use validated JSON bodies instead of URL parameters, and login/SSO redirects reject external or protocol-relative destinations.

### Documentation & Configuration
- **ORBIT Capability Matrix**: Added a sourced Markdown and PDF comparison of ORBIT with LiteLLM, Open WebUI, and commercial AI gateways, linked from the README.

### Tools & Utility Scripts
- **Markdown-to-PDF Script**: Added a reusable pandoc and headless Chrome utility for converting Markdown documents to landscape PDFs.

### Bug Fixes & Technical Improvements
- **Skill Routing and Retrieval**: Fixed no-match handling, uploaded-file retrieval, autocomplete scoping, and automatic document-skill routing. Document-generation skills now refuse clearly when requested source material is unavailable instead of inventing filler content.
- **Azure AI Foundry Provider Migration**: Migrated Azure inference to the unified `/openai/v1` endpoint and current token parameter, added named deployment presets, and removed the retired client dependency.

## [2.15.9] - 2026-08-22

### Core System Updates
- **API-Key Cost Aggregation**: The Costs tab and `GET /admin/observability/usage` now support grouping usage and estimated cost by API key across SQLite, PostgreSQL, MongoDB, and Elasticsearch. Groups use the already stored masked key value; SQL audit tables now index that field for efficient aggregation.
- **API-Key Cost Labels**: API-key cost groups now display the matching active key's client name in the Costs charts without exposing the key. Unmatched keys retain their masked value, while duplicate masked suffixes are explicitly marked ambiguous.
- **API-Key Cost Drill-Down**: API-key groups in the Costs charts can now be selected to filter totals, trends, and groups to that masked key; the filter composes with the existing provider, adapter, and call-type filters and can be cleared from the panel.
- **Stable API-Key Cost History**: Legacy audit records now merge with newer stable API-key identities, preserving complete historical cost totals and drill-down results after upgrades. Elasticsearch also safely falls back on older indexes when the API-key ID mapping is unavailable.

## [2.15.8] - 2026-08-21

### Core System Updates
- **OpenRouter Image Generation**: Added native OpenRouter image-generation support with configurable models, size, aspect ratio, quality, request timeouts, retries, connection verification, usage reporting, and runtime provider/model overrides. OpenRouter is included in both standard and installer configuration, remains disabled by default for fresh installations, and generates one image per request to match Orbit's image-service contract.
- **OpenRouter Video Generation**: Added native OpenRouter video-generation support with configurable models, aspect ratios, resolutions, durations, connection verification, runtime overrides, and media-usage reporting. The service submits asynchronous jobs, polls them to completion, downloads streamed MP4 output, enforces one wall-clock deadline across the operation, and retries polling or downloads without resubmitting chargeable jobs; installer defaults include the provider disabled by default.
- **OpenRouter Speech-to-Text**: Added native OpenRouter audio transcription with configurable models, language, response format, timeouts, retries, provider routing, temperature, timestamp granularity, and runtime overrides. The service accepts common audio containers through filenames, MIME types, or signature detection, reports authoritative audio-duration usage, and releases SDK HTTP resources on shutdown; installer defaults include the provider disabled by default.
- **OpenRouter Text-to-Speech**: Added native OpenRouter speech synthesis with configurable models, voices, speed, provider routing, runtime overrides, and MP3 or PCM output. The service safely reads streamed audio responses, uses Orbit-managed timeout and retry handling, and shares the existing OpenRouter audio provider registration; installer defaults include TTS support disabled by default.
- **OpenRouter Reranking**: Added OpenRouter as a reranking provider with configurable models, API endpoints, batching, and result limits. The service maps OpenRouter relevance results into Orbit's standard reranker format, reports billed search-unit usage, closes its HTTP session cleanly, and ships disabled by default in installer configuration.

### Tools & Utility Scripts
- **OpenRouter Free Models Filter**: Added `--free-only` (and `--only-free` alias) flag to `utils/scripts/generate_openrouter_models.py` to filter model catalogs specifically for free models (models with `:free` ID suffix or `$0` prompt and completion pricing).

### Bug Fixes & Technical Improvements
- **OpenRouter Streaming Errors & Usage**: OpenRouter inference streams now detect SDK-modeled error chunks delivered after the HTTP stream has started and surface them through the existing provider error path. Terminal stream usage is also reported to the request usage sink, restoring token accounting for streamed responses without changing the streaming output contract.
- **OpenRouter Service Pipeline Parameter Leakage**: Fixed pipeline internal parameters (`web_search`, `cache_prefix_len`) leaking into OpenRouter SDK requests as raw body properties, which caused upstream model providers (such as Google AI Studio) to reject requests with `400 INVALID_ARGUMENT`. Enabled web search requests are now mapped to OpenRouter's native `plugins: [{"id": "web"}]` parameter.
- **OpenRouter Exception Diagnostics & Error Sanitization**: Enhanced `OpenRouterInferenceService` and `errors.py` error handling to safely extract and log raw HTTP response bodies from OpenRouter SDK exceptions (`raw_response.text`) and mapped OpenRouter SDK exception classes to user-facing error messages.
- **Multimodal Message Content Preservation**: Ensured structured message content blocks (`list` / `dict` structures for multimodal text and image components) are preserved in `OpenRouterInferenceService` parameter preparation rather than being coerced into flat strings.

## [2.15.7] - 2026-08-19

### Core System Updates
- **Scoped MCP Server Discovery**: The MCP tools endpoint now accepts an optional server name, allowing administrators to re-dial and inspect one live MCP server without refreshing the tool cache or reachability status of every configured server. MCP clients are also warmed up asynchronously at startup so the panel can show initial server status without delaying service availability.
- **Adapter Form Config Suggestions**: Adapter creation now suggests enabled inference providers, vector stores, and datasources from the running configuration. Provider fields permit only active configured providers, preserve a clearable global-default override where supported, and retain an unavailable provider only while editing an adapter already set to it. Vector-store suggestions omit entries without an explicit enabled flag; vector stores and datasources remain free-text compatible.
- **Adapter Form Options Layout**: Boolean adapter settings now appear together in a labeled, responsive options group instead of leaving sparse cells in the form's two-column field grid.

### Bug Fixes & Technical Improvements
- **Video Generation Provider Updates**: Gemini Veo now forwards configured clip durations and defaults to Veo 3.1 with native audio. xAI video generation now defaults to Grok Imagine Video 1.5, with current resolution guidance, audio behavior, and SDK-aligned polling timeouts; installer defaults and selectable video models are synchronized.
- **API Key Adapter Validation After Hot Reload**: Creating an API key now validates its adapter against the live adapter manager, so adapters created or reloaded after startup are accepted instead of being incorrectly reported as missing from the service's startup configuration snapshot.
- **MCP Admin Diagnostics**: The MCP panel now provides per-server ping controls, live reachability and tool counts, and continuously updated “last checked” timestamps. Ping controls are unavailable until a server is saved and live, preventing requests for disabled or unsaved servers.
- **MCP Panel Interaction Responsiveness**: Selecting a server or pinging it now updates only the affected row and tools area, preserving the rest of the form and eliminating master-detail panel flicker.
- **MCP Client Shutdown Cleanup**: Graceful shutdown now drains active MCP connection pools after startup warm-up has stopped, closing idle stdio subprocesses and HTTP sessions instead of leaving them for the operating system to reclaim.
- **Admin Panel Select Cleanup**: Custom select controls now release their document click handlers when forms or views are discarded. Teardown runs immediately through shared DOM clearing and also covers direct DOM removals, preventing stale controls from accumulating during repeated rerenders.

## [2.15.6] - 2026-08-16

### Core System Updates
- **Runtime Image Model Selection**: Image-generation adapters can now expose an `allowed_image_models` allowlist, enabling clients to select supported provider/model combinations and provider-specific generation settings (for example size, quality, or aspect ratio) per request. The model-discovery API and chat model picker now expose these image choices.
- **Runtime Video Model Selection**: Video-generation adapters can now expose an `allowed_video_models` allowlist, letting clients select supported provider/model combinations and provider-specific settings (such as aspect ratio, resolution, or duration) per request. The model-discovery API and chat model picker now expose these video choices.
- **Runtime Audio Model Selection**: Audio-generation adapters can now expose an `allowed_audio_models` allowlist, enabling clients to select supported provider/model combinations and provider-specific synthesis settings, including voice and output format, per request.
- **Runtime Web Search Provider Selection**: Web-search adapters can now expose an `allowed_search_providers` allowlist, allowing clients to select supported search backends and their provider-specific settings per request.

### Bug Fixes & Technical Improvements
- **Image Skill Model Routing**: Fixed Image skill requests validating a selected image model against the calling chat adapter before the skill adapter was resolved. Explicit Image requests now validate against the image adapter's allowlist, while auto-routed Image requests safely ignore a stale caller LLM model selection.
- **Audio Format Metadata**: Fixed runtime audio-format overrides being returned and persisted with the provider default's extension and MIME type instead of the format of the generated bytes.
- **Web Search Skill Routing**: Fixed skill-routed web-search requests using the calling adapter's synthesis provider, and preserved compatibility with clients that echo the web-search adapter name in the `model` field.
- **Skill-Scoped Model Discovery**: The model-discovery API now accepts an optional `skill` parameter, resolving the model list for the skill's backing adapter (e.g. Image, Video, Audio, or an LLM-based skill like web-search) instead of the calling adapter. This lets a skill-only adapter (reachable solely via a caller's `available_skills`, with no separate client-facing entry of its own) still populate a contextual model picker.
- **Model Override Validated Against the Wrong Adapter for Skills With Their Own LLM**: Fixed runtime model-override validation for a skill with its own fixed LLM (such as the native web-search skill) checking the calling adapter's `allowed_models` instead of the skill adapter's own list, causing valid skill-specific model selections to be rejected.
- **Skill-Scoped Discovery Fallback for LLM-less Skills**: Fixed the `skill`-scoped model-discovery endpoint reporting a sanitized, non-matching model name for a skill with no LLM/media-provider of its own (such as URL fetching), instead of falling back to the calling adapter's own model list as the runtime request path already does.
- **Fetch Skill Returned No Response**: Fixed the URL-fetch skill leaving the response empty on success, since its adapter type bypasses the main LLM step and is responsible for setting the reply itself.

## [2.15.5] - 2026-08-13

### Core System Updates
- **Per-Turn Prompt Token Reduction**: Gated chart-formatting instructions behind a new `supports_charts` adapter capability and restructured system messages into stable prefixes to maximize prompt-cache hits across providers.
- **Cache-Token-Aware Cost Reporting**: Added prompt-cache hit tracking and discounted pricing tiers for DeepSeek, xAI, and Anthropic, persisting cached token metrics across audit ledgers and the admin panel.
- **Per-Turn MCP Tool Relevance Filtering**: Introduced `MCPToolSelector` to dynamically filter relevant MCP tools per turn based on context and history, significantly reducing token overhead for large tool catalogs.

### Bug Fixes & Technical Improvements
- **Anthropic Prompt Caching on Tool-Calling Turns**: Fixed an issue where `generate_with_tools()` dropped caching breakpoints on MCP tool-calling turns.
- **Conversation History Token Budget**: Replaced the hardcoded system prompt token reservation in `ChatHistoryService` with a configurable `history.system_overhead_tokens` setting.
- **Anthropic API Base Pathing**: Fixed doubled `/v1/v1` path routing for Anthropic endpoints by removing the trailing `/v1` from `api_base`.

## [2.15.4] - 2026-08-12

### Core System Updates
- **Intent Template Schema Validation**: Intent template libraries are now validated against a formal schema at load time, catching malformed or drifted templates (typos, unsupported fields, missing metadata) before they can cause silent matching failures. Validation defaults to warn-and-continue, with an opt-in strict mode for CI/CD gating. Templates can also be marked as requiring explicit approval before they're served.

### Bug Fixes & Technical Improvements
- **Template Approval Enforcement Gap**: Closed a path where an unapproved template could still be looked up and executed via direct ID lookup, bypassing the new approval check.
- **Template Metadata Normalization**: Fixed a case where template metadata normalized during validation wasn't actually applied to the template used at runtime, which could cause matching/reranking errors despite validation reporting success.

## [2.15.3] - 2026-08-09

### Core System Updates
- **Intent Template Matching Eval Harness**: Added an offline, in-process regression evaluation harness (`server/tests/intent_eval/`) for intent retrievers to measure match rates and recall against query corpora.
- **Adapter Test Query Panel**: Added an inline "Test Query" panel in the Adapters admin interface to inspect template candidates, retrieval scores, parameter extraction, and execution results without invoking the full LLM pipeline.
- **Per-Example Template Indexing for the HTTP Adapter Family**: Updated HTTP-family intent retrievers to index individual natural language examples per vector for improved matching precision, matching SQL retriever behavior, and unified confidence threshold resolution.
- **SQL Query Safety Guard**: Introduced a SQL query guard using `sqlglot` to validate rendered SQL queries before execution, ensuring statements are single, read-only, and row-capped.

### Bug Fixes & Technical Improvements
- **Template Reranker Vocabulary Mutation**: Fixed in-place list mutation in `TemplateReranker` that caused action-verb boost scores to inflate across repeated queries.
- **Stale Validation-Tooling Docs**: Updated documentation to remove references to deprecated validation scripts and point to the new intent evaluation harness.
- **Template Search Limit Starvation**: Fixed vector search candidate limit starvation by dynamically widening the candidate pool during template deduplication.
- **HTTP-Family Templates Executed With Missing Required Parameters**: Fixed HTTP-family intent retrievers to skip candidate templates missing required parameters, preventing failed remote API calls.
- **Query Guard Dialect Resolved From the Wrong Config Field**: Fixed SQL dialect resolution in the query guard to read from the SQL datasource rather than the vector store configuration.
- **Query Guard Let TRUNCATE Through**: Enforced strict top-level read-only query statement checks in the SQL query guard to reject non-query commands such as `TRUNCATE`.
- **Admin Panel Form UX Pass**: Improved Admin Panel UX with layout fixes for checkbox alignment, field input guardrails, empty-state indicators, and paginated ledger navigation.

## [2.15.2] - 2026-08-09

### Bug Fixes & Technical Improvements
- **Adapter Export & Import**: Adapters can now move between environments without hand-copying YAML. The Adapters admin panel gained an "Export" action and an "Import Adapter" panel with a "Format" button to normalize and validate pasted or uploaded YAML before committing.
- **Adapter SDK: Multimodal File-Retrieval Family**: The adapter creation form now supports the `simple-chat-with-files`-style multimodal family, covering vision/STT/TTS providers, storage/chunking/vector-store config, and an optional audio-transcription toggle.
- **Adapter Round-Trip Editing**: An "Edit in Form" action on existing adapters detects which spec family generated them and reopens the create form pre-filled, refusing (with a reason) when an adapter was hand-edited or wasn't spec-generated so no changes are silently dropped. Saves patch the adapter's existing YAML block in place, so adapters stored in shared, multi-adapter files (e.g. `web-search-providers.yaml`) save correctly instead of hitting a false conflict.
- **Adapter Creation Hardening**: Creating or importing an adapter now rejects a disabled `inference_provider` and a `skill_name` already used by another adapter, both with a clear error instead of failing at first use. Adapter changes also propagate to sibling workers under `performance.workers > 1`, matching the existing MCP hot-reload behavior. Fixed a crash where a malformed, non-mapping YAML file anywhere in `config/adapters/` could 500 an unrelated create, import, or delete.

## [2.15.1] - 2026-08-07

### Core System Updates
- **User Blacklisting**: Added pattern-based identity blacklisting to deny authentication and immediately revoke live sessions across all surfaces by email, user ID, or username wildcards.

### Security
- **Require Authenticated User on Inference (`auth.require_authenticated_user`)**: Added an opt-in configuration to enforce valid user token authentication on all inference surfaces alongside API key verification.

### Bug Fixes & Technical Improvements
- **Adapter Deletion**: Added adapter deletion capabilities in the admin panel with dependency checks, hot-reloading, and audit logging.
- **Settings Tab Search & Collapsible Tree**: Added search-as-you-jump and section filtering to the Settings tab sidebar.
- **API Key Panel Usability**: Streamlined API Key panel usability with inline key and quota editing, improved allowlist controls, and UI fixes.
- **Admin Panel Modularization Complete**: Completed admin panel modularization by extracting all remaining tabs into individual ES modules under `server/admin/admin_panel/tabs/`.

## [2.15.0] - 2026-08-05

### Core System Updates
- **Email-Preauthorized API Keys**: API keys can now restrict access to authenticated email addresses through `allowed_emails`, so administrators can safely provision access before an external user first logs in. Email and existing user-ID allowlists are combined with OR semantics, normalized case-insensitively, enforced across API-key entry points, and editable in the admin panel.
- **Shieldstral Moderation**: Added a policy-adaptive Shieldstral 1.0 3B moderator for `safety.moderator: "shieldstral"`, served through OpenAI-compatible vLLM or llama.cpp endpoints. The bundled policy matches the existing Llama Guard coverage and can be replaced inline or from a policy file; input and non-streaming response validation retain their existing behavior.
- **Per-User API Key Restriction**: API keys can now be scoped to specific ORBIT users via a new `allowed_user_ids` list, enforced against the caller's identity as verified from the `Authorization` bearer token (session or external Entra/Auth0 JWT) — never the client-supplied `X-User-ID` header, which stays display-only. Unset/empty preserves today's unrestricted behavior. The admin panel's API Keys tab gained a "Restrict to users" picker sourced from `GET /auth/users`. Entra's OIDC validation now also accepts legacy v1.0-format access tokens (`sts.windows.net` issuer) alongside v2.0, and falls back to `upn`/`unique_name` when `email`/`preferred_username` is absent; Auth0's email claim is now configurable per tenant (`auth.providers.{entra,auth0}.email_claim`) for custom-claim setups. See `docs/orbitchat-external-auth-setup.md` for the Auth0/Entra dashboard configuration this requires.

### Bug Fixes & Technical Improvements
- **Admin Panel Module Foundation**: Converted the admin panel to native ES modules and extracted shared API, DOM, chart, and metric-card helpers plus the Feedback tab, preserving the existing static entry asset and invalidating it when any module changes. Restored the shared metric-card renderer used by Costs so its usage summary remains visible after the extraction; added module import and syntax smoke coverage.
- **Cross-Backend Duplicate-Key Handling**: Fixed SQLite, PostgreSQL, and MongoDB all failing to raise the shared `DatabaseDuplicateKeyError` on a duplicate-key insert — each re-raised or swallowed its own driver-specific exception instead — so `auth_service.py`'s intended graceful handling of concurrent first-time logins never actually engaged on any backend. Two near-simultaneous requests provisioning the same brand-new external (Entra/Auth0) user could surface a raw driver error on one of them instead of silently reusing the row the other created.

## [2.14.2] - 2026-08-04

### Bug Fixes & Technical Improvements
- **Admin Routes Modularization**: Split the 3,513-line `server/routes/admin_routes.py` into a `server/routes/admin/` package with one module per concern — API keys, adapters, prompts, chat history, jobs, config, lifecycle, logs, audit, observability, and MCP — composed into the same `admin_router` by the package `__init__`. Callers now import from `routes.admin`; `routes.admin_routes` is gone rather than aliased, so tests patching module attributes fail loudly instead of silently no-opping.
- **MCP Agent Conversation History**: Fixed `mcp_agent`-type adapters (e.g. `mcp-agent-chat`) never receiving conversation history, even though `MCPAgentStep` already had code to consume it. Every turn ran with only the current message and no memory of prior tool calls or their results, so a multi-turn tool workflow (e.g. act on something created in an earlier turn) could silently reset instead of continuing. `mcp_agent` is now included in `ConversationHistoryHandler`'s allowlist alongside `passthrough` and `retriever`.

## [2.14.1] - 2026-08-03

### Core System Updates
- **Reranking Cost Tracking**: Reranking now emits its own `call_type: reranking` audit events instead of inflating parent inference/document costs. OpenAI, Anthropic, and Ollama rerankers report priced token usage; Cohere reports its native `search_units` billing unit (unpriced pending a published rate); Voyage and Jina report tokens (also unpriced pending published rates). The Audit and Costs panels gained a Reranking filter, and Costs can group by it.
- **Adapter Reranker Model Override**: Adapters can now set `reranker_model` alongside `reranker_provider` to use a different model than the provider's `config/rerankers.yaml` default, matching the existing `model`/`embedding_model` override pattern.
- **MCP Server Management**: The MCP admin panel can now add enabled HTTP and stdio servers, then immediately reload and discover their tools. Creation collects the full transport configuration (HTTP URL/headers or stdio command/args/env); use an `Authorization: Bearer ${MCP_TOKEN}` header for HTTP authentication. Existing servers remain editable with the same scoped reload. Connection fields are transport-specific: HTTP headers are not exposed or accepted for stdio servers because that transport cannot consume them.
- **MCP Server Removal**: The MCP admin panel can now permanently remove configured HTTP or stdio servers with confirmation, immediately clearing their live tool cache while preserving other server entries and commented configuration examples.
- **MCP Token Shorthand Removed**: The `token` shorthand for MCP HTTP servers has been removed. Authenticate with an explicit `headers.Authorization: "Bearer ${VAR}"` entry instead — the runtime no longer reads `token`, the admin API rejects it, and the panel's HTTP connection fields are headers-only.
- **MCP SSE Transport Removed**: The legacy HTTP+SSE (`sse`) transport is no longer supported for MCP servers — only `stdio` and `http` (Streamable HTTP) remain. The client runtime, admin API validation, and admin panel labels/help text now reject or omit `sse`; existing `sse` server entries must be migrated to `http`.
- **Persistent MCP Connection Pooling**: Each MCP server now keeps a small pool of warm connections (subprocess+session for stdio, HTTP session for http) reused across tool calls instead of reconnecting on every call, eliminating per-call subprocess startup overhead. A broken connection is discarded and transparently rebuilt with one retry, and a per-server circuit breaker fails fast against an unreachable server instead of retrying every call. New per-server settings `pool_size` (default `2`) and `pool_idle_timeout` (default `300`s) control pool depth and idle eviction; set `pool_size: 0` to opt a server out and fall back to the previous one-shot-connection-per-call behavior.
- **Multi-Worker MCP Hot Reload**: MCP admin saves now propagate to every worker under `performance.workers > 1`. The worker serving the request keeps its scoped single-server update, while sibling workers reload the complete MCP configuration and refresh their tool caches within the five-second cross-worker poll interval, ensuring removed or changed tools cannot remain stale.

### Bug Fixes & Technical Improvements
- **Reranker Config Never Applied**: Fixed a base-class config lookup bug (`ServiceType.RERANKING.value + 's'` computed `"rerankings"` instead of the real `"rerankers"` config section) that silently ignored every setting in `config/rerankers.yaml` — model, `api_base`, batch size, `top_n`, temperature — for all reranking providers, which always ran on hardcoded defaults instead.
- **Reranker `api_base` Ignored for OpenAI/Anthropic**: Fixed OpenAI and Anthropic reranking services sending calls to the provider default endpoint even when `api_base` was configured, since their shared client base classes only read `base_url`. The base URL resolver now accepts either key.
- **Reranking Audit Accuracy**: Fixed reranking audit events being logged for calls that never executed (a usage sink populated before an exception, now gated on `attempted`), and fixed a mixed reported/unreported batch forcing `pricing_source: mixed` instead of pricing only the reported line items.
- **Unreachable Legacy Reranker Fallback**: Removed dead "legacy/custom reranker" fallback branches in composite-intent and document reranking that could never execute against any real reranker implementation.
- **Costs Chart Tooltip Values**: Fixed the horizontal “Top model by cost” tooltip reading its Y-axis category index as currency (for example, displaying the fourth row as `$3.00`) instead of the model’s actual X-axis cost.
- **MCP Header YAML Corruption**: Fixed unsafe custom-header names being written unquoted into `mcp_clients.yaml`, where YAML syntax such as `X #comment` could silently drop or corrupt the headers map. Header keys now allow only standard alphanumeric/hyphen names and are length-bounded; all newly editable MCP connection fields are server-side validated for shape, size, count, and safe character sets.

## [2.14.0] - 2026-08-02

### Breaking Changes
- **MCP client config renamed to `mcp_clients`**: the top-level `mcp_client:` key is now `mcp_clients:`, and `config/mcp_client.yaml` is now `config/mcp_clients.yaml` (update the import in `config.yaml`). The old key is not read — MCP tool calling stays off until the config is renamed.

### Core System Updates
- **Per-client MCP settings**: `tool_timeout`, `discovery_timeout`, `discovery_retry_interval`, `max_tool_iterations`, `tool_result_max_chars`, and `allow_opportunistic` are now defaults under `mcp_clients:` that any individual server entry can override, so a slow remote server can get a longer timeout without loosening the budget for the rest. Opportunistic mode is now per server: only tools from servers with `allow_opportunistic: true` are exposed on ordinary conversational turns, and a request's iteration budget resolves to the most permissive participating server. Failed tool discovery is also retried on a per-server schedule.
- **MCP Admin API**: Added server, tool-discovery, and settings endpoints under `/admin/mcp`, gated on `config.manage`. Edits patch `mcp_clients.yaml` in place so comments survive, and numeric settings are range-checked server-side.
- **MCP hot reload**: Saving a server or defaults edit in the MCP panel now rebuilds the MCP client and re-dials its servers immediately — no server restart required. A `POST /admin/mcp/reload` endpoint applies out-of-band file edits the same way. Editing a single server is scoped to that server alone — other configured servers keep their live tool cache and are not re-dialed.
- **MCP connection editing**: The URL and token for `http`/`sse` MCP servers can now be edited directly in the panel — useful for pointing a server at dev/QA/local without touching YAML — and saving applies immediately via the same scoped reload. Servers authenticating through a custom `headers` entry reject a token edit with an explanatory error instead of silently no-opping. stdio servers (`command`/`args`/`env`) remain read-only for now.
- **Adapter Creation**: Adapters can now be created from the admin panel instead of hand-writing a YAML file and its import line. The Adapters tab renders a form from the adapter SDK's spec registry (document/media generators, passthrough, fetch, mcp-agent, and both web-search families), previews the generated YAML, then writes `config/adapters/<name>.yaml`, registers it in `config/adapters.yaml`, and hot-reloads it — no restart. Creation is fully deterministic — no LLM calls are involved. New endpoints under `/admin/adapters` (`specs`, `preview`, create) gated on `adapters.manage`, with name collisions rejected across all adapter files, not just the target filename. The `bin/adapter-sdk.sh` CLI gains `--config` so it writes to the same config directory the server runs with, and `--list --json` for the machine-readable spec registry.
- **MCP Panel**: Added an MCP tab under System for managing external MCP servers — live status, discovered tools and their schemas, and per-server settings as form controls, with each value marked inherited or overridden.
- **Admin Panel**: Reworked Settings into a tree-style YAML section navigator and made the Audit details pane open only for a selected ledger row, leaving the table full width by default.

### Bug Fixes & Technical Improvements
- **Operator Log Access**: The `operator` role now includes `logs.read`, so it can view server logs (`GET /admin/logs/tail`, the Ops tab's log viewer) alongside the config/adapters/system control it already ran day-to-day. `audit.read` stays scoped to `auditor` alone — the audit trail (a record of admin actions) is a distinct, more sensitive concern from raw server log output.

### Documentation & Configuration
- **Schema Docs & Default Database**: Synced `docs/postgres-schema.md` with the actual Postgres code schema (missing `chat_history.api_key_hash` column/index, `conversation_threads` owner index, and `audit_logs` token/cost/usage columns) and removed leftover legacy duplicate indexes from `install/orbit.db.default`.

## [2.13.0] - 2026-07-31

### Core System Updates
- **Embedding Cost Tracking**: Completed embedding usage and cost tracking across generation workflows, Firecrawl, multimodal, realtime voice, file retrieval, and background indexing.
- **Audit Call Types**: Added call-type classification to the audit ledger so inference, embedding, image, video, audio, and document calls can be reported, filtered, and displayed separately.
- **Tenant Isolation**: Enforced API-key tenant ownership for chat history, thread access, reads, writes, and deletes across REST, OpenAI, A2A, and thread endpoints.

### Chat-app & UI Improvements
- **Admin Panel**: Polished admin-panel controls, responsive layouts, accessibility states, design-token coverage, and table behavior.
- **Costs Panel**: Extended cost reporting with call-type filtering and grouping so embedding spend can be reviewed separately from parent generation calls.

### Bug Fixes & Technical Improvements
- **Embedding Audit Events**: Split embedding usage into separate audit events instead of folding embedding cost into the parent request, avoiding double-counting while improving visibility.
- **Embedding Pricing Resilience**: Preserved embedding cost records across failures and cancellations, avoided duplicate pricing calls, and added regression coverage for unpriced embeddings and pricing failures.
- **Ollama Embeddings**: Fixed Ollama embedding warnings.
- **Test Coverage**: Synced unit tests with the recent usage, audit, and security changes.

### Documentation & Configuration
- **Default Database**: Refreshed the default database to the latest schema.
- **Docker Deployment**: Updated Docker deployment scripts for the latest ORBIT version and recent usage-cost features.
- **Demos & Docs**: Updated the admin video demo and adjusted usage-cost documentation and feature links.

## [2.12.1] - 2026-07-30

### Core System Updates
- **Media & Document Cost Tracking**: Extended token usage and cost tracking to image, video, audio, vision, and OCR generation services, plus file-upload STT/vision/OCR and realtime voice sessions (OpenAI Realtime, Gemini Live) — previously untracked billing surfaces. Added discrete-unit pricing (`pricing.media`) for per-image/second/character/page billing alongside the existing per-token model, and an optional audio-token pricing tier for realtime voice.
- **MCP Tool-Calling Usage**: Token usage is now summed across every provider call the inline MCP tool-calling loop makes, including cancelled and tool-call-only turns, replacing the previous blanket `partial` placeholder with an accurate signal.
- **Document Generation Usage**: Wired PDF/Word/document-generation adapters into usage tracking, including per-attempt pricing when a spec-generation fallback chain spans multiple providers/models, so cost is never misstated by pricing a cross-provider token sum against a single rate.

### Bug Fixes & Technical Improvements
- **Skill-Swap Audit Attribution**: Fixed audit records for auto-routed skills (e.g. a PDF generated mid-conversation) being logged under the *calling* adapter/provider instead of the adapter that actually ran, which hid real spend from the Costs tab. Conversation history storage remains keyed to the calling adapter for continuity; only audit attribution now reflects the adapter/skill that produced the response. Consistent across SQLite, Postgres, and MongoDB audit backends.
- **Postgres Usage Aggregation Crash**: Fixed `not enough values to unpack` errors in Postgres usage aggregation caused by unaliased duplicate `SUM(...)` columns colliding under the shared connection's dict-row factory.
- **OCR Pricing Model Mismatch**: Fixed AI-document-processor pricing using the (usually unset) configured model override instead of the OCR service's actually-resolved model, which left Gemini and Mistral OCR usage permanently unpriced.
- **STT Duration Reporting**: File-upload speech-to-text now requests `verbose_json` from OpenAI so its response carries a duration, fixing a gap where STT audit rows were always skipped as unreported.
- **Malformed-Response Usage Loss**: Fixed billed LLM responses that returned malformed/incomplete JSON going unreported when a fallback chain moved to the next provider or the local fallback spec.
- **Gemini Pricing Drift**: Corrected stale Gemini pricing entries and added a `gpt-realtime*` audio-tiered rate and a live/realtime Gemini variant entry that previously fell through to the wrong text-pricing glob.

### Documentation & Configuration
- **Pricing Config**: Added `pricing.media` entries for image/video/audio/OCR providers and updated pricing.yaml documentation to cover the three billing shapes (token, tiered-token, discrete-unit).
- **Schema Docs**: Documented the new `usage_unit`/`usage_quantity` audit columns and updated the token usage and cost tracking guide with the media-tracking architecture and known follow-up gaps.

## [2.12.0] - 2026-07-29

### Core System Updates
- **Token Usage & Cost Tracking**: Added per-request token usage and estimated cost tracking across paid inference providers, with prompt/completion/total/reasoning token fields, pricing metadata, and automatic audit-schema migrations.
- **Pricing Service**: Added `config/pricing.yaml` and local pricing resolution with exact, glob, and provider-default matching while distinguishing unpriced models from explicit free local-model rates.
- **Usage Reporting Pipeline**: Added tracked generation paths and a capability-gated usage sink across OpenAI, Anthropic, Gemini/Vertex, Ollama, and OpenAI-compatible providers, including streamed web-search branches and reasoning/thinking token visibility.
- **SGLang Inference**: Added SGLang inference service support.

### Chat-app & UI Improvements
- **Admin Costs**: Added admin-panel usage and cost visibility through expanded audit fields and a new Costs tab backed by aggregate usage metrics.
- **Admin Panel**: Improved admin panel UX and general interface polish.
- **General UX**: Applied additional user experience refinements across the client.

### Bug Fixes & Technical Improvements
- **Usage Aggregation**: Added `GET /admin/observability/usage` aggregation support across SQLite, Postgres, MongoDB, and Elasticsearch backends.
- **Pricing Drift Checks**: Added a read-only pricing drift checker that compares local pricing against LiteLLM and OpenRouter sources for mismatches, missing models, and retired exact-key entries.

### Documentation & Configuration
- **Cost Tracking Docs**: Added token usage and cost tracking documentation covering architecture, provider wiring, pricing updates, and known follow-up work for non-token-billed media/OCR services.
- **Pricing Config**: Added the new pricing configuration file for local rate management.

## [2.11.1] - 2026-07-28

### Core System Updates
- **Web Search Source Citations**: Gemini, OpenAI, xAI, and Anthropic native web-search responses now append a `Sources:` list of the pages the model actually cited, for both streaming and non-streaming generation. OpenAI falls back to the search call's visited URLs when the model omits inline citations; query types OpenAI backs with an internal data feed (e.g. weather) have no citable URL and remain source-less by design.
- **Reasoning Effort**: Added a provider-agnostic reasoning-effort override across inference config, adapter config, and allowed model entries, mapping to each provider's native effort/thinking controls.
- **OpenAI MCP Tool Calls**: Migrated OpenAI MCP function calling from Chat Completions to the Responses API, enabling reasoning-enabled tool workflows and replay of reasoning/function-call context.
- **MCP Mount**: Fixed the broken `/mcp` FastMCP mount path and chained its lifespan into the server lifecycle so real MCP requests initialize correctly.
- **Docker Images**: Added missing OpenAI image-generation skill support and Gemini video-generation support to the relevant Docker images.

### Chat-app & UI Improvements
- **Paused Backend UX**: Display 503 paused-server chat responses as localized try-again-later warnings instead of application errors.
- **orbitchat**: Published orbitchat v3.13.3.

### Bug Fixes & Technical Improvements
- **MCP Discovery Recovery**: Failed MCP tool discovery now retries automatically after a configurable interval, using concurrent, short-lived discovery attempts while preserving cached tools from healthy servers; recovered MCP servers become available without restarting ORBIT.
- **Autocomplete for Conversational Adapters**: Autocomplete now also draws suggestions from skills' `routing_examples` (e.g. "search the web for", "make a pdf of"), so passthrough/conversational adapters with no retriever templates of their own (e.g. `simple-chat`) surface discovery hints, not just intent-template `nl_examples`.
- **Adapter Reload Cache Invalidation**: Fixed a bug where toggling an adapter's `supports_autocomplete`, `auto_routable_skills`, or `available_skills` on reload didn't take effect until the autocomplete cache TTL lapsed or the server restarted; adapter reload now clears the full autocomplete cache since dependent adapters can embed another adapter's skill examples.
- **Gemini Video Generation**: Fixed Gemini video generation behavior and packaging.
- **MCP Security & Tests**: Added Host/Origin validation for the MCP mount and integration coverage against the real FastMCP mount.
- **Provider Effort Overrides**: Fixed dropped Anthropic per-request effort overrides and applied effort overrides to xAI web-search paths.
- **Admin Panel Gating for Non-Metrics Roles**: Fixed the admin panel firing requests that the signed-in role can never be authorized for. Roles without `metrics.read` (`analyst`, `user-manager`) landed on the Overview dashboard showing empty "WAITING" cards and a permanent "Reconnecting…" status, retrying the `/ws/metrics` WebSocket every 5 seconds against a server that always refuses it; roles without `system.manage` (`analyst`, `auditor`, `user-manager`) logged a `GET /admin/info 401` on every page load. Overview now renders a permission notice instead of opening the socket, sessions land on the first tab whose content they can actually use (Feedback for `analyst`, Users for `user-manager`), the reconnect loop stops on the 4401/4403 permission close codes, and the version lookup is skipped without `system.manage`. Matches the existing Ops-tab/`logs.read` gating pattern; no permission changes.
- **Prompt Update `timestamp` Crash**: Fixed a `'str' object has no attribute 'timestamp'` 500 error when updating a system prompt via the admin/persona panel with a cache service (Redis) in front of the database — the cache stampede-lock fallback wasn't converting cached ISO date strings back to `datetime`, and prompt response serialization assumed `created_at`/`updated_at` were always `datetime`. Added regression tests in `server/tests/test_admin/test_prompt_service.py`.

### Documentation & Configuration
- **MCP Examples**: Improved the MCP server sample and added a business example intro/persona plus a tool-calling demo video.
- **MCP Docs**: Added a conformance baseline and corrected MCP protocol documentation.
- **Docker Setup**: Improved custom Docker image scripts, added document-generation adapter support, and refreshed the default installation database.

## [2.11.0] - 2026-07-23

### Core System Updates
- **Realtime Voice Conversations**: Added full-duplex realtime voice conversations with secure WebSocket proxying, microphone capture, interruptible playback, live transcripts, adapter capability detection, and responsive call controls.
- **Voice History Persistence**: Persisted OpenAI Realtime and Gemini Live voice turns through the chat history service, returning message IDs so feedback can attach to voice messages and cleared conversations behave consistently.
- **Realtime Voice Architecture**: Extracted shared realtime voice handler scaffolding into a base class so provider implementations only carry their protocol-specific bridge logic.
- **Gemini OCR**: Added a native Gemini OCR backend for single-call document understanding without rasterization, with config wiring, documentation, and tests.
- **Async Document Uploads**: Moved document uploads onto the same quick-upload/background-processing path as other file types so clients get immediate processing state, polling, and cancellation semantics.
- **Server Pause/Resume**: Added `orbit pause`/`orbit resume` and admin pause/resume APIs to reject new chat, A2A, and realtime voice requests without stopping the server.
- **Multi-Worker Support**: Implemented real multi-worker startup with uvicorn's multiprocess supervisor and updated admin/CLI process controls for stop, shutdown, restart behavior, and force-stop safety.

### Chat-app & UI Improvements
- **Voice UX**: Added realtime voice conversation UI support with call status, duration, mute controls, localized errors, agent info, accessibility improvements, and light/dark styling.
- **Upload UX**: Improved upload progress and cancellation for images, documents, pasted files, and conversation cleanup while reducing polling races and deletion-related 404 noise.

### Bug Fixes & Technical Improvements
- **OpenAI Realtime Barge-In**: Lowered the OpenAI Realtime VAD threshold and fixed turn tracking so late transcription events no longer create duplicate or reordered voice messages.
- **Upload Processing**: Fixed processing-state cleanup and preserved pasted files during multi-file uploads.
- **Multi-Worker Startup**: Fixed a startup crash (`TypeError: Multiprocess.__init__() got an unexpected keyword argument 'target'`) on newer uvicorn releases (0.51+) that dropped the `target` parameter from its multiprocess supervisor API; the server now detects which API shape is installed and uses it accordingly.
- **Multi-Worker Logging**: Fixed a log-rotation race under `performance.workers > 1` where every worker wrote to the same `orbit.log`, causing lost log lines when two processes rotated it independently. Each worker now logs to its own PID-scoped file, swept clean 24 hours after a crashed worker's replacement starts (capped at 20 retained dead-worker log families) so crash evidence survives long enough to be inspected without accumulating unbounded disk usage.
- **Multi-Worker Adapter Reloads**: Fixed `POST /admin/reload-adapters`/`/admin/reload-templates` under `performance.workers > 1` only updating whichever single worker served the request, leaving every other worker on stale adapter config/templates until restarted. Each worker now polls a durable generation counter every 5s and fully reloads locally when a sibling's reload bumps it, with failed propagation attempts retried on every subsequent tick instead of being silently abandoned.
- **Multi-Worker Postgres Startup**: Fixed a startup crash (`duplicate key value violates unique constraint "pg_type_typname_nsp_index"`) when multiple workers raced to create the same brand-new table/index/column at once on first boot against a Postgres backend — Postgres's `IF NOT EXISTS` DDL isn't atomic across concurrent sessions. The loser of that race now treats it as benign (the table already exists, which is what it wanted) instead of failing its entire startup.

### Documentation & Configuration
- **Realtime Voice Examples**: Added a realtime grounded assistant video/example and refreshed realtime voice materials.
- **Operations Docs**: Documented pause/resume, multi-worker startup and shutdown, force-stop safety, and the new durable system state schema.

## [2.10.1] - 2026-07-20

### Core System Updates
- **Grounded Realtime Voice**: Added provider-agnostic realtime grounding so OpenAI Realtime voice adapters can answer factual questions through live RAG lookups before speaking the response.
- **Gemini Live STS**: Added Gemini Live as a second realtime speech-to-speech provider using the same ORBIT client protocol and grounding flow as OpenAI Realtime.
- **Adapter SDK**: Added an adapter SDK and CLI for scaffolding valid adapter configs, validating required fields, rendering YAML templates, registering adapters, and optionally enriching metadata with AI.
- **Realtime Audio Cleanup**: Removed the old websocket audio adapters in favor of the realtime STS provider architecture.

### Chat-app & UI Improvements
- **Admin Dashboard**: Improved dashboard metric cards with clearer health states, trend handling, dual-axis request/error charts, better timestamp spacing, and an error-budget reliability indicator.
- **Realtime Voice Client**: Redesigned the realtime voice test client with a provider-agnostic UI — a duplex signal strip and a dynamic provider/model readout — and renamed it from `openai-realtime-voice` to `realtime-voice`.

### Documentation & Configuration
- **Voice QA Docs**: Added grounded realtime voice architecture documentation, a manual test playbook, and demo adapter/prompt configuration.
- **Roadmap Docs**: Updated the guide with current limitations, roadmap details, and planning notes for upcoming releases.

## [2.10.0] - 2026-07-18

### Core System Updates
- **RBAC**: Replaced the binary admin/user role with a permission-based RBAC model, including multi-role users, localized enforcement across auth paths, and a one-time migration from legacy role storage.
- **SSO Role Handling**: Tightened SSO-provisioned account handling so password resets no longer create local hashes, locally assigned admin-panel roles persist for non-allowlisted identities, and allowlisted identities still resolve to admin.
- **Feedback Input**: Added backend support for an optional free-text feedback field on thumbs-down reactions, with persistence and rehydration.
- **Admin Panel**: Added feedback analytics to the admin panel, including trends, satisfaction metrics, adapter comparisons, and richer negative-feedback insights.

### Chat-app & UI Improvements
- **Feedback Input**: Added an optional free-text comment box to thumbs-down feedback, with live character counting, rehydration on reload, and edit support.
- **Model Picker**: Redesigned the model selector with searchable details, clearer labeling, keyboard navigation, responsive styling, and improved combobox accessibility.
- **orbitchat**: Published orbitchat 3.12.1.
- **Mobile UX**: Improved the mobile composer and sidebar flow, keeping Skills visible, auto-closing the sidebar after clearing conversations, and highlighting the active conversation.

### Bug Fixes & Technical Improvements
- **Feedback Service**: Updated feedback submission and rehydration paths to persist comments, keep reactions stable when a note is edited, and enforce the new comment length constraint.
- **Analytics APIs**: Added authenticated admin analytics endpoints and cross-database test coverage for the feedback dashboard.
- **SSO Controls**: Hid password-change and password-reset controls for SSO-provisioned accounts and aligned the server-side checks with the UI.

### Documentation & Configuration
- **RBAC Docs**: Updated authentication and RBAC documentation to match the new SSO role behavior and added a troubleshooting note for roles reverting to admin.

## [2.9.5] - 2026-07-17

### Core System Updates
- **Runtime Model Overrides**: Added runtime provider/model overrides for chat and MCP inference, with conversation-history budgets enforced against the selected model.
- **Voice Translation**: Added an OpenAI Realtime Translation adapter for stateless live voice translation with target-language switching.
- **S3 Access**: Added dedicated IAM access for S3 file storage so uploads can use long-lived credentials independent of Bedrock access.

### Chat-app & UI Improvements
- **orbitchat**: Published orbitchat 3.11.11.
- **Composer UX**: Improved upload-chip and attach-panel behavior, including paste handling, Escape dismissal, and duplicate-chip prevention.
- **Voice UI**: Added a target-language selector to the realtime translation client and updated the voice client flow.

### Bug Fixes & Technical Improvements
- **Model Reporting**: Fixed the client-facing model label so chat, image, video, and TTS responses report the actual model that produced them.
- **Conversation History**: Fixed the conversation history handler test expectation for regenerated messages.
- **Markdown Preview**: Fixed light-mode markdown preview styling so dark-system preferences no longer force near-white text.

### Documentation & Configuration
- **Config Updates**: Updated config files, environment examples, and docs to reflect the new S3 access flow and voice translation settings.
- **Reference Material**: Added the OpenAI Realtime Translation prompt example and refreshed conversation-history documentation for runtime model overrides.

## [2.9.4] - 2026-07-15

### Core System Updates
- **Follow-Up Memory**: Added session memory for image, video, and document generation follow-ups so refinements build on the previous turn's effective prompt/spec.

### Chat-app & UI Improvements
- **orbitchat**: Published orbitchat 3.11.9.
- **Intro Reload**: Fixed intro content reloading on page refresh instead of using stale cached content.
- **Mobile Layout**: Corrected skill-pill and text alignment in the mobile orbitchat composer.

### Bug Fixes & Technical Improvements
- **Chart Rendering**: Improved document chart rendering quality with higher-resolution output, clearer typography, wrapped labels, and better legend/grid styling.
- **Memory Storage**: Fixed thread-dataset upserts and cleanup so follow-up memory remains consistent across the SQLite backend and conversation deletes.

### Documentation & Configuration
- **Config Cleanup**: Removed the obsolete `dialoga` config file.
- **Validation Docs**: Added a manual chart-generation playbook with validation prompts.

## [2.9.3] - 2026-07-13

### Core System Updates
- **Skill Routing**: Added automatic skill intent detection and adapter-scoped embedding for routing plain user turns to the right skill without an explicit skill picker selection.
- **File Handling**: Redesigned file attachment handling to prevent duplicate attachments and keep markdown/file context aligned.
- **Model Selection**: Fixed single-model adapters so the model picker shows the plain model name instead of a provider-prefixed variant.

### Chat-app & UI Improvements
- **Composer UX**: Redesigned the file attachment UI with shared chips, thumbnails, and clearer progress indicators.
- **Assistant Labels**: Added a “Generated by {model}” caption under assistant responses so the producing model is visible in chat.
- **Link Rendering**: Fixed standalone URL rendering in user bubbles.
- **orbitchat**: Published orbitchat v3.11.6.

### Bug Fixes & Technical Improvements
- **Conversation Init**: Fixed stray 422s for brand-new conversations and kept adapter info loading scoped to the conversation.

### Documentation & Configuration
- **Config Reference**: Updated the repository to treat config files as the source of truth and refreshed config-related links and docs.
- **Architecture Diagram**: Updated the architecture diagram to reflect the new MQ async endpoint.
- **Documentation**: Added the RABC technical document and removed outdated recipe docs.

## [2.9.2] - 2026-07-09

### Core System Updates
- **Message Queue**: Added a broker-native RabbitMQ message-queue surface with request/reply envelopes, dead-letter handling, and a worker lifecycle command.
- **Auth Sync**: Added postgres-to-sqlite auth synchronization so fresh SQLite installs can be rebuilt from PostgreSQL-backed deployments.
- **Chunking Strategy**: Added a markdown-header-aware chunking strategy to keep sectioned content aligned with its headings.
- **Model Discovery**: Fixed single-model adapters (no `allowed_models` configured) returning a provider-prefixed model name (e.g. `cohere-command-r7b-12-2024`) instead of the plain model name used by the multi-model path.

### Chat-app & UI Improvements
- **Admin Tables**: Stabilized selectable-row checkbox behavior in admin tables by avoiding full re-renders, fixing dimensions, and refining checkbox styling and focus states.
- **Architecture Diagram**: Updated the architecture diagram to reflect the new MQ async endpoint.

### Bug Fixes & Technical Improvements
- **API Key Logging**: Consolidated admin-route API key masking and fixed logging so raw identifiers are no longer emitted.
- **Default Database**: Updated the default `orbit.db` installation and clear-chat script to include current schema, audit, and session data.
- **Rate Limiting & Throttling**: Fixed middleware that only ever activated with Redis, ignoring the configured cache provider; also removed the redundant `sqlite_cache.enabled` flag, which could override the `cache.enabled` master switch and unexpectedly disable dependent services.
- **Chart Generation**: Fixed overlapping x-axis labels in generated chart images (PDF/DOCX/PPTX) by rotating labels based on length, not just category count.
- **Cohere Vision**: Fixed a config key mismatch (`api_base` vs `base_url`) that silently downgraded Cohere vision requests to the v1 API, causing hallucinated image descriptions; also fixed a duplicated `/v2` path segment that caused 404s once the v2 client was correctly selected.

### Documentation & Configuration
- **Message Queue Docs**: Added message-queue architecture, local setup, and protocol documentation, plus corresponding README and configuration updates.
- **RBAC Docs**: Added technical documentation for ORBIT's RBAC features and roadmap.

## [2.9.1] - 2026-07-08

### Core System Updates
- **Audio Generation**: Added an audio generation skill with file-backed TTS output, persistent download support, and threaded API/client wiring.
- **OCR Pipeline**: Added AI/LLM-based OCR with Mistral-native and vision-backed paths, configurable via the file-processing priority chain.
- **Admin Panel**: Replaced settings tabs with a dropdown and added missing `secrets_management` and cache sections to the minimal Docker config.
- **Tooling & Safety**: Fixed Gemini MCP schema handling by stripping unsupported `additionalProperties`, and tightened rate-limiting middleware behavior.

### orbitchat
- **Audio UX**: Improved audio playback controls and user-pill feedback states.
- **orbitchat**: Published orbitchat 3.11.2 and added audio-related generation support in the client.

### Bug Fixes & Technical Improvements
- **Generator/Adapter Flow**: Added context-aware rewriting for audio generation and fixed prompt handling across generation skills.
- **Admin Tables**: Stabilized selectable-row checkbox behavior in admin tables to prevent first-selection jitter, with fixed checkbox sizing and refined custom checkbox states.
- **API Key Logging**: Consolidated redundant API key masking logic in admin routes into a shared `mask_api_key` utility, restored info-level audit logging for API key deletion, and ensured record identifiers are masked before logging (they can resolve to raw API keys).

### Documentation & Configuration
- **Docs Sync**: Updated configuration documentation to match the current config schema.
- **Cleanup**: Removed outdated recipe docs.

## [2.9.0] - 2026-07-07

### Core System Updates
- **Cache Providers**: Added pluggable cache providers with SQLite, Redis, and Memcached backends, plus a master `cache.enabled` switch to fully disable caching when needed.
- **Cloud Secrets**: Added pluggable cloud secrets management with environment, AWS, Azure, and GCP-backed resolution.
- **Gemini Tool Calling**: Fixed Gemini MCP tool schemas by stripping unsupported `additionalProperties` fields.
- **Rate Limiting**: Fixed throttling middleware behavior and preserved correct limit enforcement.

### Chat-app & UI Improvements
- **Admin Panel**: Polished the admin panel with adapter auto-reload after save, capability-aware template reload visibility, export-button contrast fixes, topbar user identity display, and a dedicated email field in the Users panel.
- **Model/Config Docs**: Updated BitNet settings and instructions.

### Bug Fixes & Technical Improvements
- **Dashboard Latency**: Excluded unmatched routes from dashboard latency calculations.

### Documentation & Configuration
- **Configuration Docs**: Synced `configuration.md` with the current `config.yaml`.
- **Release Note**: Captured the `ORBIT v2.8.3` patch release update in this changelog cycle.

## [2.8.3] - 2026-07-05

### Core System Updates
- **File Storage**: Added pluggable cloud storage backends for file uploads and generated media, with filesystem, S3, MinIO, Azure, and GCS support selected through `files.storage_backend`.
- **File Encryption**: Added AES-256-GCM encryption at rest for file bytes and metadata sidecars, then extended it to vector-store chunk text and extracted content.

### Documentation & Configuration
- **File Guides**: Added an AWS S3 file storage setup guide and updated comparison guides with file-management and encryption details.
- **Architecture Diagram**: Refreshed the README architecture section with the revised diagram and centered caption layout.
- **Project Cleanup**: Removed the star history chart to simplify and declutter the project presentation.

### Chat-app & UI Improvements
- **Admin Panel**: Polished the admin panel with adapter auto-reload after save, capability-aware template reload visibility, and UI fixes for the overview export button, topbar user identity display, and user email fields.

## [2.8.2] - 2026-07-04

### Core System Updates
- **Authentication**: Added optional external identity provider support on top of local username/password auth, with config-driven OIDC providers and updated auth references.
- **Admin SSO**: Fixed Entra SSO admin-auth issues and aligned API key collection resolution with the configured MongoDB layout.

### Chat-app & UI Improvements
- **Settings Editor**: Split the admin Settings tab into sectioned category editors with a raw-file fallback, then refined the category layout and save/reload controls.
- **Admin Controls**: Polished action buttons in the admin panel with icon-based save/reload/cancel controls and improved header text readability.

### Bug Fixes & Technical Improvements
- **PostgreSQL Startup**: Prevented startup migration deadlocks in the PostgreSQL service by separating read helpers from transactional writes.
- **Metrics Routing**: Fixed metrics route labels and request totals so parameterized endpoints are normalized correctly and dashboard counts stay accurate.

## [2.8.1] - 2026-07-03

### Bug Fixes & Technical Improvements
- **Regenerate/Edit Flow**: Fixed regenerate and edit-regenerate persistence bugs so cancelled streams no longer leak into the next request, existing turns are updated in place instead of duplicated, and the frontend/server/Node API all target the correct message and turn IDs during regeneration.

## [2.8.0] - 2026-07-01

### Core System Updates
- **PostgreSQL Backend**: Added PostgreSQL as a third internal-services database backend alongside SQLite and MongoDB, implementing a locked database service for transaction isolation, dedicated audit log storage, config/env var wiring, and a sqlite-to-postgres migration script.
- **Opportunistic MCP Tool Calling**: Added a `capabilities.mcp_tools` adapter flag (gated by a new `mcp_client.allow_opportunistic` global switch) that lets any conversational/passthrough adapter call MCP tools inline on any turn, deciding on its own whether a tool is needed — no `skill: "mcp-agent"` field or adapter swap required. Reuses the same bounded, multi-step tool-calling loop as the explicit `mcp-agent` skill (extracted into a shared `run_tool_calling_loop()`), with zero external agent-framework dependency (no LangChain/AutoGen/CrewAI).

### Chat-app & UI Improvements
- **Internationalization (i18n)**: Introduced multi-language UI support via `react-i18next` with localStorage persistence, browser locale detection, and English/French translation bundles configurable via `orbitchat.yaml`.

### Bug Fixes & Technical Improvements
- **Language Switch Routing**: Fixed a regression where changing languages triggered route synchronization and generated a new conversation.
- **Generator Adapter Provider Resolution**: Fixed document/image/video generator adapters (`rewrite_provider`/`rewrite_model`) and voice adapters (`fetch`, `openai_realtime`) being incorrectly gated on the global `inference_provider`'s enabled status during preload, causing false "disabled provider" warnings and startup errors even though these adapters resolve their own provider independently; also fixed a regression where `fetch` adapters stopped returning any response after being excluded from LLM inference.

## [2.7.11] - 2026-06-30

### Core System Updates
- **Docker Publishing**: Built production Docker images from stable release artifacts by default, with opt-in checkout and local tarball modes for development and release testing, plus provider-specific config overlays and runtime secret guidance.
- **SQLite Auth Sync**: Added SQLite-to-SQLite auth sync for migrating personas and API keys from a backup database into a fresh SQLite database.
- **Release Guidance**: Updated deployment guidance to emphasize installing the latest stable release in production environments.

### Bug Fixes & Technical Improvements
- **Azure Tool Calling**: Implemented `generate_with_tools` in `AzureOpenAIInferenceService` to prevent Azure tool-calling requests from failing with `NotImplementedError`.
- **Anthropic Sampling Params**: Removed `temperature` and `top_p` from Anthropic inference and reranking requests and configs, fixing `400 invalid_request_error` failures from Claude models that no longer accept these parameters.
- **Docker Runtime Defaults**: Added Ollama readiness controls, corrected direct-run commands for host Ollama, and preserved the default admin password environment value for first-run containers.
- **Technical Debt Cleanup**: Removed deprecated and backward-compatible code, trimming unused paths across the codebase.

## [2.7.10] - 2026-06-28

### Core System Updates
- **Chart Rendering**: Added chart rendering to generated PDF, DOCX, and PPTX documents, embedding section-level charts as higher-resolution PNG images with support for bar, line, pie, area, and composed dual-axis charts.
- **Node API**: Brought the Node API client into parity with server routes by adding media fields, model and skill params, new response interfaces, and the corrected deactivate-api-key route.
- **orbitchat v3.10.9**: Published the latest chat client release.

### Chat-app & UI Improvements
- **Export Toolbar**: Added copy-code and PNG export actions for charts and Mermaid diagrams, then extended the toolbar to SVG and ABC renderers.

### Bug Fixes & Technical Improvements
- **Azure Tool Calling**: Implemented `generate_with_tools` in `AzureOpenAIInferenceService`, resolving a `NotImplementedError` when tool-calling was invoked with the Azure provider.
- **PDF Rendering**: Rendered emojis correctly in PDFs instead of replacement characters.
- **Regression Fixes**: Cleaned up unit test regressions, including the vision config key and streaming audio mock behavior.
- **SQLite Thread Datasets**: Added the missing `thread_datasets` table and indexes to SQLite initialization so database fallback storage for conversation thread datasets is available.

### Documentation & Configuration
- **Integration Guides**: Added Open WebUI integration instructions and a LiteLLM comparison guide.
- **README Cleanup**: Streamlined the README for faster scanning and better front-loading of the main value proposition.

## [2.7.9] - 2026-06-26

### Core System Updates
- **LiteLLM Integration**: Added LiteLLM support for ORBIT's OpenAI-compatible endpoint with standalone, Python SDK, and Docker proxy setup guidance, plus a ready-to-use proxy config and minimal inference-only deployment notes.
- **Azure OpenAI**: Added Azure OpenAI integration instructions and updated Azure settings, including logging changes and safer defaults.

### Bug Fixes & Technical Improvements
- **Intent Extraction**: Improved domain extractor parameter handling for relative day values, directional decimal bounds, and required-parameter fallback behavior, with new examples to keep timeless queries from hitting overly specific templates.
- **MCP Client**: Added HTTP transport support to the MCP client while preserving transport-specific timeouts and redirect behavior, and introduced token shorthand plus shared header expansion across transports.

## [2.7.8] - 2026-06-24

### Bug Fixes & Technical Improvements
- **Logging Verbosity**: Reduced startup log noise by downgrading ~700 per-component initialization messages (adapter registration, provider caching, retriever init, vector store connections, datasource discovery, middleware config details) from INFO to DEBUG across 130 server files; suppressed `langid.langid` third-party initialization spam via the logger config.

### Core System Updates
- **Web Search**: Added a provider-agnostic `web-search` adapter type that decouples search retrieval from LLM synthesis, enabling any configured LLM to answer using search results fetched from a dedicated backend.
- **Sakana AI Integration**: Integrated the Sakana AI Fugu API as an inference provider with support for streaming, tool calling, connection verification overrides, and rate-limit error handling.
- **Windows Support**: Added native Windows deployment files (`setup.bat`, `orbit.bat`, `win_setup_helper.py`, and `install/windows.md`) to run ORBIT natively without requiring WSL.
- **Docker & Deployments**: Hardened the Docker build and publish flow with `uv` installation, configurable CUDA and UID/GID permissions, persisted cache directories, and content-aware health checks.
- **Service Loading**: Optimized service loading and cleanup by adding a retrieval-capability helper to skip preloading/clearing embedding, reranker, and vision services for passthrough adapters, and aligned audio cleanup behavior.

### Chat-app & UI Improvements
- **Skills Invocation**: Configured skills to clear immediately after a single invocation, and limited skill availability to thread replies for threaded adapters.
- **Streaming Experience**: Replaced the blinking cursor with a subtle pulsing dot at the end of streaming markdown content to improve text readability.
- **UI Layout & Versioning**: Displayed the package version in settings, centered single agent cards in the list layout, and polished the about dialog.
- **Out of Service Page**: Revamped the UI and user experience on the "out of service" page.
- **orbitchat v3.10.3 & v3.10.5**: Published new client package releases and updated customer order adapter settings.

### Bug Fixes & Technical Improvements
- **Security**: Patched 5 npm vulnerabilities by upgrading Vite to 6.4.3, react-syntax-highlighter to 15.6.6, and overriding prismjs to ^1.30.0.
- **Build Optimization**: Split the 2MB main vendor bundle into named chunks (markdown, syntax, auth, charts) to enable independent browser caching.
- **Azure Provider**: Switched to the async Azure AI inference client, corrected config field mapping (`base_url` to `endpoint`), corrected the system message parameter injection, and updated the default multimodal provider.
- **DOCX Previews**: Normalized Word and symbol private-use bullet glyphs in DOCX previews to display correct bullet formatting instead of empty rectangles.
- **Folder Renaming**: Updated client reference naming from `orbit-chat`/`chat-app` to `orbitchat` across the repository.

### Documentation & Configuration
- **Documentation**: Added a detailed comparison between ORBIT and Open WebUI, and improved general content and discoverability.

## [2.7.7] - 2026-06-21

### Bug Fixes & Technical Improvements
- **Reranker Reload**: Fixed `'NoneType' object has no attribute 'messages'` crash when reloading an adapter that inherits the global Anthropic reranker. The dependency cleaner was calling `RerankingServiceManager.clear_cache()` via the `services.` import path while the cache manager used the `server.services.` namespace package path (set by `PYTHONPATH`), so the close-on-removal left a stale `client=None` instance in the unreachable singleton. Fixed by aligning the import in `dependency_cache_cleaner.py` to use the same `try: server.services / except: services` pattern already used by `reranker_cache_manager.py`.

### Core System Updates
- **Circuit Breakers**: Hardened adapter circuit breaker resilience with safer event dispatching, locking, half-open probe gating, and added admin panel controls to view backoff states and reset circuits.
- **Log Tailing**: Added an admin endpoint to list and select specific rotated log files for tailing, with a fallback to the newest log file.
- **Admin Panel**: Added the ORBIT version number to the interface and introduced general UX refinements.

### Orbitchat
- **Authentication**: Added Microsoft Entra ID (Azure AD) as an authentication provider alongside Auth0, including a new `auth.provider` configuration field, MSAL integration, and support for Microsoft Entra ID environment variables.
- **Model Picker**: Redesigned the model dropdown with a wider trigger, live search/filter input, and a `createPortal`-based menu that escapes parent overflow clipping and dynamically aligns using a `ResizeObserver`.
- **Auth Controls**: Disassociated authentication controls from the header-enabled state, ensuring login/logout options render whenever authentication is enabled, and prevented duplicate controls on mobile.
- **orbitchat v3.10.2**: Published latest client package releases.

## [2.7.6] - 2026-06-18

### Bug Fixes & Technical Improvements
- **Anthropic Reranker**: Fixed model override being ignored — `AnthropicRerankingService` now unconditionally applies the reranker-specific model instead of deferring to the base class default (`claude-sonnet-4-20250514`); corrected model ID in `config/rerankers.yaml` from `claude-haiku-4-5` to `claude-haiku-4-5-20251001`.

### Core System Updates
- **Install Wizard**: Added an interactive setup wizard via `./install/setup.sh --wizard` to configure common use cases, AI providers, API keys, and related config files non-destructively.
- **Document Generation**: Split the monolithic document renderer into per-format modules for PDF, DOCX, XLSX, PPTX, Markdown, and CSV, with a thin dispatcher preserving existing import paths.
- **Rewrite Model Overrides**: Added `rewrite_model` support for document generation adapters so spec-generation models can be overridden independently from the selected provider.
- **Provider Caching**: Fixed stale OpenAI-compatible provider client reuse by rebuilding lost SDK clients, resetting verification state, and avoiding cache retention for failed initializations.

### Audio & STT
- **Whisper Service**: Moved synchronous transcription work into a thread pool, preserved MIME-derived file extensions for FFmpeg, and hardened cleanup behavior.
- **Cohere STT**: Fixed multipart field ordering so Cohere receives `model` and `language` before the uploaded file.

### Chat-app & UI Improvements
- **orbitchat v3.9.9**: Published the latest chat client package and enabled Markdown and CSV document adapters by default.
- **Document Previews**: Added Markdown and CSV preview/download support, including Markdown modal rendering and capped CSV table previews.

### Documentation & Configuration
- **Provider Matrix**: Added README matrices for inference providers, capabilities, data sources, vector databases, and integration types.
- **Adapter Configs**: Registered Markdown and CSV generator adapters and added `rewrite_model` comments across document generator adapter configs.

## [2.7.5] - 2026-06-17

### Core System Updates
- **Adapter Contract**: Standardized adapter filtering compatibility on the base class, fixed skipped base initializers, removed name-based capability inference, and isolated the global adapter registry in tests.
- **API Contract**: Hardened admin and auth routes to stop leaking internal exception messages, added typed API contracts, and consolidated serialization helpers.
- **Model Routing**: Updated image generation to branch Gemini multimodal models through `generate_content()` while preserving Imagen `generate_images()` support.
- **Document Renderer Refactor**: Split the monolithic `document_generation_service.py` into a per-format package (`base.py`, `pdf.py`, `docx.py`, `xlsx.py`, `pptx.py`, `renderer.py`) with a thin `DocumentRenderer` dispatcher; zero changes to existing import sites.
- **Markdown Document Generation**: Added `MarkdownRenderer` producing UTF-8 `.md` output with GFM pipe tables, section headings, and bullet lists; registered `md` MIME type and format hint for the spec-generation LLM prompt.
- **CSV Document Generation**: Added `CSVRenderer` using the stdlib `csv` module (no new server dependency); multi-section files separate blocks with a heading row; registered `csv` MIME type and format hint.
- **New Adapters**: Added `markdown-generator` and `csv-generator` adapter configs and registered both in `adapters.yaml`.

### Audio & STT
- **Whisper Service**: Run `model.transcribe()` in a `ThreadPoolExecutor` so the synchronous CPU/GPU call no longer blocks the async event loop; use the `mime_type` kwarg to derive the correct temp-file extension (e.g. `.mp3` for `audio/mpeg`) so FFmpeg picks the right demuxer; guard `torch.cuda.empty_cache()` behind `WHISPER_AVAILABLE`; shut down executor on `close()`.
- **Cohere STT**: Fixed 400 error caused by Cohere requiring form fields before the file part in the multipart body; fields are now passed as an ordered list through `files` so `model` and `language` are always serialised before the file attachment.

### Bug Fixes & Technical Improvements
- **PDF Rendering**: Sanitized Unicode characters before ReportLab output to prevent black-box glyphs in generated PDFs.
- **File Retrieval**: Fixed `audio-transcription` and similar adapters returning no context: normalized `score` → `confidence` on raw ChromaDB results before domain filtering; skip confidence-threshold discard when explicit `file_ids` are provided (results are still sorted by score so the most relevant chunks rank first); propagated `confidence_threshold` from adapter config to `QADocumentAdapter` and `FileAdapter`, both of which previously ignored it when passed as a keyword argument.
- **Refactoring**: Cleaned up file organization and applied minor internal refactors.

### Testing
- **Whisper Tests**: Added `test_close_shuts_down_executor`, `test_speech_to_text_uses_mime_type_extension`, and `test_speech_to_text_raises_if_model_not_loaded`; extended `test_service_initialization` to assert `_executor` is set.

### Chat-app & UI Improvements
- **Document Previews**: Extended `DocumentDisplay` with inline preview and download support for Markdown (rendered via the existing `MarkdownRenderer` component) and CSV (parsed with papaparse, capped at 25 rows with a truncation notice when the file contains more); added `FileCode` icon for Markdown and reused `FileSpreadsheet` for CSV; Markdown also supports the full-screen modal preview.
- **Dependencies**: Added `papaparse ^5.5.3` and `@types/papaparse` to orbitchat for CSV parsing.

### Documentation & Configuration
- **Diagrams & Badges**: Updated architecture diagrams and replaced broken GitHub badges with static alternatives.
- **Cleanup**: Removed the personaplex integration and refreshed related project files.

## [2.7.4] - 2026-06-14

### Core System Updates
- **Service Caching**: Refactored service cache managers (provider, embedding, reranker, vision, audio) onto a shared `ServiceCacheManager` base to standardize lifecycle, locking, event-based initialization coordination, and atomic entry removal.
- **Image & Video Caching**: Added `ImageGenerationCacheManager` and `VideoGenerationCacheManager` to extend the shared caching base to image and video generation services, and integrated them into preloading and health check stats.
- **Config Logging**: Simplified startup configuration and load-time summary logging by using direct logger calls and removing duplicate loaders.

### Documentation & Configuration
- **Tutorials**: Refactored the monolithic tutorial document into a sectioned index and added a new skills tutorial showing how to expose and invoke the Image skill.
- **Visuals & Content**: Updated the inference segregation diagram and main page content, and removed the outdated architecture section.

## [2.7.3] - 2026-06-12

### Core System Updates
- **Inference Server**: Fixed startup and shutdown wiring, including static asset mounting, idempotent environment loading, and shutdown exception surfacing.
- **Docker & SQLite**: Enforced LF line endings on the Docker entrypoint and implemented automatic schema migration for SQLite databases.
- **Shared Utilities**: Consolidated IP extraction logic and path exclusion into shared utilities; hardened the rate limiter to correctly ignore proxy headers when `trusted_proxies` is empty.
- **Domain Extraction**: Addressed code review findings in domain extraction, including email regex validation, negative integer handling, and percentage ratio formatting.

### Chat-app & UI Improvements
- **Clipboard Management**: Fixed image-to-clipboard functionality (#209) and disabled the copy-to-clipboard icon for video content.
- **General UX**: Updated the author profile link and performed general code simplifications to improve maintainability.

### Bug Fixes & Technical Improvements
- **Git Configuration**: Added `.gitattributes` to enforce LF line endings on all shell scripts.

### Documentation & Configuration
- **Architecture**: Added a new high-level ORBIT architecture diagram.
- **README**: Improved overall content clarity and onboarding friendliness.
- **PR Testing**: Expanded the PR testing guide for maintainers with new methods for local review and remote cleanup.

## [2.7.2] - 2026-06-08

### Core System Updates
- Audio & STT: Implemented the Cohere STT service supporting FLAC, MP3, OGG, and WAV via the `/v2/audio/transcriptions` endpoint using the `cohere-transcribe-03-2026` model.
- Adapter Lifecycle: Refactored the adapter reload system to resolve initialization deadlocks (init-storm lock re-entry) and stale datasource connections during configuration reloads.
- Config Management: Hardened `config_manager.py` with improved relative path resolution for nested imports and more robust path-traversal guards.

### Chat-app & UI Improvements
- Model Picker: Relocated the model picker from the chat header to an inline pill within the message input bar.
- Threading: Enabled independent model selection for individual thread composers, ensuring each thread reply uses its own selected model state.
- UI Refinements: Extracted the shared model picker component with improved keyboard navigation (Escape dismissal) and focus management; improved mobile visibility and adapter-load synchronization.

### Bug Fixes & Technical Improvements
- Language Detection: Enhanced detection accuracy for Persian (preventing misclassification as Arabic) and standardized confidence threshold logic.
- Fault Tolerance: Standardized the `FaultTolerantAdapterManager` facade by implementing missing delegations for public methods.
- Service Hardening: Decomposed the language detection pipeline into focused heuristic and voting modules; added regression tests for datasource config isolation.

### Documentation & Configuration
- Architecture Docs: Updated `language-detection-architecture.md` to reflect the latest weighted voting formulas and Redis key-namespace logic.

## [2.7.1] - 2026-06-06

### Core System Updates
- Configuration: Hardened the config loader with safe defaults (disabled stack trace leakage and auto-clear of audit logs), implemented fail-fast validation for credentials, and added support for partial environment variable substitution.
- Security: Added an automated content scan for file uploads to detect and block common HTML/JS injection patterns (XSS) in the first 8KB of uploaded files.
- Dependencies: Added the `chonkie` package for improved chunk tokenization (#201).
- Templates: Updated various intent templates to align with the latest schema requirements.

### Chat-app & UI Improvements
- Windows Compatibility: Fixed several UI issues specific to Windows browsers, including the removal of layout-breaking vertical scrollbars and preventing agent descriptions from becoming scroll containers in Edge.
- Admin Panel: Refactored and deduplicated several UI helpers for API key management, persona editing, and error reporting.
- Identity & UX: Fixed the "Copy to Clipboard" functionality for API keys (#200) and updated product descriptions to reflect broader support for forthcoming STS audio providers.

### Bug Fixes & Technical Improvements
- Build: Resolved warnings related to missing dependencies in the tokenization pipeline.
- Layout: Optimized the `AppHeader` by removing redundant sticky positioning logic.

## [2.7.0] - 2026-05-31

### Core System Updates
- MCP Client: Added ORBIT-as-an-MCP-client support with the `mcp-agent` skill, external MCP server discovery, namespaced tool execution, and bounded multi-step tool-calling.
- Skills: Added the web-search skill for provider-native web search through the conversational adapter path.
- Providers: Fixed Mistral SDK import compatibility and updated the xAI Grok image model name.
- Adapters: Updated intent-adapter examples for the current structure.

### Bug Fixes & Technical Improvements
- MCP Tool-Calling: Hardened the agent loop with a text fallback on exhaustion, empty-tool support across providers, and improved Ollama normalization and preset passthrough.

### Documentation & Configuration
- MCP Client Docs: Added the implementation plan, operational guide, and README updates for the MCP client.

## [2.6.9] - 2026-05-30

### Core System Updates
- Audio & STT: Added Grok (xai) STT service.
- Adapter Management: Moved skill fields (`expose_as_skill`, `skill_name`, `skill_description`) under the `capabilities` block for all adapters (#192).
- Services: Refactored `auth_service`, `autocomplete_service`, `dynamic_adapter_manager`, and `chat_history_service` to reduce duplication and expand unit test coverage.

### Chat-app & UI Improvements
- orbitchat v3.8.7: Published latest release with modularized store logic and UI refinements.
- Sidebar: Added collapsible desktop sidebar with persisted state and improved toggle controls.
- Mobile UX: Integrated model picker into the mobile chat header and removed redundant model selection from agent cards.
- General UX: Improved conversation cards, delete dialogs, and settings interface; refined sidebar icon alignment.
- Charts: Optimized `ChartRenderer` by deduplicating separator detection and simplifying series building.

### Bug Fixes & Technical Improvements
- Autocomplete: Fixed skill autocomplete routing by passing the active skill as a query parameter to avoid 404 errors during multimodal sessions.
- File Uploads: Implemented graceful failure handling for image uploads, ensuring failed uploads are cleared from the state (#183).
- Code Hygiene: Split the monolithic `chatStore.ts` into focused modules (helpers, persistence, store) and deduplicated response handlers.

### Documentation & Configuration
- Documentation: Reorganized content structure and added new video demonstrations.

## [2.6.8] - 2026-05-26

### Core System Updates
- Document Generation: Introduced document generation skill and adapter supporting PDF, DOCX, and other formats.
- Video Generation: Added xAI (Grok) video generation provider with support for duration, resolution, and aspect ratio settings.
- Adapter Management: Fixed capability re-registration during adapter hot-reloads (#167); updated sample adapter configurations with new settings.
- Audit & Security: Hardened user ID resolution to ensure OAuth-authenticated requests retain proper user attribution in audit logs; updated admin audit UI for principal identity display.
- Error Handling: Improved resilience by handling malformed YAML configurations gracefully.

### Chat-app & UI Improvements
- orbitchat v3.8.6: Published latest release with various UI refinements and UX improvements.
- Document Previews: Integrated document generation previews (PDF, DOCX, XLSX) with lazy-loaded viewers and download support.
- Skills UI: Improved skill picker UI; routed skill autocomplete through configured adapters and cleared stale routing on adapter change.
- General UX: Improved model list background for dark mode; ensured footer visibility for agents and initial conversation states (#181).

### Bug Fixes & Technical Improvements
- Audio & STT: Resolved STT issues affecting audio transcription reliability.
- Capabilities: Fixed silent failure in capability registration during startup and re-registration on reload.
- Inference: Fixed inference stream to display the correct provider and model associated with the request (#189).

## [2.6.7] - 2026-05-08

### Core System Updates
- Image Generation: End-to-end support for image generation across multiple providers (OpenAI, Gemini/Imagen 4, Ollama, xAI); pipeline integration with image-specific generation steps and file-backed persistence in SQLite; integrated into Chat thread renderer
- Skills System: Skill discovery and invocation framework (slash-command based picker), persistence in composer, and runtime enrichment of image prompts with conversation/thread context
- Configuration: Added runtime model selection (`allowed_models`) per adapter for dynamic model overriding; new `image.yaml` for provider configuration
- Security & Hardening: Magika-based server-side file upload inspection; security patches for rate-limiting, audit-log IP validation, and middleware configuration; cleaned up duplicate logger outputs
- Refactoring: Extracted client-facing discovery endpoints into `discovery_routes.py`; centralized provider resolution logic in LLM inference
- Adapters: Eliminated duplicate code by refactoring inheritance patterns (IntentAdapter, HttpAdapter, ChromaQAAdapter, QADocumentAdapter, MultimodalAdapter).

### Chat-app & UI Improvements
- orbitchat v3.8.0: Major UI updates; rendering of generated images in chat threads; collapsible prompt captions for images; improved chart rendering with new types (radar, funnel, radialbar, horizontal bar); fixed UI regressions (dark mode backgrounds for charts/renderers, persona text field expansion, x-axis label overlaps)
- orbitchat 3.8.2: Published latest release with UI improvements.

### Bug Fixes & Technical Improvements
- Context Management: Resolved thread context loss by fixing session ID tracking; fixed history context issues during model switching
- Performance & Correctness: Fixed Elasticsearch logs example; updated customer order samples; invalidated persona caches on admin mutations
- Linting/Deps: Resolved ESLint errors; updated/fixed Gemini TTS model integration; fixed OpenAI GPT Image request parameters
- HTTPS: Hardened TLS configuration, fixed HSTS header logic, added validation for certificates and key files, and added support for passphrase-protected private keys.
- Hook Reliability: Fixed hook review issues across chat agent selection, autocomplete, skills, voice, and focus trap; improved transcript handling and cleanup.

### Documentation & Configuration
- README: Improved overall content quality and clarity.
- SQL Intent Generation: Improved code quality and fixed issues in SQL intent template generation scripts, including contact example.
- SQLite: Removed old SQLite classified data example.
- HTTPS: Documented new HTTPS config fields and startup validation behavior.


## [2.6.6] - 2026-04-19

### Core System Updates
- Composite adapter: Enabled composite adapter end-to-end, reorganized prompt examples, and added composite cross-adapter template hot reload so the admin reload flow rebuilds cross-adapter template embeddings and vector collections (with tests for the reload and disabled/no-op paths)
- Cross-adapter templates: Added cross-domain intent templates layered on top of individual adapters
- OpenAI Realtime voice: Added `openai_realtime` adapter (`open-ai-real-time-voice-chat`) bridging ORBIT's `/ws/voice` JSON protocol to OpenAI's Realtime WebSocket; registered in the adapter registry; added `clients/openai-realtime-voice` (Vite) for manual testing; routed voice WebSocket adapter selection through API-key resolution; loaded Realtime session instructions from the prompt service instead of static config; tightened VAD defaults to reduce false turns; added prompt/voice-turn debug logging
- Autocomplete service hardening: Sanitize and deduplicate `nl_examples`, clamp limits to config, single-flight cache population, prefilter fuzzy candidates by relevance instead of naive truncation; detached business-analytics adapter into its own file; added a NASA-principles-based coding agent
- Admin auditing: New audit module for admin events
- Default inference model: `openai` `gpt-5.4-mini`
- Utilities: New MongoDB↔SQLite sync script for API keys and personas

### Chat-app & UI Improvements
- orbitchat mobile: Single-row input layout (only attach + send visible); hide voice toggle, mic, and help buttons on mobile; shorten "Continue Discussion" to "Continue"; keep action buttons on one row; reposition feedback toast above thumbs; fix placeholder overflow with truncation; remove persistent hover background on selected feedback thumbs
- orbitchat autocomplete redesign: Move suggestions from a floating card above the input to full-width rows below; typed portion in muted gray, completion in bold; removed keyboard hint bar; mobile-friendly touch targets preserved
- orbitchat file upload: Redesigned drop zone (icon badge, horizontal layout, subtle hover transitions); animated progress rows with slim progress bar and percentage readout; modernized success/error/warning banners using app color tokens; 120s backend processing timeout to prevent files stuck in `processing`; propagated `error_message` through `FileAttachment`, `getFileInfo`, `listFiles`, `pollFileStatus`; failed files show red error state in file pills instead of an infinite spinner; progress entries cleaned up on failed/completed; skip confirmation dialog when dismissing failed file pills
- orbitchat SEO: YAML-driven SEO settings; generated `sitemap.xml` and `robots.txt` from config; per-agent metadata/canonical handling; render backend agent notes on agent landing pages for indexing
- Admin panel — Adapter tab: Dedicated adapter management; removed adapter controls from Ops; searchable/paginated tables replacing long vertical scroll on overview
- Admin panel — API keys / personas: List-level + Create actions hide the create forms; detail views stay read-only until explicit edit; persona edits apply without full reload; persona renames propagate to associated API-key metadata; markdown notes render in API key details; clipboard icon on API-key field; updated API-key/password mask toggle icon; refresh API-key adapter options after adapter creation; live character counters with notes/persona limits raised to 2000 characters (persona later raised to 10000); clearer stale-validation handling and password-rules guidance
- Admin panel — general: New audit view; bulk delete across users / API keys / personas; pagination for long lists; user management polish

### Bug Fixes & Technical Improvements
- Adapter toggle now applies immediately: The admin toggle endpoint (`PATCH /admin/adapters/config/entry/{name}/toggle`) wrote `enabled: true/false` to YAML but never notified `DynamicAdapterManager`, so disabled adapters remained usable from the client until a manual "Reload Adapter" click; the handler now calls `reload_adapters_config(config_path)` and `adapter_manager.reload_adapters(new_config, adapter_name)` after the write, reusing the single-adapter reload path (evicts the cached instance and removes the entry from `AdapterConfigManager` on disable; preloads on enable); response includes `reload_summary` / `reload_error` so the UI surfaces runtime-sync failures instead of claiming silent success (Fix #127)
- Provider error sanitization: Raw provider SDK exceptions (e.g. OpenAI `Error code: 401 - Your IP is not authorized...`) were being streamed back to clients as response chunks, leaking account-, network-, and policy-level detail; errors are now wrapped in a client-safe `ProviderServiceError`, streaming paths that previously yielded raw strings are sanitized, and provider base classes raise instead of yielding error chunks
- Config hygiene: Removed unused `embedding_provider` field from datasource entries in `config/datasources.yaml` (chroma, qdrant, milvus, pinecone); deleted the orphan `resolve_datasource_embedding_provider()` in `server/config/resolver.py`; simplified `IntentSQLRetriever._initialize_embedding_client` to always resolve via the global `embedding.provider` (the datasource-level override was never reachable in production code paths)
- Audit log decompression: Fixed SQLite and MongoDB audit read paths incorrectly attempting to decompress plain-text `query` values whenever `response_compressed` was set; only `response` is compressed by the serializer, so the old logic generated noisy `Incorrect padding` warnings and risked inconsistent query reads; added regression tests to lock the contract for both backends
- Refactor: Moved `nh3` and markdown handling to the default profile

## [2.6.5] - 2026-04-06

### Core System Updates
- PostgreSQL: Migrated from `psycopg2-binary` to `psycopg[binary,pool]` 3.3.3 across datasources, retrievers, vector stores, and examples (`ConnectionPool`, `dict_row`, `row_factory`); isolated the postgres sample adapter into its own module; fixed customer-order SQL templates and sql-intent parsing; added customer-orders sample data utilities
- MCP: Replaced unmaintained `fastapi-mcp` with `fastmcp` (`FastMCP.from_fastapi()` + mount); `/mcp` path and Streamable HTTP transport unchanged
- Intent debugging: `POST /admin/adapters/{adapter_name}/test-query` and `server/tools/test_template_query.py` to exercise intent templates (scores, reranking, parameter trace, rendered SQL, raw results); `--verbose` for vector health, template inventory, and domain config
- Admin: Bearer-token helper script for multi-platform admin auth
- Examples: Removed hosted API sample; expanded math persona example; sandbox sample use-case table and content refresh

### Chat-app & UI Improvements
- Config: Single-adapter (`agentMode`) — fixed adapter bypasses agent selection, slug routing, and “Change Agent”; empty-state title shows adapter name immediately (including after clearing conversations)
- Sandbox docs: Sample links open in a new tab
- Chat UX: Agent search and thread follow-up polish (Continue Discussion, filtered search centering and keyboard use, empty states and inputs)
- Voice: Lower time-to-first-audio (sentence batch size 3→1); streaming TTS path for OpenAI, ElevenLabs, and vLLM (with tests and gpt-4o-mini-tts instructions handling)

### Bug Fixes & Technical Improvements
- Install & files: Dependency resolution and upgrades (e.g. environs/langchain, PyTorch/torchvision for Docling, Intel macOS torch constraints); file pipeline falls through to the next processor when Docling fails so MarkItDown/native can still handle uploads
- Utilities: Template/query tooling — optional `template-id` to pick queries from a specific template entry

### Documentation & Configuration
- Docs and live-sample datasource column tweaks

## [2.6.4] - 2026-03-26

### Core System Updates
- Admin: Adapters tab with searchable list, per-adapter Ace YAML editor, enable/disable toggles, and read/write/list endpoints aligned with reload-adapters and reload-templates
- Chat feedback: Thumbs up/down wired to feedback API and database with idempotent create/remove/switch on main replies and thread replies; responses always return `assistant_message_id` for feedback
- Config: `adapters[].inputPlaceholder` from `orbitchat.yaml` through runtime metadata to `MessageInput`, with precedence so multimodal/file-upload adapters can override the generic placeholder

### Chat-app & UI Improvements
- orbitchat v3.6.1: Input-first empty state (centered input, adapter display name, adapter notes in help modal); transparent mobile header; `getAdapterDisplayName()` helper; chat feedback buttons enabled
- Admin login: Simplified copy and layout (centered sign-in; removed kicker and long feature blurb)
- Minor UX: More space for agent notes

### Bug Fixes & Technical Improvements
- Vector store score consistency: Fixed similarity score formulas across all vector store backends so `confidence_threshold` behaves identically regardless of backend — ChromaDB used `1 - d/2` instead of `1 - d` (inflating scores ~15-25%), FAISS applied a cosine formula to L2 distances, and Milvus returned raw L2 distances as scores; all stores now return true cosine similarity in [0, 1]
- Per-example template embedding: Replaced single-blob embedding strategy (all nl_examples concatenated into one vector per template) with per-example indexing — each `nl_example` gets its own vector with lightweight context (description + primary entity), widening the score spread from ~0.55-0.67 to ~0.20-0.95+, eliminating both false positives on short queries and missed exact matches at reasonable thresholds
- Template search dedup: `_find_best_templates` now strips `::exN` vector ID suffixes and deduplicates by base template, keeping the highest-scoring example per template
- Template rescue fix: `_rescue_by_nl_example` now always runs even when vector search returns zero results, preventing missed exact nl_example matches when threshold filters everything
- Test coverage: Added 27 unit tests for score conversion formulas (Chroma, FAISS, Milvus, Weaviate cross-consistency), per-example embedding text generation, and deduplication logic
- Language detection: Pipeline identification, multilingual intent domain parameters, and embedding client close behavior
- Database cleanup script: Extended to additional tables
- Composite retriever: The composite retriever silently dropped all template matches from child adapters using per-example indexing.
- Fix English detection for ASCII search queries: add an English query heuristic for short ASCII noun-phrase searches.
- Core consistency fix: ChromaDB, FAISS, and Milvus vector stores returned inflated or incorrect similarity scores, causing confidence_threshold to behave differently depending on the backend
- Fix embedding client closed detection in composite retriever: apply the same fix from 2.6.3 so session-based providers (Voyage, OpenRouter) no longer trigger unnecessary reinitialization on every query

## [2.6.3] - 2026-03-19

### Core System Updates
- Admin: Search filters for API keys and personas, persona creation in right panel, editable API key metadata, notes length 1000 characters
- Vision: Added `ollama_cloud` vision provider (qwen3.5) with config, service, and registry integration
- Retriever lifecycle: Fixed premature close of shared embedding services (avoids stale clients and unnecessary reinitialization)

### Chat-app & UI Improvements
- orbitchat v3.5.6: Sidebar UX (time-grouped conversations, markdown previews, keyboard navigation, ARIA, search feedback, auto-scroll, filtering); layout width 48rem→64rem; consolidated thread/actions row; scrollable table containers; minor theme/styling polish
- Charts: Premium ChartRenderer (custom tooltips, click-to-toggle legend, SVG gradients, animations, donut pie, skeleton/error states, ARIA); cross-model rendering fixes (series `dataKey`→`key`, xKey reconciliation, multi-line JSON); Anthropic system messages via top-level `system`; model-agnostic chart instructions and test prompt updates

### Bug Fixes & Technical Improvements
- Embedding client: Fixed closed detection in SQL/HTTP intent retriever bases so session-based providers (Voyage, OpenRouter) no longer trigger unnecessary reinitialization; check session/session_manager before client
- Intent SQL: Fixed year-like template parameter extraction (integer fallback) so explicit years bind correctly; regression test for domain extraction (e.g. Edmonton weekend vs weekday path)
- Language detection: Fixed French queries being overridden to English by ASCII bias heuristic — expanded French phrase/word patterns, hardened German word patterns to avoid false positives on English text, widened `NON_ENGLISH_DIACRITICS_PATTERN`, required min 2 pattern matches for ambiguous languages (de/nl/no/da/fi/id), and guarded both ASCII bias paths against non-English Latin text
- Language instruction builder: Fixed `min_confidence` default mismatch (0.8→0.7) with detection config; trusted ensemble/pattern detection methods at confidence ≥ 0.5; stopped overriding non-English `threshold_fallback` results to English
- Language detection fallback: When ensemble votes favor a non-English language but confidence/margin is below threshold, fallback now returns the best-voted language instead of hardcoded English when Latin word patterns confirm non-English text
- Intent template matching: Added nl_example rescue pass in `_find_best_templates` — scans all templates for close Jaccard matches missed by the top-k vector search, preventing wrong-template selection when embeddings are tightly clustered
- Parameter extraction: Fixed multilingual year parameter extraction — `_extract_year_parameter` now recognizes year-related parameter names in 13 languages (fr, es, pt, de, it, nl, pl/cs, ru, sv/no/da, fi, tr, hu) so explicit years like "en 2023" bind correctly instead of falling back to the template default

### API & Client Updates
- orbitchat v3.5.6: Published NPM package

### Documentation & Configuration
- Removed outdated roadmap (items largely implemented)

## [2.6.2] - 2026-03-17

### Core System Updates
- Admin: Added Settings tab with YAML config editor (view/edit config).yaml in browser via Ace Editor, GET/PUT /admin/config with validation.

### Bug Fixes & Technical Improvements
- Chat history service: Fixed warning text in history, metrics count query, bulk cleanup, cascade delete, tokenization/backfill/SQLite fixes, token budget for all providers, token usage API

## [2.6.1] - 2026-03-15

### Core System Updates
- Admin & Operations: Added a server-rendered `/admin` panel for user management, API key CRUD with quota controls, prompt/persona management, and server operations; merged the monitoring dashboard into the admin Overview and moved related auth/export routes under `/admin/*`
- Node API: Expanded `clients/node-api` to mirror ORBIT server endpoints, including auth, admin, quota, prompt, reload, shutdown, health, voice, dashboard helpers, WebSocket URL helpers, and `deleteAllFiles()`
- Utilities: Restored DuckDB CSV utilities and added vLLM helper scripts
- Agents: Added an implementation review agent

### Chat-app & UI Improvements
- orbitchat v3.5.4: Published new NPM releases including the admin/chat improvements from this cycle
- Chat UX: Refined desktop chat layout, agent cards, agent search, empty-state presentation, streaming cursor behavior, and thread reply scrolling/height handling
- Drafts & Attachments: Fixed file-backed draft conversations so file-only drafts stay visible/selectable, preserve agent state, avoid attachment bleed between chats, and keep send disabled until a message is entered
- Identity & Conversations: Propagated stable user identity across Orbitchat requests and fixed thread clearing to remove child reply history as well as thread metadata
- Admin UX: Improved admin panel record selection, confirmation flows, key/prompt association workflows, account management, and sanitized markdown preview for prompt editing

### Bug Fixes & Technical Improvements
- Client Reliability & Security: Fixed cross-conversation streaming/regenerate bugs, debounced local storage persistence, tightened upload validation and batch upload polling, fixed stale voice/autocomplete/input state bugs, and addressed XSS, command injection, and prototype-pollution issues in client/CLI code
- Data Sources & Shutdown: Made datasource initialization async-safe, disabled unsafe SQLite pooling, avoided premature pooled connection reservation, and fixed restart/shutdown operation issues
- SQL & Services: Fixed SQL template parameter mismatches and several inference/service bugs involving timing, memory leaks, and dead code cleanup
- Admin Hardening: Moved API key management off raw key URLs to record IDs with compatibility fallback, added request timeouts/log polling guards, tightened CSP, bounded chat history access, and aligned configs/templates with the new admin structure

### API & Client Updates
- orbitchat v3.5.0-v3.5.4: Published updated packages during this release cycle

### Documentation & Configuration
- Cookbook: Added cookbook documentation, landing page, and an OpenClaw integration recipe
- Config: Updated default settings, adapter model defaults, Docker instructions, and synced install/docker config templates to the latest structure

## [2.6.0] - 2026-03-08

### Core System Updates
- Database & Scalability: Added database connection pooling, Redis resilience, and scalability fixes across PostgreSQL, MySQL, SQL Server, and Oracle; added DB scalability agent; fixed non-thread-safe SimpleConnectionPool, SQL injection in QA retriever ORDER BY, N+1 query pattern, and Redis permanent-disable-on-error behavior
- Query Burst Cache: Added short-TTL (30s) query result caching at PipelineChatService level to absorb repeated identical requests (Redis primary with in-memory fallback); cache key from message, adapter, thread_id, file_ids, prompt_id
- Server Shutdown: Fixed graceful shutdown hanging due to event loop deadlock; reordered shutdown (services first, thread pools last), thread pool shutdown in run_in_executor with timeout fallback
- Startup & Config: Added startup script injection (startupScripts runtime config); configurable Express trust proxy via orbitchat.yaml for reverse-proxy/rate-limit deployments
- CSV Pipeline: Added auto-split support for large CSVs in csv_to_duckdb pipeline (e.g. 450MB+), with --auto-split and --split-size CLI flags and per-chunk progress
- Dependencies: Replaced deprecated google-generativeai (Gemini) library; updated dependency versions and Qdrant client
- Retrievers: Fixed 18 bugs in server/retrievers including SQL injection via unvalidated collection_name, case-sensitive filter bypasses, redundant re-initialization, stale domain components, greedy JSON extraction, error message leakage, HTTP client resource leak, race condition in embedding client re-init, unbounded rerank cache growth, template/parameter handling, and unit test mocking
- Pipeline: Fixed 11 pipeline bugs (context.message guards, pipeline metrics on early returns, step identification, refusal_message in response_validation, truncation_info, metadata=None in document_reranking, sync wrapper run_coroutine_threadsafe, Optional types, metrics export)
- File Adapter: Fixed 20 failing file-adapter tests (metadata store idempotent delete/update, SQLite migration for embedding_provider/embedding_dimensions and file_id→id rename, MarkItDown text/csv and application/json, query endpoint adapter-specific config)
- Other Fixes: Fixed JSON TOON conversion for object serialization; fixed unit tests across adapters, admin integration, and sound service

### Chat-app & UI Improvements
- orbitchat v3.4.0: NPM releases with merged markdown-renderer, improved markdown/mermaid rendering, and regression test prompts
- Thread UX: Improved thread discoverability with inline "Follow up" button, placeholder "Start a new topic...", and dismissible banner; polish header links (new tab, rel noopener), accessibility (focus ring on logo), and logo size config docs
- Desktop: Redesigned initial chat interface; centered conversation layout at max-w-4xl; iMessage-style right-aligned blue chat bubbles for user messages; configurable header logo dimensions and application.name as markdown with emoji support; application.favicon override with bundled fallback
- Mobile: Fix viewport (h-dvh), TTS on mobile (AudioContext on user gesture, Opus MIME probing for iOS Safari), multi-tone sound effects; display cards in two columns; input autofocus, thread scrolling, Settings Dialog and reset flow; various mobile input and UX fixes
- Tables & Scrolling: Fix content and table horizontal scrolling (including reply threads); remove static horizontal scroll bar in thread tables
- Adapters: fix(adapters) enforce yaml+env pairing for visible/active agents (id vs name, VITE_ADAPTER_KEYS); v3.2.5 decouple display name from API key mapping (required id field)
- Autocomplete: fix(chat) suppress autocomplete for unsupported adapters (capability flag or 404/405/501); only show suggestions panel when suggestions exist
- Theme: Improve header/footer light theme (pure white default), header logo link to home, dark theme preserved; change default OpenAI voice to nova

### Bug Fixes & Technical Improvements
- CLI: fix(cli) reject unknown command-line options with error and help text
- Config: Removed brandName header setting; logo-only branding; clarified logoHeight/logoWidth docs
- Refactor: Major refactoring merging markdown components into orbitchat and removing markdown-renderer sub-project; removed directory/folder cleanups

### API & Client Updates
- orbitchat v3.4.0: Published NPM versions with UI, markdown, and config improvements

### Documentation & Configuration
- README: Revamp for pragmatic onboarding and MCP support (curl quick-start, stable release install, tutorials/technical articles/case studies); docs(readme) optimize for enterprise positioning (demo video, trust badges, 60s quickstart, Schmitech as official ORBIT enterprise provider)
- Content: Update intro wording, demo video link, and minor wording/content updates; config changes for adapters and voice default

## [2.5.0] - 2026-02-20

### Core System Updates
- PersonaPlex Adapter: Added NVIDIA PersonaPlex speech-to-speech adapter with full-duplex voice streaming, WebSocket proxy, Opus codec support, and interrupt (barge-in) support
- Real-Time Voice: Added real-time-voice-chat support with prompt and API-key wiring and orbitchat adapter entry
- Math Teacher Adapter: Added multimodal adapter for high-school quadratic functions tutoring
- Athena SQL Intent Retriever: Added semantic SQL intent retriever for AWS Athena with documentation updates
- Context LLM Efficiency: Optimized inference pipeline with structured context formatting, `<context>` tags, context_max_tokens trimming, TableRenderer (pipe, markdown_table, toon, csv), and capability-driven document_reranking
- Cohere Inference: Switched to OpenAI-compatible API (api.cohere.ai/compatibility/v1) replacing native SDK
- Transformers Local Inference: Added HuggingFace local inference provider via AutoModelForCausalLM with token-level streaming, CUDA/MPS/CPU detection, and device_map support
- Firecrawl Scraper: Updated to support firecrawl-py v4.x SDK (scrape_url → v1.scrape_url, normalized params)
- Audit Strategies: Fixed abstract close implementation for SQLite and MongoDB audit strategies; Fix #146 conversation thread compression in audit logs
- Redis: Fixed stale Lua script references after reconnection in QuotaService and RateLimitMiddleware (re-register on client change)
- Ruff Lint: Resolved ruff lint across server, bin, clients, examples, and utils (E722, F401, F841, E402, etc.)
- OpenRouter Embedding: Fixed OpenRouter embedding service using AsyncOpenAI client and dimensions parameter
- HuggingFace: Fixed HuggingFace inference service for unified framework and huggingface_hub 0.36.0; fixed deprecated torch_dtype parameter
- clear_chat_history: Added -d/--db option and improved docstring for orbit.db path
- PersonaPlex: Fixed SSL handling for wss://, timeout with large prompts (handshake_timeout), prompt_service integration; disabled unsupported interrupts for remote servers; removed knowledge injection capability

### Chat-app & UI Improvements
- React 19: Upgraded to React 19 with lucide-react compatibility, useRef types, and flexible peerDependencies (^18 || ^19); chat widget React/UMD compatibility fixes
- Thread UX: Smooth thread UX with improved scrolling, tables, and composer design; fixed reply scroll jitter, markdown table layout, thread composer visuals and send button styling
- Chat UX: Polished chat UX and decoupled voice I/O (VITE_ENABLE_AUDIO_OUTPUT vs VITE_ENABLE_AUDIO_INPUT); refined autocomplete suggestion menu, message avatars and bubble styling; configurable silence timeout and auto-send on silence
- Autocomplete: Stabilized autocomplete (stale-response protection, focus trapping, keyboard UX, live-region announcements); fixed flickering and copy toast design
- Accessibility: Enhanced accessibility and interaction UX (aria-labels, role="button" sidebar, role="alert" errors, prefers-reduced-motion); fixed nested button hydration in Sidebar
- Thread Reply: Replaced follow-up CTA with inline Reply-in-thread action; help tooltip and placeholder "Ask another question..." for new topics
- Dark/Light: Added dark/light theme toggle; externalized settings and about message
- Message Layout: Fixed user avatar cut off at top; improved table horizontal scrolling and delete conversation styles/dialogs
- orbitchat: Bundled local markdown-renderer (path aliases, lazy-load Mermaid/Chart/Music/SVG); removed enableApiMiddleware toggle (proxy-only architecture, removed @schmitech/chatbot-api); configurable header, footer, Auth0 integration, guest limitations
- Mobile: New ORBIT Mobile project with thread UX parity, conversation list polish, dark/light toggling, table horizontal scroll, swipe-to-delete, adapter info hydration; enabled audio; improved delete dialogs and empty-state UX
- Theming: Removed theming app (moved to own repo); disabled widget section

### Bug Fixes & Technical Improvements
- Streaming: Fixed cancel streaming signal handling when client sends cancel; fixed spaces and batching in streaming
- PersonaPlex: Fixed timeout with large text prompts (handshake 60s, "initializing" status); fixed SSL context for wss://
- API Refactor: Centralized client request/error handling and modernize test/integration tooling (API v2.2.0)

### API & Client Updates
- orbitchat v3.1.1 / v3.1.0: Published NPM versions with proxy-only architecture, local markdown-renderer, header/footer and Auth0 config, daemon start script (wrap sh in npm package)
- orbitchat v2.14.1: Earlier release in cycle
- Node API v2.2.0: Upgraded with centralized error handling and autocomplete/thread fixes
- Chat Widget: React 19 UMD/theme alignment; web widget project removed

### Documentation & Configuration
- README and docs: Logo updates, curl example, support URL (orbitinfra), explore-the-sandbox simplification, chunking and retriever (Athena) documentation
- PersonaPlex: README and adapter documentation; PersonaPlexKnowledgeService removed (static knowledge injection removed)
- Docker/Setup: New daemon start script for Orbitchat; HF config updates (gemini vision, redis default off)
- Examples: PersonaPlex grounded agent examples; classified data SQL example fix; removed demo project
- AWS: Documented AWS GW Orbit Integration and Lambda authorizer

## [2.4.0] - 2026-01-23

### Core System Updates
- Intent Agent Retriever: Added IntentAgentRetriever with function calling capabilities for complex task execution
- FastAPI Optimizations: Implemented ORJSONResponse for improved API performance and serialization speed
- GPU Auto-Detection: Added automatic GPU detection and included SmolLM2 model support
- Audit & Logging: Separated audit and logging Elasticsearch indices for better data organization

### Bug Fixes & Technical Improvements
- Ollama Streaming: Fixed streaming timeout issues and added SmolLM2 GPU preset
- Vector Store Fallback: Fixed vector store fallback logic when ChromaDB is disabled
- Gemini Provider: Fixed streaming errors in Gemini integration
- Torch XPU: Fixed compatibility issues with torch.xpu backend
- Intent Agent: Fixed parameter extraction bugs and added tool validation logic
- Test Suite: Fixed CLI integration and Redis integration tests

### Documentation & Configuration
- README Revamp: Redesigned README for better readability and scannable onboarding
- Docker Profiles: Added minimal configuration profile for Docker deployments
- Documentation Updates: Updated contact links, support information, and sandbox references
- Docker Scripts: Updated and improved Docker deployment scripts

## [2.3.0] - 2026-01-14

### Core System Updates
- Composite Intent Retriever: New CompositeIntentRetriever for multi-source query routing with parallel template search, shared embedding client, and best-match routing based on similarity scores
- Multi-Stage Template Selection: Extended composite retriever with LLM reranking and string similarity stages for improved template matching accuracy
- Template Hot-Reload: Added CLI command and API endpoint to reload intent templates without server restart (Issue #126)
- OpenAI-Compatible Endpoint: Exposed /v1/chat/completions endpoint enabling official OpenAI SDK clients to work against ORBIT (Issue #57)
- TensorRT-LLM Provider: Added NVIDIA TensorRT-LLM as new inference provider with dual-mode support (direct and API)
- OpenRouter SDK: Added native OpenRouter SDK support for inference and embeddings, replacing OpenAI-compatible client
- Autocomplete Suggestions: Implemented query autocomplete system extracting suggestions from intent template nl_examples with fuzzy matching
- Rate Limiting: Added Redis-backed rate limiting middleware with IP spoofing protection, atomic Lua scripts, and configurable trusted proxies
- Throttling Quotas: Added per-API-key quotas with progressive delays complementing existing rate limiting
- Audit Trail Storage: Added multi-backend audit trail storage (SQLite, MongoDB, Elasticsearch) with optional gzip compression (Issue #130)
- Clock Service Improvements: Added timezone validation, caching, per-adapter time_format override, and health check methods
- Redis Cache Clearing: Added comprehensive cache clearing on startup to prevent orphaned data
- Circuit Breaker Fix: Added thread safety and max size caps to prevent memory leaks

### Chat-app & UI Improvements
- Agent Selection Cards: Replaced dropdown-based agent selector with full-screen card list for better discoverability
- Sidebar Controls: Moved adapter/config controls into sidebar keeping chat header focused on conversations
- Stop Streaming: Implemented server-side stream cancellation with stop button in chat UI
- Autocomplete UI: Added 300ms debounced autocomplete dropdown with keyboard navigation in message input
- Thread Discoverability: Replaced minimal start-thread button with descriptive callout card and rotating example prompts
- Application Name Config: Added configurable application name via VITE_APPLICATION_NAME for browser tab title
- Agent Routing: Added shareable agent URLs with slug-based deep links
- Welcome Heading: Added runtime welcome heading with mode-aware placement
- GitHub Stats Badge: Added GitHub CTA in chat header
- Improved Limits UX: Better handling for threads, messages, and uploads with in-context warnings
- Mobile UX: Keep focus after autocomplete selection, centered message input caret with placeholder

### Bug Fixes & Technical Improvements
- Streaming Fixes: Fixed real-time streaming by skipping LLM step by name, added 50ms batching buffer, preserved spaces in content
- Scrolling Fixes: Fixed scrolling during streaming and in thread conversations
- Threading Fixes: Added supports_threading capability, fixed confidence checks for valid retrieval results, fixed button showing for "no results"
- ChromaDB Cache: Fixed stale collection cache causing search failures with cache validation
- Duplicate Initialization: Fixed duplicate service initialization in thread/database services
- Redis Lua Scripts: Fixed register_script() usage for redis-py 7.x compatibility
- Qdrant Fixes: Fixed clear_collection FilterSelector validation error, added Qdrant Cloud URL-based connection support
- OpenRouter Fixes: Strip model artifacts from responses, add SQL file support
- Ollama Cloud: Fixed response handling and increased context window to 32K
- Embedding Validation: Fixed false-positive warnings for Ollama-based retrievers
- Vector Dimension Mismatch: Optimized handling with pre-compiled regex patterns
- Module Import Fix: Fixed ModuleNotFoundError when running bin/orbit.py directly
- Python Client: Fixed streaming with httpx and direct stdout for real-time output

### API & Client Updates
- orbitchat v2.10.2: Published new NPM package versions (v2.4.0 through v2.10.2) with UI improvements and bug fixes
- Node API v2.1.6: Updated with autocomplete support and various fixes
- Python Client v1.1.6: New version with markdown rendering in responses and aligned slash completions
- Chat Widget v0.6.1: New versions with conversation deletion, markdown alignment, and theme improvements

### Security Improvements
- API Path Security: Replaced /api/proxy/ paths with /api/ to hide proxy architecture
- API Key Masking: Mask API keys in audit logs and chat history storage
- Moderation Messages: Fixed client error handling to display moderation messages properly
- LLM Guard Removal: Removed deprecated LLM Guard service, consolidated to Moderator-only content moderation

### Documentation & Configuration
- Test Organization: Reorganized 60+ test files into logical category folders (Issue #64)
- Docker Improvements: Added orbitchat web app to basic Docker image, enabled API middleware mode
- Setup Script: Added flexible multi-profile syntax, --torch-backend option, and uv support
- Qdrant Scripts: Added cloud support and update mode for collection scripts
- DuckDB Utils: Added CSV-to-DuckDB utilities and template testing scripts
- TTS Sanitization: Added content sanitization to skip tables, charts, and code blocks before TTS generation

## [2.2.0] - 2025-12-12

### Core System Updates
- vLLM Dual-Mode Support: Added direct mode to vLLM inference service allowing in-process model loading with GPU, similar to llama_cpp and bitnet providers
- Audio Config Split: Split sound.yaml into separate tts.yaml and stt.yaml with independent provider configs, updated adapters to use stt_provider/tts_provider
- Ollama Improvements: Added configurable adapter_preload_timeout (default 120s), improved warm-up with keep_alive and skip-if-loaded optimization, added ollama_remote for self-hosted servers
- Language Detection: Skip Redis calls when stickiness is disabled, fixed confidence calculation and metadata exposure bugs
- Jinja2 Templates: Converted intent templates to Jinja2 format with corresponding unit tests (Issue #69)
- Qdrant Cloud: Added URL-based connection support with auto-index creation for payload fields
- File Processing: Added MarkItDown as alternative processor, added full data mode for CSV/JSON with configurable thresholds for exact lookups
- Adapter Config Fix: Fixed adapter config not updating after reload in chat service (Issue #92)
- Maintenance Mode: Added runtime flag and UI for out-of-service messaging

### Chat-app & UI Improvements
- Mobile UI Enhancements: Added iOS/Android PWA meta tags, improved touch interactions, redesigned MessageInput with stacked layout, added larger touch targets (44px)
- Dark Mode Fixes: Fixed desktop chat dark background inconsistencies, aligned chat layout with sidebar
- Adapter Notes: Sync markdown styling with theme, fix notes not loading on startup in middleware proxy mode
- Middleware Proxy: Auto-select first adapter on startup, replace adapters.yaml with environment variable configuration
- Thread Improvements: Fixed markdown rendering in conversation threads

### Bug Fixes & Technical Improvements
- Middleware Proxy Security: Removed API keys and URLs from /api/adapters response, fixed undefined variable errors
- Startup Fixes: Resolved startup errors, reduced duplicate logging, dynamically load providers from inference.yaml
- CLI Fixes: Fixed arguments not overriding build-time env vars in orbitchat, fixed MaxListenersExceededWarning
- Template Rendering: Fixed undefined variables in Jinja2 filters, fixed HTTP Retriever and GraphQL templates after migration
- MongoDB: Fixed insertion error for documents containing ObjectApiResponse, deduplicate query results
- File Cleanup: Fixed orphan files remaining after clearing conversations in middleware mode
- Script Fixes: Fixed bash compatibility issues on Mac

### API & Client Updates
- orbitchat v2.3.9: Published new NPM package versions (v2.2.5 through v2.3.9) with UI improvements and bug fixes
- API Middleware: Fixed integration for threads, files, and new conversations

### Documentation & Configuration
- AWS Deployment: Added ALB deployment guide with WAF configuration, Dockerfile and docker-compose for containerized deployment
- Dependencies: Updated Ollama to 0.6.1, moved Ollama to default profile, updated tarball script with pre-configured db
- Examples: Added Alberta Shelter Occupancy Adapter, replaced Contact with HR template examples
- Installation: Reordered options with latest release as recommended method

## [2.1.1] - 2025-11-27

### Core System Updates
- GraphQL Intent Adapter: Added new GraphQL intent adapter with examples
- File Metadata Consolidation: Consolidated file metadata storage into main backend database, removed separate files.db, updated FileMetadataStore to use DatabaseService interface
- Chat History Cleanup: Implemented automatic cleanup for chat history messages exceeding token budget (deletes old messages when session exceeds 120% of token budget)
- Elasticsearch Log Templates: Enhanced log templates with 16 new query templates (endpoint analysis, user activity, request tracing, order/job events, service health), expanded domain vocabulary, and correlated request traces
- Default Model Updates: Changed default model to granite4:1b for ollama and llama_cpp providers
- Dependencies: Updated various packages to latest versions

### Chat-app & UI Improvements
- Thread Replies: Fixed thread replies display and focus management (show user questions, prevent main input from stealing focus, refocus thread input after sending)
- UI Styling: Polished UI styling with expanded sidebar card spacing, aligned actions with titles, centered conversation header row
- Thread Panel Theme: Unified thread panel theme to match main chat palette with scoped styling
- Configure API Button: Fixed enter key not working issue, renamed button label to 'Update'

### Bug Fixes & Technical Improvements
- ThreadDatasetService: Implemented singleton pattern to prevent duplicate initialization and reduce resource usage
- File Processing: Added fallback processors for PPTX/XLSX/VTT formats to eliminate docling dependency, fixed ChromaDB intermittent "Collection does not exist" race condition
- Cohere Services: Fixed Cohere v2 API support with AsyncClientV2 initialization, added vision service support, maintained backward compatibility with v1 API
- Voice Streaming: Fixed realtime voice streaming stability by wrapping raw PCM chunks in WAV containers before Whisper STT
- Logging Refactoring: Standardized logging across codebase by replacing self.logger.* calls with module-level logger.* calls
- Whisper Logger: Fixed logger definition moved from module docstring to module level
- CLI Restart: Fixed restart command when server uses non-default port (removed hardcoded port 3000)
- Elasticsearch Templates: Fixed JSON parsing error in search_slow_requests template by removing unsupported {% set %} statements
- Qdrant Integration: Completed Qdrant integration with v1.16 API compatibility, fixed file deletion cleanup
- File Attachments: Fixed retry action to send file attachments along with questions, fixed attachment IDs not being sent
- Unit Tests: Fixed various unit test errors

### API & Client Updates
- orbitchat v2.1.7: Published new NPM package versions with UI improvements and bug fixes

### Other Changes
- Firecrawl Templates: Added helper scripts to generate firecrawl intent templates
- GGUF Models: Updated gguf models config with granite4-1b
- Logging Verbosity: Reduced info verbosity by setting config yaml loading to debug level
- Documentation: Updated conversation_history.md with new architecture, updated SECURITY.md

## [2.1.0] - 2025-11-22

### Core System Updates
- Conversation Threading: Implemented conversation threading support enabling follow-up questions on retrieved datasets without re-querying the database
- Audio Services: Added global audio service gating with sound.enabled flag, new TTS providers (CoquiTTS, Gemini Audio Service, vLLM TTS)
- Authentication: Authentication now enabled by default, removed auth.enabled setting
- Adapter Refactoring: Split adapters.yaml into separate files, refactored DynamicAdapterManager (57% code reduction, 121 unit tests)
- Configuration: Configured install/default-config as default, only enable simple-chat adapters by default

### Chat-app & UI Improvements
- Threaded Replies UI: Implemented Slack-style nested thread panels with inline composers
- Mobile Layout: Added slide-in sidebar drawer and responsive mobile controls
- Audio/Upload UI: Added enableAudioOutput flag with UI gating for mic/voice buttons and file upload controls
- Sidebar & Input: Improved sidebar metadata, centered input field, moved voice toggle inline, updated MarkdownRenderer to v0.4.2

### Bug Fixes & Technical Improvements
- Thread Dataset Deletion: Fixed cascade deletion bug when Redis storage enabled
- MongoDB Fixes: Resolved ObjectId JSON serialization errors and datetime deprecation warnings, fixed template rendering for arrays/dicts
- Audio Providers: Fixed issues with Eleven Labs, Whisper adapter, and TTS voice handling
- Security: Fixed critical CORS misconfiguration and implemented security headers middleware
- SQL & Database: Fixed SQL template parametrization for DuckDB/Postgres, added missing token_count field to SQLite schema
- HTTP Intent: Fixed URL parameter substitution causing 404 errors
- Logging: Replaced verbose config checks with Python standard logging levels

### API & Client Updates
- Node API 2.1.0: Published new NPM package version
- orbitchat v2.1.2: Published with UI improvements and bug fixes
- MarkdownRenderer: Updated to v0.4.2

### Audio & Voice Features
- Sound Adapter: Added new TTS/STT capabilities with real-time audio streaming
- Voice Recognition: Improved voice recognition with auto-send after silence, fixed voice input hijacking text input
- Audio Optimization: Optimized audio processing for NVIDIA GPU/CUDA hardware

### Conversation & Threading
- Thread Implementation: Added Redis storage for thread datasets with cascade cleanup
- History Optimization: Implemented intelligent fetch limits reducing database queries by 98%

### CLI & Tools
- CLI Redesign: Full refactoring of ORBIT admin CLI, renamed flags to --enable-upload / --enable-feedback

### Other Changes
- File Upload: Conversation uploads scoped per chat, titles capped at 100 characters, added paste screenshots support
- Dashboard: Improved dashboard with basic authentication enabled
- Documentation: Updated conversation history docs, added sample API keys script

## [2.0.2] - 2025-11-11

### Chat-app & Adapter API Updates
- Adapter File Support Flag: Added flag to indicate whether an adapter supports file uploads, enabling/disabling upload functionality in chat-app accordingly
- Adapter Info UI: Added new adapter info fields in chat-app UI showing support status and file capabilities
- orbitchat 1.0.2: Published new version to npm with latest UI and adapter info features
- Ollama Vision Service: Added new vision service for ollama vision models

## [2.0.1] - 2025-11-10

### Core System Updates
- Sentence Transformers Embedding: Added new embedding service using the sentence transformer package with Hugging Face
- Chunking Strategy Settings: Added new chunking strategy settings for files in config.yaml
- Config Updates: Updated adapters.yaml to reflect new chunking settings for file-based adapters, changed default Anthropic model in inference.yaml
- Remove Intent Caching Plan: Removed intent caching plan from codebase

### Bug Fixes & Technical Improvements
- Fix Anthropic Provider: Fixed Anthropic provider issue where top_p parameter is no longer accepted by API
- Adapter Reloading Fixes: Applied multiple fixes to adapter hot reloading logic, fixed adapter disable issues when reloading
- Load Adapter Config Settings: Fixed adapter config loading to use real adapter config settings instead of config files
- Verbose Logging Improvements: Added more log output for tracing issues when verbose is enabled, applied verbose check on logging in file_routes.py
- Recursive Chunker: Changed log line to debug level in recursive_chunker.py

### Chat-app & UI Improvements
- Chat-app Updates: Load adapter information for default-key, toggle GitHub visibility on/off based on env variable
- Enable Chat-app Limits: Added limits for max files, conversations, and other settings
- Message UI Improvements: Removed rectangle from message bubble for cleaner appearance
- Adapter Info Refresh: Refresh adapter info section on top when adapter is reloaded on the backend
- UI Refinements: Removed "Refresh" text from top, using refresh icon only for better UX
- Chat-app Maintenance: Added tar exclusion in gitignore, renamed API testing instructions

### API & Client Updates
- New orbitchat NPM Package: Published new orbitchat NPM package (v1.0.0) for easy installation of ORBIT UI chat interface

### Retrieval System
- DuckDB Retriever Updates: Further improvements to DuckDB retriever and templates

### Documentation & Examples
- Documentation Updates: Updated and better organized documentation structure
- README Improvements: Improved intro sections, replaced DB chat video example with one showcasing inline charts
- Roadmap Updates: Updated roadmap and cleaned up documentation
- NPM Installation Instructions: Added new orbitchat npm install instructions to README
- Docker Configuration: Added config files to gitignore for Docker deployment

## [2.0.0] - 2025-11-05

### Core System Updates
- SQLite Backend: Added support for SQLite backend in addition to MongoDB for easier setup and simplicity
- Refactor Backend Services: Refactored core backend services to be more db-agnostic, fixed unit tests, added backend selection in config summary logger
- Added DuckDB: New DuckDB store & datasource, updated roadmap documentation
- Vision Services: New vision AI services in addition to embeddings, inference and rerankers, fix logging configurator, remove warning suppression
- Remove inference_only mode: Removed the inference_only configuration option and all related code paths; system now exclusively uses adapters from adapters.yaml for routing
- Update Inference.yaml: Update ollama_cloud settings for RAG purposes, enabled other providers previously marked as disabled
- Config Updates: Update adapters and inference yaml config files to match latest features, optimized Ollama settings for large context
- Update stores.yaml: Disable pinecone and qdrant by default
- Adapter Capabilities System: Replaced hardcoded adapter type checks with declarative capability system using AdapterCapabilities with retrieval_behavior and formatting_style enums, integrated with adapter reload system, includes 25 unit tests and extensive documentation
- Update Adapters Configuration: Updated adapters.yaml to reflect capabilities settings and default adapter names, added more DuckDB analytics templates

### New Adapters & Features
- New Files Adapter: Introduced new file adapter to perform AI reasoning tasks on files
- New Multimodal Adapter: Added new multimodal adapter to chat with files in addition to regular inference
- New DuckDB Adapter: Added new DuckDB retriever adapter for querying CSV/Parquet sources using SQL
- New Adapter Info API: Added new endpoint to pull details about the agent associated with api key, including adapter name and AI model being used
- File Adapter Integration: Implement file adapter integration with api.ts and chat-client for multimodal support, further updates to file adapter pipeline, more unit tests
- File Retriever Updates: Further completion of new file retriever adapter, fix unit tests, update roadmap, added file conversation plan
- Retrievers Adapter Updates: Further improvements of the new file retriever adapter, improve base retriever vector chunking handler for SQL and other intent-based retrievers
- Firecrawler Chunking: Implemented vector chunking for HTTP firecrawler adapter when returning large content from web site

### API & Client Updates
- Node API 1.0.0: Update chat-app to use NPM Node API v 1.0.0, published new version to NPM
- Python chat client: Fix formatting issues for numeric values, dates and emails, published v1.1.3, added adapter planning prompts for future use
- Py Chat CLI 1.1.2: New Release of Python chat CLI to 1.1.2
- Rename API Key: Added new api endpoint to rename api keys
- Add API key validation: Add validateApiKey() method to ApiClient and integrate validation in chat-app when configuring API settings, replace console.error with console.warn for user-friendly messages
- Add caching to prevent repeated initialization: Caches FileVectorRetriever instances to avoid redundant ChromaDB connections and embedding initialization on every request, includes comprehensive test coverage (19 new tests)

### Chat-app & UI Improvements
- Chat-app Updates: Multiple improvements to chat-app files upload functionality, associate conversations with their own api keys / session ids, further improvements
- Chat Widget Theming Fixes: Renamed background to questionsBackground to match the parameter in chat widget
- Clear All Conversations: Added clear all conversations button
- Multimodal Adapter CleanUp: Clean up debug lines after multimodal adapter, only log when verbose / debug is enabled, added file vacuum script
- MessageList Scrolling Fixes: Fixed scrolling down issues in MessageList component
- MessageInput Improvements: Fixed scrolling down, improved input box, fixed unbounded text in input field plus other UX minor improvements

### Bug Fixes & Technical Improvements
- Fix streaming issues: Fix streaming issues, update logging verbosity from intent modules, update chat_client and test_mcp clients
- Fix SQL and HTTP Intent Issues: Fix issues preventing SQL and HTTP based intent retrievers from being returned by the inference pipeline
- OpenAI Streaming Issues: Address issues from OpenAI inference provider, added more unit tests, updated openai version
- Fix text_vector_retriever_truncation: Fix unit test
- Fix Unit Tests: Fix remaining of tests causing errors
- Update intent_http_base.py: Added dump query results when verbose is true
- Update llm_inference.py: Added chart instructions when asking to generate charts in the prompt, adjusted chart instructions prompt, removed unused build_chat_instruction_compact
- Multimodal Adapter Loading Fix: Fixed issues with Multimodal Adapter not being loaded properly after introducing adapter reloading functionality

### File & Retrieval System
- Files Adapter Updates: Further refinement of new file adapter towards new release, more test coverage for file adapter, updated vector stores to better handle file chunking, enable sentence transformer library in minimal installation profile
- File Adapter Updates: Further improve new file adapter, added more unit tests
- Update with MarkdownRenderer 0.2.0: Import MarkdownRenderer 0.2.0
- Update package.json: Update MarkdownRenderer to v0.3.3, updated packages, removed deprecation warnings, updated to latest version of MarkdownRenderer (no more nesting warnings)

### Testing & Quality Assurance
- Create Unit Test: New unit test for file adapter
- Create File Unit Test: Add additional file adapter unit test
- Ollama Embedding Test: Added new test for ollama embedding

### Documentation & Examples
- Create secure LLM RAG Diagram: New diagram describing on-prem LLM architecture
- Update legal document example: Updated document
- Remove adapter comparison: Removed unused document
- Data Correlation Examples: Added sample files to test data correlation when analyzing multiple files
- More Files Examples: Additional files examples to test multimodal capabilities
- Roadmap Updates: Update roadmap plans, add reranking new design, add roadmap item (SQLite)
- Update logs_templates.yaml: Refine DSL queries
- Documentation Cleanup: Reorganized documentation structure
- Documentation and Scripts Updates: Updated scripts and docs to reflect latest release v2.1.0

## [1.6.0] - 2025-10-25

### Core System Updates
- Roadmap Updates
- New MongoDB Intent Adapter
- New Firecrawl Adapter
- HTTP and ES Intent Updates

## [1.5.9] - 2025-10-24

### Core System Updates
- Added HTTP REST adapter.
- Added http and elasticsearch intent adapter types; addressed warning suppression issues.
- Fixed issues with Cohere inference provider.
- Errors handled gracefully when an inference provider is disabled, ensuring adapters continue to load normally.
- Added enable setting in inference.yaml for selective provider loading; granite4:micro set as GGUF default.
- Integrated new zAI inference service
- More Vector Stores: Added support for faiss, marqo, milvus, pgvector, and weaviate vector stores.

### Other Changes
- Update classified demo template: Added another demonstration template.
- Suppress Warnings: Suppressed server log runtime warnings; minor provider fix.
- Update Setup Profiles: Moved dependencies from 'commercial' to 'minimal' profile and renamed 'commercial' to 'cloud'.
- Setup Script, Embedding Plans: Improved setup script to prompt for python version; added embedding plan (sentence transformers); updated minimal profile.

## [1.5.8] - 2025-10-17

### Core System Updates
- Update Contact Templates: Regenerate SQL intent templates for contact example.
- Update template_reranker.py: Fix minor issue causing some templates to throw errors.
- Add Bitnet AI Provider: Integrate Bitnet provider; fixed SQL template strategy and reranker issues.
- SQL Templates Fixes: Improve SQL intent templates generation logic.
- Ollama Cloud Fixes: Resolve issues with Ollama cloud and SQL template generation scripts.
- Create Intent Result Caching Strategy: Implement caching for follow-up questions in intent retrievers.
- Issue #48: Enable datasource overriding in adapters.yaml for SQL adapters.
- SQLite db parameter: Replace db_path with database in datasource.yaml for better configuration clarity.
- Update adapters.yaml: Reinstate postgres intent template example.
- Update inference.yaml: Remove anyscale; set Ollama default model to granite4:micro.
- Update datasources.yaml: Complete supplemental datasource settings.

## [1.5.7] - 2025-10-15

### Core System Updates
- Fixed Issue #58: Transfer safety into its own yaml file, remove from main config.yaml.
- Fixed #53 - Dashboard: Issue resolved for DASHBOARD; linked issue and improved stability.
- Update dashboard_routes.py: Added datasource pooling panel to the dashboard for enhanced observability.
- Datasource Connection Pooling: Enabled connection pooling for datasources.
- New Datasource Registry: Introduced new datasource registry system for improved adapter compatibility and loading behavior.

### Other Changes
- Refined dashboard features for improved user experience.
- General refactoring and bug fixes for performance and stability.

## [1.5.6] - 2025-10-14

### Core System Updates
- AI Provider Services Consolidation: Massive refactoring of AI providers, removing unused providers and consolidating services
- Embedding Services Migration: Migrated embedding providers to new AI services architecture
- Moderators Migration: Brought moderators into new AI service architecture
- Adapters Refactoring: Improved adapter architecture for better maintenance and adaptability

### Bug Fixes & Technical Improvements
- Embedding Service Issues: Fixed double initialization of embedding services by dynamic adapter
- Inference Registry Fixes: Fixed double initialization of inference registry items
- Template Fixes: Fixed 'detect_anomalous_access_patterns' template and added detect_compartment_hopping

## [1.5.5] - 2025-10-10

### Core System Updates
- Adapters Refactoring: Improved adapter architecture for better maintenance and adaptability

## [1.5.4] - 2025-10-10

### Core System Updates
- Pinecone QA Adapter: Added new Pinecone QA Retriever Adapter for enhanced vector database support
- Vector Store Overriding: Enabled vector store overriding in intent adapters to choose between Chroma, Pinecone, Qdrant, Milvus, etc.
- SQL Intent Template Generator: Enhanced SQL intent template generator with improved functionality and documentation

### Python Client
- Python CLI v1.1.1: Published new python package version to PyPI
- Chat Client Fixes: Fixed markdown formatting issues in chat client

### UI & Demo Applications
- Theme Tab Updates: Added missing message background color picker to theming interface
- Dashboard Improvements: Enhanced dashboard UX with better line hovering and value display
- Chat App Enhancements: Added toggle for thumbs up/down buttons based on environment variable and increased logo size

### Documentation & Configuration
- README Updates: Multiple documentation improvements including video updates, contact examples, and scenario details
- Classified Example Updates: Updated templates and SQL Intent documentation
- Scraping Tools: Added scraping tools back for knowledge base extraction
- Configuration Cleanup: Removed sample adapters from default adapter.yaml configuration

## [1.5.3] - 2025-10-03

### Core System Updates
- Pinecone QA Adapter: Added new Pinecone QA Retriever Adapter for enhanced vector database support
- Configuration Updates: Load MongoDB database name from environment variables instead of hardcoded values

### Chat Widget & UI Improvements
- Chat Widget v0.5.3: Published new NPM version with markdown renderer integration
- Markdown Rendering: Fixed markdown styles and updated markdown-renderer package to v0.1.6
- UX Enhancements: Multiple improvements to chat-app user experience including:
  - Improved transition between message and input field
  - Removed vertical border for cleaner interface
  - Enhanced overall look and feel
  - Final round of UX enhancements for better user interaction

### SQL Intent & Retrieval System
- SQLite Intent Examples: Added new SQL intent templates for domain classified information
- Classified Data Example: Updated classified data example schema for better organization

### Deployment & Infrastructure
- Podman Support: Added new Podman project for alternative containerization deployment
- Roadmap Updates: Added future adapter-related features and improvements to development roadmap

## [1.5.2] - 2025-09-26

### Core System Updates
- Clear History Route: Added new endpoint to clear conversation history
- Dependencies Update: Updated orbit CLI chat package version

### Python Client
- Python Client v1.1.0: Integration with new clear conversation endpoint from ORBIT server

### Node API & Testing
- Node API Updates: Enable delete chat history functionality in Node API
- Node API Unit Tests: Added more comprehensive test coverage for the node API
- Node API Tests: Fixed issues with node API unit tests
- Package Updates: Updated package.json and published node-api NPM version 0.5.3
- Chat App Fixes: Fixed issues with chat-app integration

## [1.5.1] - 2025-09-25

### Core System Updates
- Ollama Refactoring: Simplified Ollama implementation and fixed issues with model overriding from adapters
- Inference Providers Update: Better handling of prompt and message chaining in LLM providers
- Elasticsearch Logging Fix: Fixed Elasticsearch logging issues and problems with chat_history and adapters incorrectly storing conversation

## [1.5.0] - 2025-09-24

### Core System Updates
- New Passthrough LLM Adapter: Added new adapter for pure conversation (passthrough) with models without context retrieval, similar to inference_only mode
- System Prompt Caching: Added system prompt caching using Redis service for improved performance
- Ollama Provider Enhancements: Added more settings to both ollama and ollama_cloud providers and updated ollama package
- Language Detection Improvements: Minor tweaks to language detection for French text and added Ollama Linux installation guide
- LLM System Instructions: Adjusted LLM system instructions to provide more accurate information

### SQL Intent & Retrieval System
- Adapter Embeddings Override: Enabled ability to override global embedding for each adapter
- SQL Intent Templates: Fixed issues with SQL templates and marked problematic templates for later review
- Intent Adapter Simplification: Further simplified SQL intent adapter by removing prompt generation and delegating to LLM pipeline

### Chatbot Widget & UI Improvements
- Theming App Enhancements: Added API key toggle hide button and improved preview thumbnails
- Widget React Example: Updated chat widget version
- Markdown Table Fixes: Fixed markdown column table misalignment issues

### Testing & Quality Assurance
- Unit Test Fixes: Fixed issues with test_redis_service.py and test_pipeline_server_integration.py
- Additional Test Coverage: Added test coverage for new passthrough LLM adapter

## [1.4.3] - 2025-09-04

### Core System Updates
- Improved Chroma and Qdrant vector retrievers with enhanced results confidence scoring logic
- Enhanced language detection steps for better accuracy

### Chatbot Theming Platform
- Fixed bugs preventing updates of API keys
- Added ability to toggle endpoint field on/off and updated deploy script
- Limited number of characters for API key and endpoint fields

### Documentation & Configuration
- Updated scripts for Chroma and Qdrant vector databases
- Removed outdated MCP details as they are no longer used

## [1.4.2] - 2025-09-01

### SQL Intent & Retrieval System
- Adapter issues: Fix issues with adapter config loading

## [1.4.1] - 2025-09-01

### SQL Intent & Retrieval System
- Intent Adapter Redesign: Introduced better design for SQL intent adapter with new configurable vector stores service
- SQL Adapter Fixes: Fixed config loading issues with SQL adapters and updated package version for commercial profile

### Python Chat Client
- Minor improvements: Updated chat-client (assistant text color and removal of warning about api-keys). Published new version 1.0.1.

### Testing & Quality Assurance
- Unit Test Fixes: Fixed intent retriever unit tests and removed unneeded tests

### Documentation & Configuration
- Updated ORBIT logo across the project

## [1.4.0] - 2025-08-31

### Core System Updates
- FastAPI MCP: Replaced existing MCP implementation with FastAPI MCP library for cleaner and more maintainable code
- Monitoring Dashboard: Added new monitoring dashboard for real-time resource monitoring

### Chatbot Widget
- Chat Widget v0.4.18: New NPM version with improved UX and bug fixes
- Chat Widget Fixes: Fixed issue when switching windows on desktop and replaced thinking animation with moving 3 dots

### Python Client
- Python Client v1.0.0: Introduced interactive session commands with better user experience
 
## [1.3.7] - 2025-08-29

### Monitoring
- Added prometheus dashboard for real-time resource monitoring

## [1.3.6] - 2025-08-26

### Retrievers
- Remove ununsed file adapter, clean up code.

### Examples
- Improve postgres cusotmer orders data generator (SQL intent adapter).
- Fix markdown issues in chat-app.

## [1.3.5] - 2025-08-20

### Core System Updates
- Clock Service: Introduced clock service for context-aware date/time based on specified timezone
- Ollama Provider: Fixed issues with Ollama cold starts and reduced code redundancy for Ollama services
- Ollama Embeddings: Fixed issues with Ollama embeddings dimensions settings and Qdrant intent adapter

### Chatbot Widget
- Chat Widget v0.4.15: Significant updates to theming app and general UX improvements
- Chat Widget v0.4.14: New NPM version with icon list updates and theming app improvements
- Widget Updates: Further improvements to chatbot widget behavior and theming app
- Theming App Fixes: Enhanced theming application with improved color presets and thumbnails

### Vector Retrieval & RAG
- Qdrant Retriever: Fixed repetitive initialization calls by moving connection check to singleton instance
- Pinecone Integration: Added Pinecone scripts similar to Chroma and Qdrant for better vector database support

### Documentation & Configuration
- README Updates: Multiple updates including stargazer snippet, SQL intent adapter examples, and video content
- Theme Presets: Updated color themes presets for better customization options
- Configuration Updates: Added clock_service to config.yaml and updated inference.yaml with llama_cpp parameters

### Testing & Quality Assurance
- Test Updates: Fixed errors in test_mcp_client.py and improved test coverage
- MCP Client: Updated test_mcp_client.py for better reliability

### Development & Dependencies
- Gemma Model: Added Gemma3 270m as default for basic installation
- Examples: Updated NPM widget version in react-example and improved Qdrant collection creation scripts

## [1.3.4] - 2025-08-15

### Core System Updates
- LLM-Guard Service: Resolve issues with llm guard service causing the server to stop responding, included more settings to improve resiliency

### UI & Demo Applications
- Theming App Improvements: Improve the default themes for the widget theming app

### Testing & Quality Assurance
- Performance Testing: Added perf tests using locust library

### Development & Dependencies
- Updated dev dependencies in toml file

## [1.3.3] - 2025-08-14

### Testing & Quality Assurance
- Update Test Cleanup Scripts - Improve test clean up scripts to further remove any leftover after running the unit tests

### Core System Updates
- Language Detection Fixes - Resolve issues related to incorrect language detection

### UI & Demo Applications
- Theming App Update - Add new env variable to toggle display unavailable message during maintenance

## [1.3.2] - 2025-08-12

### Widget Theming App
- Fixed API key update propagation issues
- Enhanced responsive design across different devices
- Improved numeric field validation
- Fixed API settings update issues

### Inference Pipeline & Adapters
- Added integration with additional inference services
- Implemented adapter-level inference provider overriding
- Fixed inference provider overriding issues by adapters

## [1.3.1] - 2025-08-10

### Core System Updates
- Updated Elasticsearch to 9.1.0
- Fixed Elasticsearch Logger incompatibility with new inference pipeline
- Fixed hardcoded port 3000 issues in unit tests and CLI login command
- Updated build-tarball.sh script to fix Mac-specific tar generation issues
- Updated README.md with logo improvements and size adjustments

## [1.3.0] - 2025-08-09

### Chatbot Widget
- Chatbot Widget v0.4.13 with bug fixes and UX enhancements
- Fixed issues in theming application and improved form input handling
- Enhanced markdown rendering with improved currency values display
- Fixed scrolling issues during response rendering and improved LaTeX rendering
- Increased typing effect speed for better user experience
- Updated widget version in react-example and theme app
- Widget Theming App: Enhanced question form handling with proper truncation

### SQL Intent & Retrieval System
- Significant refactoring of SQL Intent Adapter for improved abstraction and reusability
- Enhanced SQL retriever classes with better inheritance patterns
- Added comprehensive SQL templates for insights and analytics
- Improved intent SQL generation utilities and documentation
- Reorganized SQL intent YAML templates for better maintainability
- Enhanced unit tests for SQL intent functionality

### Documentation & Configuration
- Updated adapter configuration with enabled/disabled toggle settings
- Enhanced documentation for SQL intent features and examples
- Updated roadmap with current development plans
- Improved README.md with better organization and maintainer links
- Added Qdrant deployment instructions

### Core System Updates
- Updated Ollama provider to new version with chat endpoint interface
- Enhanced test utilities for better markdown response formatting
- Improved adapter settings management with configuration controls
- Fixed duplicate logging issues in inference steps

## [1.2.2] - 2025-07-30

### Inference Pipeline & Architecture
- Implemented new inference pipeline architecture
- Added language detection step to the inference pipeline
- Added lazy loading for inference providers to improve performance
- Enhanced provider factory with improved unit tests and import path fixes

### Docker & Deployment
- Improved docker-cleanup.sh script
- Updated tarball script
- Removed unused config.yaml settings

### Testing & Quality Assurance
- Added aditional vLLM unit tests
- Fixed minor import path issues in provider_factory.py
- Enhanced test coverage for inference providers

### UI & Demo Applications
- Updated widget react example with minor improvements
- Improved video content and demonstration materials

## [1.2.1] - 2025-07-23

### Fault Tolerance & Architecture
- Implemented new circuit breaker pattern and fault tolerance mechanisms
- Added new fault tolerance service with comprehensive error handling
- Improved fault tolerance architecture with additional test coverage
- Added adapters health endpoints for better monitoring
- Enhanced abstraction and reusability with additional generic classes
- Refactored and cleaned up redundant code for better maintainability

### API & Authentication
- New API Key Adapter Association feature - associate adapters with API keys
- API keys now point to specific retriever behavior instead of single collection
- Removed collection_name field references throughout the codebase
- Updated adapter configuration to use adapter-specific settings

### Vector Retrievers & RAG
- Refactored Chroma and QDrant QA retrievers with base class extraction
- Improved Intent RAG PoC with enhanced SQL template configuration
- Added Streamlit UI app for Intent RAG demonstration
- Enhanced PostgreSQL semantic RAG system with improved examples
- Updated RAG examples and removed sentence transformers dependencies

### Inference & Moderation
- Fixed issues with vLLM inference client and improved unit tests
- Added comprehensive test coverage for vLLM functionality
- Fixed moderator service issues and improved unit tests
- Updated default moderator configuration to use Ollama
- Removed unused unit tests for cleaner codebase

### UI & Demo Applications
- Enhanced Streamlit PoC with UX improvements
- Added additional script for Chroma example demonstration
- Expanded QA sets for city-qa-pairs.json with more comprehensive data
- Updated orbit architecture diagram to reflect current system design

### Docker & Deployment
- Updated docker scripts for improved deployment process
- Enhanced setup.sh with model location updates and GGUF download script
- Moved scripts to install directory and removed utils folder
- Improved deployment configuration and script organization

### Documentation & Configuration
- Updated configuration files with improved settings
- Enhanced documentation for fault tolerance features
- Updated architecture diagrams to reflect current system design
- Improved configuration management and deployment documentation

## [1.2.0] - 2025-07-07

### Authentication & Security
- Introduced new authentication service with CLI integration
- Improved CLI tools for better user experience with authentication operations
- Added config-based authentication enable/disable controls

### Chatbot Widget & UI Improvements
- Chat Widget v0.4.11 with bug fixes and UX enhancements
- Fixed suspended state issues after initial messages
- Improved input field styling and border handling
- Enhanced Widget Theming App with code highlighting and download functionality
- Updated Node API client to version 0.5.1 with optimizations
- Improved demo chat app UX and removed unused dependencies

### Docker & Deployment
- Enhanced docker deployment scripts and setup procedures
- Added MongoDB initialization logic improvements
- Fixed docker deployment issues with clean and test scripts
- Improved tarball creation script with better sample data

### Code Quality & Architecture
- Removed language detection module due to complexity and ineffectiveness
- Improved CLI code structure with direct command-to-handler mapping
- Enhanced logging summary for better server startup feedback
- Updated MongoDB service and reranker initialization logic

### Documentation & Configuration
- Updated README with improved diagrams and content
- Enhanced widget documentation and usage instructions
- Added theming app demonstration to documentation
- Improved setup and configuration scripts

## [1.1.4] - 2025-06-27

### Docker & Deployment Scripts
- Improve docker and setup scripts
- Fix profile 'torch' and docker deployment issues
- Added missing google-cloud dependency for profile 'commercial' in toml file

### Security & Moderation
- Fixed issue related to moderation called after LLM response instead of checking first before returning final response to client
- Integrate new llm_guard service with existing moderators. Now it's possible to use both services to enforce safety.
- Make safety check bidirectional (user prompt and LLM response)

### Vector Database & Retrieval
- Added Qdrant vector retriever (similar to Chroma)

### Code Quality & Architecture
- Chat Service Module: Significant improvement in code quality, maintainability and testability

### Inference Providers
- Added cohere and IBM Watson AI inference client

### UI/Widget Improvements
- Added new Widget Theming App
- Chat Widget v0.4.9 new version of Widget with further UX enhancements and design updates

## [1.1.3] - 2025-06-12

### Language Support

- Improve language detection module for more accurate language detection.
- Updated language detection unit test for better coverage.
- Improve language detection flow in chat_service.

### vLLM

- Fixed problem with vLLM inference. Updated vllm settings in config.

### UI/Widget Improvements

## [1.1.2] - 2025-06-09

### UI/Widget Improvements
- Significant UI/UX enhancements to the widget (v0.5.0)
- Updated chat examples to use latest release chat widget 0.4.0
- Removed widget project as it's been moved into its own repo
- Updated ORBIT logo
- Updated links in README.md to point to new chatbot widget project
- Updated orbit diagram and orbit chat GUI example

### Architecture & Code Structure
- Refactored SQL and vector retrievers modules to promote inheritance
- Added new settings based on recent additions of vector retrievers
- Added new endpoints for file upload with corresponding retrieval adapter (early stage)
- Use parameter num_ctx from inference provider for conversation history management
- Replace HF with Torch libraries for GPU/CUDA backend support

### Documentation & Content
- Added logo, roadmap section, plus other content improvements
- Fix navigation links
- Added links to MD files under docs
- Updated documentation to reflect recent changes
- Updated readme, added new diagram
- Added more items under roadmap
- Added more items under why orbit
- Added additional llama.cpp usage guide

### Bug Fixes & Technical Improvements
- Fix issues with API streaming logic
- Improved language detection module
- Fixed streaming issues in api.ts
- Further improved language detection and unit tests
- Updated API version to fix streaming issues
- Improved language_detector.py and unit tests
- Load conversation history warning from config.yaml

### Testing
- Added corresponding unit tests for new file upload endpoints
- Added unit tests for conversation history management
- Added unit tests for language detection improvements

## [1.1.1] - 2025-05-30

### Server Architecture & Refactoring
- Further reduce size of inference server
- Move logging-related code from inference server into logging_configuration.py
- Extract middleware initialization code into middleware_configurator.py
- Extract service factory function into service_factory module
- Add routes_configurator.py module
- Extract datasource initialization into datasource_factory.py
- Consolidate code between inference server and main modules
- Move HTTP session tracking function to HTTP utils

### Testing & Quality Assurance
- Fix issues with unit tests
- Improve test coverage
- Add TOML project under tests
- Fix issues with test_prompt_guardrails.py
- Remove warnings from unit tests
- Fix run_tests.py for proper test execution
- Remove test_retriever_types.py for rework

### SQL Retrievers
- Update SQL adapter architecture for better inheritance
- Add basic Postgres and MySQL implementations
- Further updates to SQL retriever design pattern

### Chatbot Widget
- Break chatbot widget into smaller components
- Remove simple GUI example
- Remove misplaced CharWidget.tsx file under widget directory

### Documentation
- Update README file
- Add SQL retriever technical details under docs
- Add more diagrams
- Improve instructions on README.md
- Add excalidraw diagram sources
- Improve script and add better usage documentation
- Update sql-retriever-architecture.md

### Reranking
- Re-organize rerankers, leaving ollama only while implementing the rest
- Add unit tests
- Update config file

### Other Changes
- Move HF GGUF download script to ./utils/scripts
- Udpate release tarball creation script
- Fixed minor config_manager.py warning

## [1.1.0] - 2025-05-26

### Config

- Updated default settings in config example. Now uses llama_cpp by default instead of Ollama.
- Disabled redis cache
- Update default model name for llama_cpp inference

### Core Services
- Introduced conversation history only for inference service (RAG mode not yet supported).
- Migrated admin endpoints from inference_server.py into its own route module as part to promote maintainability.
- Fixed Redis cache service, added redis and mongdb services unit tests.
- Fixed issues with config files. Disable loading RAG adapters if inference_only is true.
- Fixed language and ollama unit tests. Fixed redis config issues.

### Documentation & Configuration
- Updated documentation, improved code for the adapters, removed redundancy.
- Fixed issues with Elasticsearch logger.
- Added more config settings and env variables.
- Modified build-tarball to accept version as argument.

### Chat Widget Improvements
- Chatbot Widget v0.3.6. Made changes to chatbot widget to better handle session management so it works well with chat history on the backend. Updated client examples.
- Chat Widget v0.3.7. Fixed issues with input box focus ring. Now it matches global theme. Changed theme for activities example.

## [1.0.1] - 2025-05-23

### Documentation
- Minor updates to doc files to align with recent changes
- Update architecture diagram

### Core Services

- Fixed issues related to missing error when context is not available in the inference clients

### Chat Widget Improvements
- Improved chatbot widget
- Update Chat Widget Version to v0.3.5
- Updated build script for widget project

### Utilities
- New utils/scripts folder with new git utility to extract commit history and populate CHANGELOG. 

## [1.0.0] - 2025-05-19

### Core Features
- Initial release of ORBIT with full server and CLI functionality
- ORBIT CLI tool for server management
- API key management for service control

### LLM Integration
- Support for multiple LLM providers:
  - Ollama (preferred)
  - llama.cpp
  - vllm
  - Mistral
  - OpenAI
  - Anthropic
  - Gemini

### Data & Storage
- RAG capabilities with SQLite & Chroma integration
- Sample database setup scripts for quick start

### Deployment
- Docker deployment support

## Guidelines

All notable changes to the ORBIT project will be documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/). This project adheres to [Semantic Versioning](https://semver.org/spec/v2.1.0.html).
