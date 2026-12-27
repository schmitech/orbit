# PostgreSQL Database Schema

This document describes the PostgreSQL database schema used by Orbit when configured with the PostgreSQL backend.

## Overview

Orbit uses PostgreSQL as an alternative backend to MongoDB and SQLite for data persistence. The logical schema is identical across all three backends (same tables, same columns, same semantics) — `PostgresService` and `SQLiteService` share the same `_schema`/`_indexes` shape and the same `DatabaseService` abstraction, so anything that isn't Postgres-specific below is also documented in more depth in [`docs/sqlite-schema.md`](sqlite-schema.md).

The database contains the following tables:

- `users` - User accounts and authentication
- `sessions` - Active user sessions
- `user_blacklist` - Pattern-based identity denial rules
- `user_allowlist` - Pattern-based pre-clearing of external identities
- `identity_rule_locks` - Lock held while a blacklist or allowlist rule is edited or removed
- `admin_ip_rules` - CIDR ranges allowed to reach `/admin/*` and admin-scoped `/auth/*` routes
- `user_mfa` - Per-user TOTP (2FA) enrollment, recovery codes, and remembered devices
- `mfa_pending` - Short-lived intermediate tokens for a login awaiting its second factor
- `mfa_used_totp` - TOTP codes already used, so each is accepted only once
- `api_keys` - API keys for authentication
- `system_prompts` - System prompts for chat
- `tool_skills` - Admin-authored procedural playbooks bound to MCP tools
- `chat_history` - Chat message history
- `chat_session_owners` - One owner record per chat session (who may read/write it, and the epoch/sequence counters that decide which rows are visible)
- `conversation_threads` - Conversation threading for intent adapters
- `thread_datasets` - Database fallback storage for conversation thread datasets
- `uploaded_files` - Uploaded file metadata for file adapter workflows
- `file_chunks` - Chunk metadata for processed uploaded files
- `audit_logs` - Audit trail records for conversation logging and compliance
- `audit_admin_logs` - Audit trail records for admin/auth mutations (user CRUD, API-key management, config changes, login/logout, etc.)
- `feedback` - User feedback (thumbs up/down) on chat responses
- `system_state` - Small durable key/value store for cross-process server coordination state (e.g. the server pause flag, the API-key pepper fingerprint)
- `cost_alert_deliveries` - Cost budget thresholds passed, and the alerts to send for them
- `adapter_reload_state` - Durable generation counters propagating adapter/template reloads across `performance.workers` processes

## Connection Configuration

The PostgreSQL connection is configured in `config/config.yaml`:

```yaml
internal_services:
  backend:
    type: "postgres"  # sqlite, mongodb, or postgres
    postgres:
      host: ${INTERNAL_SERVICES_POSTGRES_HOST}
      port: ${INTERNAL_SERVICES_POSTGRES_PORT}
      database: ${INTERNAL_SERVICES_POSTGRES_DB}
      username: ${INTERNAL_SERVICES_POSTGRES_USERNAME}
      password: ${INTERNAL_SERVICES_POSTGRES_PASSWORD}
      sslmode: ${INTERNAL_SERVICES_POSTGRES_SSLMODE}
```

Unlike SQLite, PostgreSQL requires a running server — the values above are typically supplied via environment variables (`.env`) rather than hardcoded in `config.yaml`.

`PostgresService` connects with `psycopg` (psycopg3), a single shared connection guarded by a lock, mirroring `SQLiteService`'s architecture — the internal-services database has modest throughput needs, and a single connection makes `execute_transaction` trivially correct.

## Tables

All tables use the same `TEXT PRIMARY KEY` (UUID v4 string) convention as the SQLite backend — there is no `SERIAL`/`BIGSERIAL` auto-increment key anywhere in this schema, since IDs are generated application-side and must be portable across backends.

### users

```sql
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    role TEXT NOT NULL,
    roles TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login TEXT,
    provider TEXT,
    external_id TEXT,
    email TEXT,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    last_failed_login_at TEXT,
    locked_until TEXT,
    authz_version INTEGER NOT NULL DEFAULT 0
)
```

**Indexes:** `idx_users_username` on `username`

See [`docs/sqlite-schema.md#users`](sqlite-schema.md#users) for field descriptions — identical across backends.

---

### sessions

```sql
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    user_id TEXT NOT NULL,
    username TEXT NOT NULL,
    expires TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ip_address TEXT,
    user_agent TEXT,
    last_seen_at TEXT,
    mfa_verified_until TEXT,
    authz_version INTEGER NOT NULL DEFAULT 0
)
```

`ip_address`/`user_agent` are captured at login; `last_seen_at` is refreshed on token validation, throttled to at most once per 60 seconds. All three are `NULL` for sessions created before v1.8. `mfa_verified_until` is set when a session completed a second factor; `NULL` when 2FA wasn't required for the login. `authz_version` is the user's version when the session was created; the session is rejected once they differ.

**Indexes:** `idx_sessions_token` on `token`; `idx_sessions_expires` on `expires`

---

### mfa_used_totp

TOTP time steps each user has already used, so a code is accepted only once.

```sql
CREATE TABLE IF NOT EXISTS mfa_used_totp (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    time_step BIGINT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): `<user_id>:<time_step>`; a second use of the same code fails on this key
- `user_id` (TEXT): The user who submitted the code
- `time_step` (BIGINT): The code's 30-second step since the Unix epoch. Old steps are deleted when the user's next code is accepted

---

### user_blacklist

Stores pattern-based identity denial rules, evaluated on every authentication.

```sql
CREATE TABLE IF NOT EXISTS user_blacklist (
    id TEXT PRIMARY KEY,
    pattern TEXT NOT NULL,
    entry_type TEXT NOT NULL,
    reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
)
```

**Indexes:** `idx_user_blacklist_entry_type_pattern` unique on `(entry_type, pattern)` — see [`docs/sqlite-schema.md#user_blacklist`](sqlite-schema.md#user_blacklist) for full details.

---

### user_allowlist

Stores pattern-based rules that pre-clear external (Entra ID / Auth0) identities
before ORBIT will provision them an account — the mirror image of
`user_blacklist`, with identical columns and inverted semantics.

```sql
CREATE TABLE IF NOT EXISTS user_allowlist (
    id TEXT PRIMARY KEY,
    pattern TEXT NOT NULL,
    entry_type TEXT NOT NULL,
    reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
)
```

**Indexes:** `idx_user_allowlist_entry_type_pattern` unique on `(entry_type, pattern)` — see [`docs/sqlite-schema.md#user_allowlist`](sqlite-schema.md#user_allowlist) for field descriptions, the deny-vs-allow semantics table, and the `auth.providers.access_control` gating.

---

### identity_rule_locks

A single row, claimed while a `user_blacklist` or `user_allowlist` rule is being
edited or removed, so that permission checks and writes from different workers
don't interleave.

```sql
CREATE TABLE IF NOT EXISTS identity_rule_locks (
    id TEXT PRIMARY KEY,
    token BIGINT NOT NULL,
    expires_at TEXT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): Always `identity_rules`
- `token` (BIGINT): Increases with every claim. A rule edit or removal is applied only if its own token is still the current one, so a request that stalled past `expires_at` can't write after another took over
- `expires_at` (TEXT): ISO format timestamp after which another writer may claim the lock. Set to 1970 on release; otherwise a crashed worker's lock expires after 60 seconds

---

### admin_ip_rules

Stores CIDR ranges permitted to reach `/admin/*` and the admin-scoped
`/auth/*` routes — a defense-in-depth control independent of identity.

```sql
CREATE TABLE IF NOT EXISTS admin_ip_rules (
    id TEXT PRIMARY KEY,
    cidr TEXT NOT NULL,
    reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
)
```

**Indexes:** `idx_admin_ip_rules_cidr` unique on `(cidr)` — see [`docs/sqlite-schema.md#admin_ip_rules`](sqlite-schema.md#admin_ip_rules) for field descriptions and the enforcement/loopback-exemption details.

---

### user_mfa

Per-user TOTP (2FA) enrollment state.

```sql
CREATE TABLE IF NOT EXISTS user_mfa (
    id TEXT PRIMARY KEY,
    user_id TEXT UNIQUE NOT NULL,
    totp_secret_encrypted TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    recovery_codes_hashed TEXT,
    remembered_devices TEXT,
    created_at TEXT NOT NULL,
    enabled_at TEXT
)
```

**Indexes:** `idx_user_mfa_user_id` unique on `user_id` — see [`docs/sqlite-schema.md#user_mfa`](sqlite-schema.md#user_mfa) for field descriptions.

---

### mfa_pending

Short-lived intermediate tokens for a login awaiting its second factor.

```sql
CREATE TABLE IF NOT EXISTS mfa_pending (
    id TEXT PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires TEXT NOT NULL
)
```

**Indexes:** `idx_mfa_pending_token` unique on `token` — see [`docs/sqlite-schema.md#mfa_pending`](sqlite-schema.md#mfa_pending) for field descriptions.

---

### api_keys

**API keys are never stored in plaintext** — see [`docs/sqlite-schema.md#api_keys`](sqlite-schema.md#api_keys) for the full explanation; the hashing scheme and migration behavior are identical across backends.

```sql
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    api_key_hash TEXT NOT NULL,
    key_suffix TEXT,
    client_name TEXT NOT NULL,
    notes TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    adapter_name TEXT,
    system_prompt_id TEXT,
    quota_daily_limit INTEGER,
    quota_monthly_limit INTEGER,
    quota_throttle_enabled INTEGER,
    quota_throttle_priority INTEGER,
    allowed_user_ids TEXT,
    allowed_emails TEXT,
    expires_at TEXT,
    expiration_policy TEXT,
    expiration_justification TEXT
)
```

**Indexes:** `idx_api_keys_api_key_hash` (UNIQUE) on `api_key_hash`

`api_key_hash`: HMAC-SHA256 of the raw key (peppered with `ORBIT_API_KEY_PEPPER`/`api_keys.hash_pepper`), used for every lookup; the raw key itself is never stored. `key_suffix`: last 6 characters of the raw key, for masked admin-panel display only. `allowed_user_ids`, `allowed_emails`: per-user API key restrictions. `expires_at`/`expiration_policy`/`expiration_justification`: key lifetime enforcement (`managed`/`non_expiring_exception`) — see [`docs/sqlite-schema.md#api_keys`](sqlite-schema.md#api_keys) for full field details.

---

### system_prompts

```sql
CREATE TABLE IF NOT EXISTS system_prompts (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    prompt TEXT NOT NULL,
    version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
```

**Indexes:** `idx_system_prompts_name` on `name`

---

### tool_skills

Stores database-authored procedural `SKILL.md`-style playbooks for MCP tool
calling, managed through `/admin/skills` and the Tool Skills admin tab. An
enabled database skill overrides a file-authored skill with the same `name`
at runtime; the file is not modified. See `docs/roadmap/mcp-tool-skills.md`.

```sql
CREATE TABLE IF NOT EXISTS tool_skills (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT NOT NULL,
    mcp_tools TEXT NOT NULL,
    body TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    version TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
```

**Indexes:** `idx_tool_skills_name` unique on `name`

`mcp_tools` is a JSON-encoded list of case-sensitive `fnmatch` patterns for
namespaced MCP tools; see [`docs/sqlite-schema.md#tool_skills`](sqlite-schema.md#tool_skills)
for the full field descriptions and runtime semantics.

Service validation limits names to 64 characters, descriptions to 500,
`mcp_tools` to 64 patterns of 256 characters each, and bodies to 24 KB of
UTF-8 data. No more than 10,000 database skills may be enabled at once;
disabled drafts can remain stored beyond that active ceiling.

---

### chat_history

```sql
CREATE TABLE IF NOT EXISTS chat_history (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    user_id TEXT,
    api_key TEXT,
    api_key_hash TEXT,
    metadata_json TEXT,
    message_hash TEXT,
    token_count INTEGER,
    owner_epoch INTEGER,
    owner_seq INTEGER,
    message_key TEXT,
    edit_id TEXT,
    edit_keys TEXT
)
```

**Indexes:**
- `idx_chat_history_session` on `(session_id, timestamp)`
- `idx_chat_history_user` on `(user_id, timestamp)`
- `idx_chat_history_timestamp` on `timestamp`
- `idx_chat_history_api_key` on `api_key`
- `idx_chat_history_api_key_hash` on `(session_id, api_key_hash)`
- `idx_chat_history_hash` (UNIQUE) on `(session_id, message_hash)`
- `idx_chat_history_session_id_timestamp_token_count` on `(session_id, timestamp, token_count)` — rolling-window token queries
- `idx_chat_history_user_id_timestamp_id` on `(user_id, timestamp, id)` — backs `find_user_session_summaries()`
- `idx_chat_history_session_id_timestamp_id` on `(session_id, timestamp, id)` — backs `delete_messages_beyond_token_budget()`
- `idx_chat_history_session_id_owner_epoch_owner_seq` on `(session_id, owner_epoch, owner_seq)` — the per-session visibility filter

`owner_epoch`/`owner_seq` stamp each row with the owner record's epoch and the sequence number its write reserved; `message_key` links an edited version to its logical message; `edit_id`/`edit_keys` (JSON text) group the versions one edit stores, so reads show an edit only once all of it is stored. See [`docs/sqlite-schema.md#chat_history`](sqlite-schema.md#chat_history) for field descriptions and session-ownership rules.

**Bounded session-list and cleanup queries:** identical design to SQLite — see [`docs/sqlite-schema.md#chat_history`](sqlite-schema.md#chat_history) and `docs/roadmap/chat-history-bounded-aggregation-queries.md`. The Postgres cleanup delete uses `DELETE ... RETURNING`, same as SQLite; the legacy `token_count IS NULL` estimate uses `CHAR_LENGTH()` (codepoints, not bytes) to match `max(1, len(content) // 3)` exactly.

---

### chat_session_owners

```sql
CREATE TABLE IF NOT EXISTS chat_session_owners (
    id TEXT PRIMARY KEY,
    session_id TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    inherited TEXT,
    source TEXT,
    changed_at TEXT,
    changed_by TEXT
)
```

**Indexes:** `session_id` is `UNIQUE` (plus `idx_chat_session_owners_session_id` UNIQUE, created by `ChatHistoryService`)

`inherited` is a JSON-encoded list stored as `TEXT`, decoded back to a list on read. See [`docs/sqlite-schema.md#chat_session_owners`](sqlite-schema.md#chat_session_owners) for field descriptions and claim rules — identical across backends.

**Atomic sequence reservation:** `PostgresService.find_one_and_update()` is a single `UPDATE ... SET "seq" = COALESCE("seq", 0) + 1 WHERE "id" = (SELECT ... LIMIT 1) AND <query> RETURNING *`. The query is repeated on the outer statement deliberately: under `READ COMMITTED`, Postgres re-evaluates the outer predicate against the latest row version after waiting on a concurrent writer, so a record whose `owner` or `epoch` changed in the meantime is not updated. The sub-select alone would not be re-checked.

---

### conversation_threads

```sql
CREATE TABLE IF NOT EXISTS conversation_threads (
    id TEXT PRIMARY KEY,
    parent_message_id TEXT NOT NULL,
    parent_session_id TEXT NOT NULL,
    thread_session_id TEXT NOT NULL,
    adapter_name TEXT NOT NULL,
    query_context TEXT NOT NULL,
    dataset_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    metadata_json TEXT,
    owner_api_key_hash TEXT
)
```

**Indexes:**
- `idx_conversation_threads_parent_message` on `parent_message_id`
- `idx_conversation_threads_parent_session` on `parent_session_id`
- `idx_conversation_threads_thread_session` on `thread_session_id`
- `idx_conversation_threads_expires_at` on `expires_at`
- `idx_conversation_threads_owner` on `owner_api_key_hash`

---

### thread_datasets

```sql
CREATE TABLE IF NOT EXISTS thread_datasets (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    dataset_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
)
```

**Indexes:** `idx_thread_datasets_thread_id` on `thread_id`; `idx_thread_datasets_expires_at` on `expires_at`

---

### uploaded_files

```sql
CREATE TABLE IF NOT EXISTS uploaded_files (
    id TEXT PRIMARY KEY,
    api_key TEXT,
    api_key_hash TEXT,
    filename TEXT NOT NULL,
    mime_type TEXT,
    file_size INTEGER,
    upload_timestamp TEXT,
    processing_status TEXT,
    storage_key TEXT,
    chunk_count INTEGER DEFAULT 0,
    vector_store TEXT,
    collection_name TEXT,
    storage_type TEXT DEFAULT 'vector',
    metadata_json TEXT,
    embedding_provider TEXT,
    embedding_dimensions INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP::TEXT
)
```

**Indexes:** `idx_uploaded_files_api_key` on `api_key`; `idx_uploaded_files_api_key_hash` on `api_key_hash`; `idx_uploaded_files_processing_status` on `processing_status`

`api_key_hash` is an HMAC-SHA256 hash of the uploading key (via `hash_api_key_for_storage()`, same pepper/algorithm as `api_keys.api_key_hash`), used for all ownership checks (`get_file()`, `delete_file()`, `reprocess_file()`, `list_files()`, `get_generated_file_ids_for_session()`) as of v1.13. `NULL` for rows written before v1.13; such rows are excluded from hash-filtered queries and treated as unowned by `verify_ownership()` until rewritten — no bulk backfill (see `docs/roadmap/admin-api-security-hardening.md` Phase 2). The legacy `api_key` column (nullable as of v2.2) is no longer written on new uploads; a pre-v2.2 row still holds the raw key in plain text until the table is recreated.

> Note the `DEFAULT CURRENT_TIMESTAMP::TEXT` cast — Postgres's `CURRENT_TIMESTAMP` is a `timestamptz`, and the column is `TEXT` for cross-backend consistency with SQLite/MongoDB, so it's cast explicitly. SQLite's equivalent column uses a bare `DEFAULT CURRENT_TIMESTAMP`, which SQLite stores as text natively.

---

### file_chunks

```sql
CREATE TABLE IF NOT EXISTS file_chunks (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    chunk_index INTEGER,
    vector_store_id TEXT,
    collection_name TEXT,
    chunk_metadata TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP::TEXT,
    FOREIGN KEY (file_id) REFERENCES uploaded_files(id)
)
```

**Indexes:** `idx_file_chunks_file_id` on `file_id`

---

### audit_logs

```sql
CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    query TEXT NOT NULL,
    response TEXT NOT NULL,
    response_plain TEXT,
    response_compressed INTEGER NOT NULL DEFAULT 0,
    provider TEXT,
    blocked INTEGER NOT NULL DEFAULT 0,
    ip TEXT,
    ip_type TEXT,
    ip_is_local INTEGER DEFAULT 0,
    ip_source TEXT,
    ip_original_value TEXT,
    api_key_value TEXT,
    api_key_timestamp TEXT,
    api_key_id TEXT,
    session_id TEXT,
    user_id TEXT,
    adapter_name TEXT,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    reasoning_tokens INTEGER,
    cached_prompt_tokens INTEGER,
    cost_usd DOUBLE PRECISION,
    input_rate_per_1m DOUBLE PRECISION,
    output_rate_per_1m DOUBLE PRECISION,
    pricing_source TEXT,
    usage_unit TEXT,
    usage_quantity REAL,
    call_type TEXT
)
```

**Indexes:**
- `idx_audit_logs_timestamp` on `timestamp`
- `idx_audit_logs_session_id` on `session_id`
- `idx_audit_logs_user_id` on `user_id`
- `idx_audit_logs_blocked` on `blocked`
- `idx_audit_logs_provider` on `provider`
- `idx_audit_logs_adapter_name` on `adapter_name`
- `idx_audit_logs_model` on `model`
- `idx_audit_logs_call_type` on `call_type`
- `idx_audit_logs_api_key_value` on `api_key_value`
- `idx_audit_logs_api_key_id` on `api_key_id`
- Best-effort `pg_trgm` GIN indexes (`idx_audit_logs_<column>_trgm`) on each of the free-text search columns (`provider`, `model`, `adapter_name`, `session_id`, `user_id`, `ip`, `api_key_value`, `query`, `response`, `response_plain`), created by `PostgresAuditStrategy` if the `pg_trgm` extension can be installed. Not load-bearing: `GET /admin/audit/events?q=...` always runs through a query bounded to the most recent rows regardless of whether these indexes exist or the planner chooses to use them — see `docs/roadmap/admin-api-security-hardening.md` (Phase 4).

`response_plain` (TEXT): always-plaintext copy of `response`, written **only** when `response_compressed` is true (NULL otherwise, so it costs nothing in the default, uncompressed configuration). Exists solely so `GET /admin/audit/events?q=...` can still substring-match a compressed response's text at the storage layer — a compressed `response` is base64-gzip, not literal text — and is never returned by `query_audit_logs()`/the admin API. `NULL` for rows written before v1.14; such rows are not response-text searchable until rewritten — no bulk backfill (see `docs/roadmap/admin-api-security-hardening.md` Phase 4).

`prompt_tokens`, `completion_tokens`, `total_tokens`, `reasoning_tokens`, `cached_prompt_tokens`, `cost_usd`, `input_rate_per_1m`, `output_rate_per_1m`, `pricing_source`, `usage_unit`, `usage_quantity`: token usage and cost tracking columns — see [`docs/sqlite-schema.md#audit_logs`](sqlite-schema.md#audit_logs) for the full field descriptions (identical semantics; `cost_usd`/`input_rate_per_1m`/`output_rate_per_1m` are `DOUBLE PRECISION` in Postgres vs. `REAL` in SQLite).

`api_key_value` (TEXT): masked API key used for the request. `api_key_id` (TEXT): the key's stable, non-secret document id, resolved at write time (best-effort; `NULL` for older rows or a failed lookup). Together they back the `api_key` group-by/filter dimension on the Costs tab, which resolves to `COALESCE(api_key_id, api_key_value)` — see [`docs/sqlite-schema.md#audit_logs`](sqlite-schema.md#audit_logs).

`call_type` (TEXT): coarse classification of the AI call this row represents — `chat` (text generation, the default), `embedding`, `image`, `video`, `audio`, or `document` (OCR). See [`docs/sqlite-schema.md#audit_logs`](sqlite-schema.md#audit_logs) for the full field description.

**Configuration:** set `internal_services.audit.storage_backend: "database"` (or `"postgres"` explicitly) in `config/config.yaml` — see [`docs/sqlite-schema.md#audit_logs`](sqlite-schema.md#audit_logs) for the full config block and response-compression details, which apply identically here.

---

### audit_admin_logs

Stores audit trail records for privileged operations on `/admin/*` and `/auth/*` endpoints.

```sql
CREATE TABLE IF NOT EXISTS audit_admin_logs (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT,
    actor_type TEXT NOT NULL,
    actor_id TEXT,
    actor_username TEXT,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    success INTEGER NOT NULL DEFAULT 0,
    ip TEXT,
    ip_type TEXT,
    ip_is_local INTEGER DEFAULT 0,
    ip_source TEXT,
    ip_original_value TEXT,
    user_agent TEXT,
    error_message TEXT,
    request_summary TEXT
)
```

**Indexes:**
- `idx_audit_admin_logs_timestamp` on `timestamp`
- `idx_audit_admin_logs_actor_id` on `actor_id`
- `idx_audit_admin_logs_event_type` on `event_type`
- `idx_audit_admin_logs_resource_type` on `resource_type`
- `idx_audit_admin_logs_success` on `success`
- Best-effort `pg_trgm` GIN indexes (`idx_audit_admin_logs_<column>_trgm`) on `event_type`, `action`, `actor_username`, `actor_id`, `path`, `resource_id`, `resource_type`, `ip` — same mechanism as `audit_logs` above; not load-bearing, search is always bounded regardless

See [`docs/sqlite-schema.md#audit_admin_logs`](sqlite-schema.md#audit_admin_logs) for field descriptions and the `admin_events` config block.

---

### feedback

```sql
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    user_id TEXT,
    feedback_type TEXT NOT NULL,
    adapter_name TEXT,
    comment TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
```

**Indexes:**
- `idx_feedback_message_session` (UNIQUE) on `(message_id, session_id)`
- `idx_feedback_session` on `session_id`
- `idx_feedback_type` on `feedback_type`
- `idx_feedback_adapter` on `adapter_name`

---

### system_state

Small durable key/value store for cross-process coordination state that must survive cache flushes and worker restarts — currently just the server pause flag set via `POST /admin/pause` / `POST /admin/resume` (see `server/services/pause_state.py`). Not a cache: rows here are never cleared on startup or by any cache-invalidation path.

```sql
CREATE TABLE IF NOT EXISTS system_state (
    id TEXT PRIMARY KEY,
    value INTEGER,
    value_text TEXT
)
```

**Fields:**
- `id` (TEXT, PK): Row key. Rows: `server_paused` (pause_state.py), `api_key_pepper_fingerprint:<collection>` (api_key_service.py), `chat_session_owners_migrated` (session_owner_migration.py: chat history may be served; `value_text` holds the cutover time)
- `value` (INTEGER): Boolean value for `server_paused` (1=true, 0=false). `NULL` for other rows.
- `value_text` (TEXT): String value for rows that aren't a boolean flag — currently the `ORBIT_API_KEY_PEPPER` fingerprint (first 16 hex chars of its SHA-256), used to detect pepper rotation across restarts; never the raw pepper itself. `NULL` for `server_paused`. Kept as a separate column rather than overloading `value` because Postgres's `INTEGER` column type rejects a hex string outright (unlike SQLite/MongoDB, which are schemaless/dynamically typed).

**Indexes:** none — the single-row PK lookup by `id` doesn't need one.

---

### cost_alert_deliveries

Cost budget thresholds that were passed, and the alerts to send for them. One
row per rule, period, threshold and transport, shared by all workers — see
`server/services/alert_delivery_store.py`. Not written yet: the background
evaluation that fills it is still to be built
(`docs/roadmap/cost-alerts-and-notifications.md`).

```sql
CREATE TABLE IF NOT EXISTS cost_alert_deliveries (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    period TEXT NOT NULL,
    period_start TEXT NOT NULL,
    threshold_percent DOUBLE PRECISION NOT NULL,
    transport TEXT NOT NULL,
    state TEXT NOT NULL,
    payload TEXT,
    attempts INTEGER NOT NULL,
    due_at TEXT,
    response_status INTEGER,
    error TEXT,
    changed_at TEXT NOT NULL
)
```

**Indexes:** none — see [`docs/sqlite-schema.md#cost_alert_deliveries`](sqlite-schema.md#cost_alert_deliveries) for field descriptions.

---

### adapter_reload_state

Durable generation counters for propagating `POST /admin/reload-adapters` / `POST /admin/reload-templates` across all `performance.workers` processes — see `server/services/adapter_reload_state.py`. Under multiple workers, a reload request only updates the one worker that served it; every worker polls this table every 5s and fully reloads locally when it sees a stale generation.

```sql
CREATE TABLE IF NOT EXISTS adapter_reload_state (
    id TEXT PRIMARY KEY,
    generation INTEGER
)
```

**Fields:**
- `id` (TEXT, PK): Row key. Two rows: `reload:adapter_config`, `reload:templates`
- `generation` (INTEGER): Monotonic counter, incremented by 1 on every successful reload of that kind

**Indexes:** none — the single-row PK lookup by `id` doesn't need one.

---

## Data Types

Field-level type/format conventions (ID format, timestamps, booleans, JSON columns) are identical to the SQLite backend — see [`docs/sqlite-schema.md#data-types`](sqlite-schema.md#data-types). The one Postgres-specific wrinkle is the `CURRENT_TIMESTAMP::TEXT` cast noted under `uploaded_files`/`file_chunks` above.

## Schema Migration

There is no runtime schema migration. `CREATE TABLE IF NOT EXISTS ...` runs for every table in `_schema` on every server startup, in `PostgresService._create_tables()` — safe to run repeatedly, and this is what creates any table missing from a database that predates it (e.g. on first boot). There is no column-level migration step: the schema defined in code is the only schema supported, and a database created by an older version must be recreated rather than upgraded in place.

## Maintenance

### Database Inspection

```bash
# Connect with psql
psql -h $INTERNAL_SERVICES_POSTGRES_HOST -p $INTERNAL_SERVICES_POSTGRES_PORT \
     -U $INTERNAL_SERVICES_POSTGRES_USERNAME -d $INTERNAL_SERVICES_POSTGRES_DB

# List all tables
\dt

# Show table schema
\d users

# Query data
SELECT * FROM users;
```

### Backup and Restore

```bash
# Backup
pg_dump -h $INTERNAL_SERVICES_POSTGRES_HOST -U $INTERNAL_SERVICES_POSTGRES_USERNAME \
        -d $INTERNAL_SERVICES_POSTGRES_DB -F c -f orbit_backup.dump

# Restore
pg_restore -h $INTERNAL_SERVICES_POSTGRES_HOST -U $INTERNAL_SERVICES_POSTGRES_USERNAME \
           -d $INTERNAL_SERVICES_POSTGRES_DB orbit_backup.dump
```

### Performance Considerations

PostgreSQL is the recommended backend for:
- Production and high-traffic deployments
- Multi-server / horizontally-scaled setups
- Applications with heavy `chat_history`/`audit_logs` growth, where PostgreSQL's indexing and concurrent-write handling outperform SQLite's single-writer model

For development, testing, or small single-server deployments, SQLite avoids the operational overhead of a separate database server — see [`docs/sqlite-schema.md`](sqlite-schema.md).

## Security

Password storage (PBKDF2, 600,000 iterations, SHA-256) and API key handling (hashed at rest, never plaintext) are identical across backends — see [`docs/sqlite-schema.md#security`](sqlite-schema.md#security). Additionally for Postgres:

- Use `sslmode` (`require` or stricter) in production rather than `prefer`/`disable`.
- Restrict database user permissions to only the schema Orbit needs; avoid using a Postgres superuser for the application connection.

## Version History

- **Unreleased**: Stored cost alerts (matches SQLite)
  - Added the `cost_alert_deliveries` table. It is created at startup, so existing databases need no manual step

- **v2.3.7** (2026-12-24): Hashed session tokens (matches SQLite v2.3.7; GHSA-v8m8-2f8v-rcqg)
  - `sessions.token` and `mfa_pending.token` now hold a SHA-256 hash. No schema change; existing sessions stop working and users sign in again

- **Unreleased**: Single-use TOTP codes (matches SQLite; GHSA-9pqm-3gq6-v9cw)
  - Added the `mfa_used_totp` table. It is created at startup, so existing databases need no manual step

- **v2.3.3** (2026-12-18): Authorization version (matches SQLite v2.3.3; GHSA-gv84-pf58-vjf8)
  - Added `users.authz_version` and `sessions.authz_version`. A role change increments the user's version in the same write; a session stores the version it was created under and is rejected once they differ. Delegated user-management changes apply only while the target still has the version they were checked against
  - Existing databases can be upgraded in place, without losing data: `ALTER TABLE users ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;` and `ALTER TABLE sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;` Until both columns exist, the server logs these statements and refuses logins and sessions

- **v2.3** (unreleased): Session owner records (breaking change; matches SQLite v2.3; `docs/roadmap/complete/session-ownership-keyless-lanes.md` §1)
  - Added the `chat_session_owners` table (unique `session_id`) and the `chat_history.owner_epoch`, `owner_seq`, `message_key`, `edit_id` and `edit_keys` columns, with index `idx_chat_history_session_id_owner_epoch_owner_seq`; see the SQLite v2.3 entry for the write-authorization change
  - New `DatabaseService.find_one_and_update()` (single `UPDATE ... RETURNING *` statement) for the atomic sequence reservation
  - Reads are authorized and filtered by the owner record for keyed and keyless callers alike; see the SQLite v2.3 entry
  - Deletes start a new epoch on the owner record before removing rows (the cascade is limited to threads and generation memory the epoch bump covered), and edits are copy-on-write versions committed under one reservation; `delete_messages_beyond_token_budget()` now cuts by timestamp alone so a message's versions are trimmed together. See the SQLite v2.3 entry
  - No startup migration — per the v2.0 clean-schema policy, a database created before this version must be recreated or migrated out-of-band
  - No in-place upgrade: a database created before this version must be recreated. On a pre-v2.3 `chat_history` table (detected via `information_schema.columns`) chat history is unavailable (503) and the log says to recreate the database. A new database gets the session-owner cutover marker (`system_state` row `chat_session_owners_migrated`) at first start; see the SQLite v2.3 entry
- **v2.2** (2026-10-20): `uploaded_files` stops writing the raw API key (breaking change; matches SQLite v2.2; GHSA-mqqp-549x-j92q)
  - `FileMetadataStore.record_file_upload()` no longer writes `uploaded_files.api_key`; only `api_key_hash` is persisted for new uploads. `api_key` is now nullable (was `NOT NULL`)
  - All ownership checks (`FileProcessingService.get_file()`/`delete_file()`/`reprocess_file()`, and the `/api/files/*` routes) now compare via the new `FileMetadataStore.verify_ownership()` helper (HMAC hash + constant-time compare) instead of equality against the raw stored key
  - No startup migration — per the v2.0 clean-schema policy, a database created before this version must be recreated. A pre-v2.2 row keeps its plain-text `api_key` value until the table is recreated
- **v2.1** (2026-10-06): `system_state.value_text` column (breaking change; matches SQLite v2.1)
  - Added `system_state.value_text` (TEXT) so `api_key_service.py` can persist the `ORBIT_API_KEY_PEPPER` fingerprint without colliding with `value`'s `INTEGER` type, which rejected it with `invalid input syntax for type integer` on every reload/restart
  - No startup migration — per the v2.0 clean-schema policy, a database created before this version must be recreated
- **v2.0** (2026-10-04): Runtime schema migrations removed (breaking change; matches SQLite v2.0)
  - `PostgresService` no longer runs `_migrate_table_schema` (the startup `ADD COLUMN IF NOT EXISTS` pass) — `CREATE TABLE IF NOT EXISTS` now defines the full, current schema and is the only startup DDL step
  - Dropped the legacy `api_keys.api_key` column (and its `idx_api_keys_api_key` index); `api_keys.api_key_hash` is now `NOT NULL` and the sole lookup key. `ApiKeyService` no longer has a plaintext-key fallback path or a legacy-expiration backfill
  - **This is a clean-schema release, not an in-place upgrade path**: a database created by a version before this one must be recreated (or migrated out-of-band) rather than started against this version
- **v1.14** (2026-10-02): Audit free-text search pushed into the datastore (Phase 4 of Admin/API-Key Hardening; matches SQLite v1.24)
  - Added `audit_logs.response_plain` — an always-plaintext copy of `response`, written only when `response_compressed` is true, used only so a compressed response stays searchable (never returned by `query_audit_logs()`)
  - `GET /admin/audit/events?q=...` now matches `q` as a literal substring at the storage layer instead of oversampling rows into Python; see the `audit_logs` Indexes note above and `docs/roadmap/admin-api-security-hardening.md` (Phase 4)
  - Created/applied on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS`); no manual migration step needed. **No bulk backfill** of `response_plain` for pre-existing compressed rows
- **v1.13** (2026-10-02): `uploaded_files` ownership keyed by API-key hash, not the raw key (matches SQLite v1.23)
  - Added `uploaded_files.api_key_hash` (HMAC-SHA256 of the raw key, via `hash_api_key()`) and its index `idx_uploaded_files_api_key_hash`; see the SQLite v1.23 entry for the full explanation
  - Created/applied on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS` / `create_index`); no manual migration step needed. **No bulk backfill** of pre-existing rows — see the SQLite v1.23 entry's gap note
- **v1.12** (2026-09-27): API keys are no longer stored in plaintext (matches SQLite v1.22)
  - Added `api_keys.api_key_hash` (HMAC-SHA256 of the raw key) and `api_keys.key_suffix` (last 6 chars, for masked admin-panel display only), plus a unique index `idx_api_keys_api_key_hash`; see the SQLite v1.22 entry for the full explanation, lazy-migration behavior, and affected services (`QuotaService`, `ThrottleMiddleware`, `AuditService`)
  - Created/applied on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS` / `create_index`); no manual migration step needed
- **v1.11** (2026-09-14): Bounded chat-history session-list and cleanup queries (matches SQLite v1.21)
  - No new columns. Added two indexes on `chat_history`: `idx_chat_history_user_id_timestamp_id` and `idx_chat_history_session_id_timestamp_id`; see the SQLite v1.21 entry for details
  - Created on existing databases through the additive startup migration (`create_index` runs idempotently on every startup)
- **v1.10** (2026-09-05): API key expiration (matches SQLite v1.20)
  - Added `api_keys.expires_at`, `api_keys.expiration_policy`, `api_keys.expiration_justification`; see the SQLite v1.20 entry for details
  - Created on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS`); MongoDB is schemaless and needs no migration
- **v1.9** (2026-09-04): Admin IP allowlisting (matches SQLite v1.19)
  - Added the `admin_ip_rules` table and its unique index `idx_admin_ip_rules_cidr` on `(cidr)`; see the SQLite v1.19 entry for details
  - Created on existing databases via `CREATE TABLE IF NOT EXISTS` / `CREATE UNIQUE INDEX IF NOT EXISTS` on startup

- **v1.8** (2026-09-03): Session monitoring (matches SQLite v1.18)
  - Added `sessions.ip_address`, `sessions.user_agent`, and `sessions.last_seen_at`. New `sessions.manage` RBAC permission and self-service/admin session list-and-revoke routes; see the SQLite v1.18 entry for details
  - Created on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS`); MongoDB is schemaless and needs no migration

- **v1.7** (2026-09-01): Durable local account lockout (matches SQLite v1.17)
  - Added `users.failed_login_attempts`, `users.last_failed_login_at`, and `users.locked_until` for durable configurable lockout of local-password accounts. External identities do not use this state.
  - Created on existing databases through the additive startup migration (`ADD COLUMN IF NOT EXISTS`); MongoDB is schemaless and needs no migration.

- **v1.6** (2026-08-26): External-identity pre-clearing (allowlist) (matches SQLite v1.16)
  - Added the `user_allowlist` table and its unique index `idx_user_allowlist_entry_type_pattern` on `(entry_type, pattern)` — pattern-based approval of external (Entra/Auth0) identities. Columns are identical to `user_blacklist`; the semantics are inverted (empty = deny, deletion withdraws access). See `docs/authentication.md`
  - Created automatically on existing databases via `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` on startup — no manual migration needed
  - **Behavior change on upgrade**: `auth.providers.access_control` defaults to `allowlist`, which denies existing external users that no rule covers. See the SQLite v1.16 entry for the rollout path
- **v1.5** (2026-08-21): Stable API key identity for cost aggregation (matches SQLite v1.14)
  - Added `audit_logs.api_key_id` and index `idx_audit_logs_api_key_id`. The `api_key` group-by/filter dimension now resolves to `COALESCE(api_key_id, api_key_value)`
  - Created automatically on existing databases via `ADD COLUMN IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` on startup
- **v1.4** (2026-08-21): Cost aggregation by API key (matches SQLite v1.13)
  - Added index `idx_audit_logs_api_key_value`, backing the `api_key` group-by dimension on `GET /admin/observability/usage`. No column change — `api_key_value` was already recorded
  - Created automatically on existing databases via `CREATE INDEX IF NOT EXISTS` on startup
- **v1.3** (2026-08-15): Doc sync with SQLite v1.10–v1.12
  - Documented `user_blacklist` table (identity denial rules)
  - Updated `api_keys` CREATE TABLE and field descriptions to include `allowed_user_ids` and `allowed_emails` (matches SQLite v1.10/v1.11)
  - Updated `audit_logs` CREATE TABLE and field descriptions to include `cached_prompt_tokens` (matches SQLite v1.12)
- **v1.2** (2026-08-02): Doc sync with SQLite v1.6–v1.9
  - Corrected `chat_history` CREATE TABLE and indexes to include `api_key_hash` / `idx_chat_history_api_key_hash` (matches SQLite v1.8)
  - Corrected `conversation_threads` index list to include `idx_conversation_threads_owner` (matches SQLite v1.8)
  - Corrected `audit_logs` CREATE TABLE to include the token/cost columns (`prompt_tokens`, `completion_tokens`, `total_tokens`, `reasoning_tokens`, `cost_usd`, `input_rate_per_1m`, `output_rate_per_1m`, `pricing_source`) and usage columns (`usage_unit`, `usage_quantity`) (matches SQLite v1.6/v1.7); `call_type` was already documented (matches SQLite v1.9)
  - These columns/indexes were already present in `PostgresService`'s code-level schema; this doc had simply fallen out of sync with it
- **v1.1** (2026-07-22): Multi-worker adapter reload coordination state
  - Added `adapter_reload_state` table (matches SQLite v1.5)
- **v1.0** (2026-07-22): Initial PostgreSQL backend documentation
  - Schema matches SQLite v1.4, including `system_state`
  - See [`docs/sqlite-schema.md#version-history`](sqlite-schema.md#version-history) for the full per-table history, since both backends have shared the same schema since PostgreSQL support was added
