# SQLite Database Schema

This document describes the SQLite database schema used by Orbit when configured with the SQLite backend.

## Overview

Orbit uses SQLite as an alternative backend to MongoDB for data persistence. The SQLite database contains the following tables:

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

## Database File Location

The database file location is configured in `config/config.yaml`:

```yaml
internal_services:
  backend:
    type: "sqlite"
    sqlite:
      database_path: "orbit.db"  # Default: orbit.db in project root
```

## Tables

### users

Stores user account information for authentication.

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

**Fields:**
- `id` (TEXT, PK): Unique user ID (UUID)
- `username` (TEXT, UNIQUE): Username for login. For externally-authenticated users this is the synthetic `"{provider}:{external_id}"` key (e.g. `entra:<sub>`, `auth0:<sub>`)
- `password` (TEXT): Hashed password (PBKDF2). Externally-authenticated users store a random unusable hash — they can only sign in through their identity provider
- `role` (TEXT): Primary user role (e.g., "admin", "user")
- `roles` (TEXT): JSON array of additional roles assigned to the user (optional)
- `active` (INTEGER): Whether user is active (1=active, 0=inactive)
- `created_at` (TEXT): ISO format timestamp of account creation
- `last_login` (TEXT): ISO format timestamp of last login
- `provider` (TEXT): External identity provider that authenticated the user (`entra` or `auth0`); `NULL` for built-in username/password users
- `external_id` (TEXT): The provider's immutable subject (`sub`) claim; `NULL` for built-in users
- `email` (TEXT): Email/`preferred_username` claim captured from the provider (for display/audit); `NULL` for built-in users
- `failed_login_attempts` (INTEGER): Consecutive failed local-password attempts. Reset after a successful local login or a configured inactive-failure window; `0` for external identities
- `last_failed_login_at` (TEXT): ISO timestamp of the most recent failed local-password attempt; `NULL` until one occurs
- `locked_until` (TEXT): ISO timestamp until which a local-password account is rejected before PBKDF2 verification; `NULL` when not locked. Lockouts expire automatically
- `authz_version` (INTEGER): Incremented in the same write as every role change. Sessions created under an earlier version are rejected

**Indexes:**
- `idx_users_username` on `username`

> **External identity providers.** The `provider`, `external_id`, and `email` columns support just-in-time provisioning of users who authenticate via Microsoft Entra ID or Auth0 (see `docs/authentication.md`). They are nullable. Uniqueness of external users is enforced through the existing `UNIQUE(username)` index using the `provider:external_id` username.

---

### sessions

Stores active user sessions for authentication.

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

**Fields:**
- `id` (TEXT, PK): Unique session ID (UUID)
- `token` (TEXT, UNIQUE): SHA-256 hash of the session token; the token itself is never stored
- `user_id` (TEXT): ID of the user this session belongs to
- `username` (TEXT): Username for quick reference
- `expires` (TEXT): ISO format timestamp when session expires
- `created_at` (TEXT): ISO format timestamp of session creation
- `ip_address` (TEXT, nullable): Source IP captured at login, via the same `extract_ip` helper (and trusted-proxy config) used by the rate-limit middleware. `NULL` for sessions created before v1.18 or by a caller with no request context
- `user_agent` (TEXT, nullable): Client `User-Agent` header captured at login. `NULL` under the same conditions as `ip_address`
- `last_seen_at` (TEXT, nullable): ISO format timestamp of the session's last successful token validation, set at creation and refreshed thereafter, throttled to at most once per 60 seconds so authenticated traffic doesn't turn into a write per request. `NULL` for sessions created before v1.18, until their first post-upgrade validation
- `mfa_verified_until` (TEXT, nullable): ISO format timestamp recorded when this session completed a second factor. `NULL` for a session created without 2FA (2FA disabled, or the account has none enrolled)
- `authz_version` (INTEGER): The user's `authz_version` when this session was created. Token validation rejects the session once the user's version differs (its roles changed)

**Indexes:**
- `idx_sessions_token` on `token`
- `idx_sessions_expires` on `expires`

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

**Fields:**
- `id` (TEXT, PK): Unique row ID (UUID)
- `user_id` (TEXT, UNIQUE): The enrolled user
- `totp_secret_encrypted` (TEXT): The TOTP secret, AES-256-GCM encrypted at rest (`server/services/file_storage/encryption.py`, keyed from `ORBIT_MFA_ENCRYPTION_KEY`) with the user id bound as associated data
- `enabled` (INTEGER): Whether enrollment has been confirmed (1) or is still pending a first valid code (0)
- `recovery_codes_hashed` (TEXT, nullable): JSON array of `{hash, consumed}` objects — one-time recovery codes, SHA-256 hashed, each usable exactly once. Populated on confirmation
- `remembered_devices` (TEXT, nullable): JSON array of `{hash, expires_at}` objects — "remember this device" tokens (SHA-256 hashed) that let a recognized device skip the second factor until they expire
- `created_at` (TEXT): ISO format timestamp of enrollment start
- `enabled_at` (TEXT, nullable): ISO format timestamp of confirmation; `NULL` while pending

**Indexes:**
- `idx_user_mfa_user_id` unique on `user_id` — created by `AuthService.initialize()`

---

### mfa_pending

Short-lived intermediate tokens for a login that has passed its password check and is awaiting its second factor.

```sql
CREATE TABLE IF NOT EXISTS mfa_pending (
    id TEXT PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires TEXT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): Unique row ID (UUID)
- `token` (TEXT, UNIQUE): SHA-256 hash of the intermediate token returned by `POST /auth/login`, submitted back to `POST /auth/login/2fa` — carries no session capabilities
- `user_id` (TEXT): The user awaiting second-factor verification
- `created_at` (TEXT): ISO format timestamp of the password check
- `expires` (TEXT): ISO format timestamp after which the pending login must be restarted (5 minutes)

**Indexes:**
- `idx_mfa_pending_token` unique on `token` — created by `AuthService.initialize()`

---

### mfa_used_totp

TOTP time steps each user has already used, so a code is accepted only once.

```sql
CREATE TABLE IF NOT EXISTS mfa_used_totp (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    time_step INTEGER NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): `<user_id>:<time_step>`; a second use of the same code fails on this key
- `user_id` (TEXT): The user who submitted the code
- `time_step` (INTEGER): The code's 30-second step since the Unix epoch. Old steps are deleted when the user's next code is accepted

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

**Fields:**
- `id` (TEXT, PK): Unique rule ID (UUID)
- `pattern` (TEXT): Lowercased match pattern; `*` and `?` are wildcards (e.g. `*@spam-domain.com`)
- `entry_type` (TEXT): Identity field the pattern matches — `email`, `user_id`, or `username`
- `reason` (TEXT, nullable): Free-text operator note
- `created_by` (TEXT, nullable): Username of the administrator who added the rule
- `created_at` (TEXT): ISO format timestamp of rule creation

**Indexes:**
- `idx_user_blacklist_entry_type_pattern` unique on `(entry_type, pattern)` — created by
  `AuthService.initialize()` via `create_index` rather than declared in the backend's
  `_indexes` map, so MongoDB gets the same constraint (it never reads those SQL definitions)

---

### user_allowlist

Stores pattern-based rules that **pre-clear external identities** (Entra ID /
Auth0) before ORBIT will provision them an account. The mirror image of
`user_blacklist`: identical columns and matching semantics, opposite meaning.

`UserAllowlistService` subclasses `UserBlacklistService`, overriding only the
collection name, config key, and label — which is why the two tables are
column-for-column identical.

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

**Fields:**
- `id` (TEXT, PK): Unique rule ID (UUID)
- `pattern` (TEXT): Lowercased match pattern; `*` and `?` are wildcards (e.g. `*@corp.example.com`)
- `entry_type` (TEXT): Identity field the pattern matches — `email`, `user_id`, or `username`. For external users the stored username is `"{provider}:{external_id}"`, so `username` with `auth0:abc*` clears by provider subject
- `reason` (TEXT, nullable): Free-text operator note (why this identity is approved)
- `created_by` (TEXT, nullable): Username of the administrator who added the rule
- `created_at` (TEXT): ISO format timestamp of rule creation

**Indexes:**
- `idx_user_allowlist_entry_type_pattern` unique on `(entry_type, pattern)` — created by
  `AuthService.initialize()` via `create_index`, same rationale as the blacklist index.
  The constraint is *per table*, so the same pattern may exist in both rule sets

**Semantics that differ from `user_blacklist`** (see `docs/authentication.md`):

| | `user_blacklist` | `user_allowlist` |
|---|---|---|
| No rows | blocks nobody | admits nobody, when enforcing |
| Applies to | every identity, local and external | rows with `users.provider` set only |
| Adding a row | denies; revokes matching sessions | grants; revokes nothing |
| Deleting a row | restores access; no revocation | **withdraws** access; revokes sessions |

Enforcement is gated on `auth.providers.access_control` (`allowlist`, the
default, or `open`) **and** on `auth.providers.enabled` — with no external
provider configured there are no external identities to gate, so the table is
inert. An empty table under `allowlist` mode denies every external login, which
is what makes the control fail closed. Identities listed in
`auth.providers.admin_sso.admin_users` are cleared implicitly and need no row
here. Deny is evaluated first, so a `user_blacklist` row always wins.

---

### identity_rule_locks

A single row, claimed while a `user_blacklist` or `user_allowlist` rule is being
edited or removed, so that permission checks and writes from different workers
don't interleave.

```sql
CREATE TABLE IF NOT EXISTS identity_rule_locks (
    id TEXT PRIMARY KEY,
    token INTEGER NOT NULL,
    expires_at TEXT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): Always `identity_rules`
- `token` (INTEGER): Increases with every claim. A rule edit or removal is applied only if its own token is still the current one, so a request that stalled past `expires_at` can't write after another took over
- `expires_at` (TEXT): ISO format timestamp after which another writer may claim the lock. Set to 1970 on release; otherwise a crashed worker's lock expires after 60 seconds

---

### admin_ip_rules

Stores CIDR ranges permitted to reach `/admin/*` and the admin-scoped
`/auth/*` routes (user management, blacklist/allowlist, session revocation,
this table's own management routes) — a defense-in-depth control independent
of identity, gated by `AdminIpAllowlistMiddleware`. Not the same control as
`user_allowlist` above, which gates *who* may be provisioned an account at
all; this gates *where* the admin surface can be reached from.

```sql
CREATE TABLE IF NOT EXISTS admin_ip_rules (
    id TEXT PRIMARY KEY,
    cidr TEXT NOT NULL,
    reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): Unique rule ID (UUID)
- `cidr` (TEXT): Normalized IP address or CIDR range (e.g. `10.0.0.0/8`, `203.0.113.4/32`)
- `reason` (TEXT, nullable): Free-text operator note (why this range is allowed)
- `created_by` (TEXT, nullable): Username of the administrator who added the rule
- `created_at` (TEXT): ISO format timestamp of rule creation

**Indexes:**
- `idx_admin_ip_rules_cidr` unique on `(cidr)` — created by `AuthService.initialize()`
  via `create_index`

The effective allowed set is the union of this table and the static
`auth.admin_ip_allowlist.default_ranges` config list, so a deployment can
start with a config-only allowlist and grow into DB-managed rules without a
breaking change. The control is opt-in (`auth.admin_ip_allowlist.enabled:
false` by default) and, unlike `user_blacklist`/`user_allowlist`, an empty
table plus empty `default_ranges` under `enabled: true` denies every non-loopback
request outright — loopback (127.0.0.1/::1) is always exempt regardless of
configuration, so `orbit` CLI commands run on the server itself are never
locked out. See `docs/authentication.md`.

---

### api_keys

Stores API keys for authentication and adapter configuration.

**API keys are never stored in plaintext.** Only an HMAC-SHA256 hash of the
key (peppered with `ORBIT_API_KEY_PEPPER` / `api_keys.hash_pepper`) is
persisted, in `api_key_hash`; the raw key is shown to the admin once, at
creation time, in the API response, and never again. See
[`hash_api_key()` in `api_key_service.py`](../server/services/api_key_service.py)
and the Security section below.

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

**Fields:**
- `id` (TEXT, PK): Unique API key ID (UUID)
- `api_key_hash` (TEXT, UNIQUE, NOT NULL): HMAC-SHA256 of the raw key (see `hash_api_key()`), used for every lookup — validation, quota, rename, deactivate/delete. The raw key itself is never stored.
- `key_suffix` (TEXT, nullable): Last 6 characters of the raw key, kept only so the admin panel can display a masked identifier (`***xxxx`) and so cost/usage labels can be resolved, without ever reading a plaintext key back out of storage.
- `client_name` (TEXT): Name of the client/application
- `notes` (TEXT): Optional notes about the API key
- `active` (INTEGER): Whether key is active (1=active, 0=inactive)
- `created_at` (TEXT): ISO format timestamp of creation
- `adapter_name` (TEXT): Associated adapter name (optional)
- `system_prompt_id` (TEXT): Associated system prompt ID (optional)
- `quota_daily_limit` (INTEGER): Optional per-key daily quota override
- `quota_monthly_limit` (INTEGER): Optional per-key monthly quota override
- `quota_throttle_enabled` (INTEGER): Optional per-key throttling override (1=true, 0=false)
- `quota_throttle_priority` (INTEGER): Optional per-key throttling priority override
- `allowed_user_ids` (TEXT): JSON-encoded array of ORBIT `users.id` values permitted to use this key. `NULL`/empty = unrestricted (any valid key works, current behavior). Matched against the authenticated caller's internal user id, which for external Entra/Auth0 users is assigned on first JIT-provisioned login (see `users.provider`/`external_id`)
- `allowed_emails` (TEXT): JSON-encoded array of normalized email addresses permitted to use this key before the user has logged in. A caller matching either this list or `allowed_user_ids` is authorized. Entries are lowercased and retained after login; an IdP email change will no longer match, so use user-ID restrictions for durable sensitive access.
- `expires_at` (TEXT): ISO format UTC timestamp after which the key is rejected (`now >= expires_at`), checked before adapter resolution, allowlists, and quotas. `NULL` only for a `non_expiring_exception` policy. New keys default to `created_at + api_keys.default_lifetime_days` (90) and may not exceed `api_keys.max_lifetime_days` (365) from creation.
- `expiration_policy` (TEXT): One of `managed` (normal expiring key) or `non_expiring_exception` (explicit admin-approved, requires `expiration_justification`)
- `expiration_justification` (TEXT): Required, non-empty justification recorded for a `non_expiring_exception`; `NULL` otherwise

**Indexes:**
- `idx_api_keys_api_key_hash` (UNIQUE) on `api_key_hash`

**Quota/throttle keying:** `QuotaService` and `ThrottleMiddleware` key their Redis/cache counters and their lookups against this table by `api_key_hash` (computed from the raw key at request time), never by the raw key itself — see `services/quota_service.py` and `middleware/throttle_middleware.py`.

---

### system_prompts

Stores system prompts used for chat completions.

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

**Fields:**
- `id` (TEXT, PK): Unique prompt ID (UUID)
- `name` (TEXT, UNIQUE): Unique name for the prompt
- `prompt` (TEXT): The actual prompt text
- `version` (TEXT): Version identifier
- `created_at` (TEXT): ISO format timestamp of creation
- `updated_at` (TEXT): ISO format timestamp of last update

**Indexes:**
- `idx_system_prompts_name` on `name`

---

### tool_skills

Stores database-authored procedural `SKILL.md`-style playbooks for MCP tool
calling. These are managed through `/admin/skills` and the Tool Skills admin
tab. At runtime, an enabled database skill with the same `name` as a
file-authored skill overrides the file version; the file is not modified.
See `docs/roadmap/mcp-tool-skills.md`.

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

**Fields:**
- `id` (TEXT, PK): Unique skill ID (UUID)
- `name` (TEXT, UNIQUE): Stable lowercase slug used for routing and database-over-file precedence
- `description` (TEXT): Short catalog description shown to the model
- `mcp_tools` (TEXT): JSON-encoded list of case-sensitive `fnmatch` patterns for namespaced MCP tools (for example, `business-sample__*`)
- `body` (TEXT): Full trusted procedural playbook body, capped at 24 KB of UTF-8 data by the service
- `enabled` (INTEGER): Whether the skill participates in matching (1=true, 0=false)
- `version` (TEXT, nullable): Optional author-supplied version label
- `priority` (INTEGER): Higher values sort first and receive preference under the per-turn injection budget
- `created_at` / `updated_at` (TEXT): ISO-format creation and last-update timestamps

The service also limits names to 64 characters, descriptions to 500, and each
skill to 64 `mcp_tools` patterns of 256 characters each. At most 10,000 rows
may be enabled at once; disabled drafts may be stored beyond that limit.

**Indexes:**
- `idx_tool_skills_name` unique on `name`

---

### chat_history

Stores chat message history.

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

**Fields:**
- `id` (TEXT, PK): Unique message ID (UUID)
- `session_id` (TEXT): Session identifier for grouping messages
- `role` (TEXT): Message role ("user", "assistant", "system")
- `content` (TEXT): Message content
- `timestamp` (TEXT): ISO format timestamp of message
- `user_id` (TEXT): Optional user ID
- `api_key` (TEXT): Optional API key used, stored **masked** (`...` + last 6 characters, via `mask_api_key`). Display/audit only — never use it for authorization
- `api_key_hash` (TEXT): Hex-encoded SHA-256 of the full API key that created the message (via `hash_api_key`). This is the session-ownership binding enforced on deletion; see **Session ownership** below. `NULL` for rows written before v1.8
- `metadata_json` (TEXT): JSON-encoded metadata
- `message_hash` (TEXT): Hash for deduplication
- `token_count` (INTEGER): Token count for the message (used for conversation history management)
- `owner_epoch` (INTEGER): The session owner record's `epoch` at the moment this row's write reserved its sequence number (see [`chat_session_owners`](#chat_session_owners)). `NULL` on rows written by a pre-v2.3 server
- `owner_seq` (INTEGER): The sequence number this row's write reserved on the owner record. Together with `owner_epoch` it decides which rows a session's current owner can see. `NULL` on rows written by a pre-v2.3 server
- `message_key` (TEXT): Id of the logical message this row is a version of, for edits stored as new rows. `NULL` on a message's first version, whose logical id is its own `id`
- `edit_id` (TEXT): On a version row, the edit that stored it (`<epoch>:<last reserved seq>`). An edit+regenerate stores a prompt and a reply version under one `edit_id`. `NULL` on first versions
- `edit_keys` (TEXT): On a version row, JSON-encoded list of the `message_key`s every version of the same edit carries. Reads use it to show an edit only once all its versions are stored. `NULL` on first versions

**Indexes:**
- `idx_chat_history_session` on `(session_id, timestamp)`
- `idx_chat_history_user` on `(user_id, timestamp)`
- `idx_chat_history_timestamp` on `timestamp`
- `idx_chat_history_api_key` on `api_key`
- `idx_chat_history_api_key_hash` on `(session_id, api_key_hash)`
- `idx_chat_history_hash` (UNIQUE) on `(session_id, message_hash)`
- `idx_chat_history_session_id_timestamp_token_count` on `(session_id, timestamp, token_count)` — rolling-window token queries
- `idx_chat_history_user_id_timestamp_id` on `(user_id, timestamp, id)` — backs `find_user_session_summaries()`'s per-user grouped query and its `timestamp DESC, id DESC` latest-message ranking (see below)
- `idx_chat_history_session_id_timestamp_id` on `(session_id, timestamp, id)` — backs `delete_messages_beyond_token_budget()`'s `timestamp DESC, id DESC` budget walk and its `DELETE ... RETURNING` boundary delete (see below)
- `idx_chat_history_session_id_owner_epoch_owner_seq` on `(session_id, owner_epoch, owner_seq)` — the per-session visibility filter

**Bounded session-list and cleanup queries:**

`ChatHistoryService.get_user_sessions()` and the rolling-window cleanup that runs after each turn (`_cleanup_excess_messages()`) are both computed and paginated/bounded entirely in the database, rather than fetching every message for a user or session into Python first — see `docs/roadmap/chat-history-bounded-aggregation-queries.md`.

- `DatabaseService.find_user_session_summaries()` groups messages by `session_id` (filtered to `user_id`), computing `message_count`, `first_activity` (`MIN(timestamp)`), `last_activity` (`MAX(timestamp)`), and — only when `include_summary=True` — the latest message's `content`/`role` via a window function ranked `timestamp DESC, id DESC` per session. Session groups are ordered `last_activity DESC, session_id ASC` with `LIMIT`/`OFFSET` applied in SQL before returning.
- `DatabaseService.delete_messages_beyond_token_budget()` walks a session's messages newest-to-oldest (`timestamp DESC, id DESC`), accumulating `token_count` (estimating `max(1, LENGTH(content) / 3)` for legacy `NULL` rows) until the adapter's token budget is exceeded, then deletes that message and everything older — every row with a timestamp at or before the boundary's, so all versions of a message (which share its timestamp) are trimmed together (v2.3) — in a single `DELETE ... RETURNING` statement — the returned rows are the sole source of `deleted_count`/`tokens_removed`, so a concurrent writer touching the same session between boundary detection and the delete can never make the reported token total describe a different set of rows than what was actually deleted.

**Session ownership:**

`DELETE /admin/chat-history/{session_id}` and `DELETE /admin/conversations/{session_id}` are authenticated by `X-API-Key` but are *not* admin-gated, so a valid key must additionally be proven to own the session it targets; validating that a key is merely active is not sufficient — without this check any tenant's key can delete any other tenant's session (cross-tenant IDOR). Since v2.3 both are decided by the session's [`chat_session_owners`](#chat_session_owners) record, not by its rows:

1. `add_message()` refuses to append to a session the caller does not own, raising `SessionOwnershipError`. This applies to keyless callers too: a keyless caller cannot write into a keyed session, nor a keyed caller into a keyless one. This also prevents the victim's history being pulled into the attacker's LLM context, and it means a caller can never manufacture ownership by planting a row.
2. `clear_conversation_history()` applies the same access rules, then deletes by **starting a new epoch** under the same owner: one atomic conditional update `{session_id, owner, epoch: E} → {epoch: E+1, seq: 0, inherited: []}`. That makes every stored row invisible at once — and with them every thread created from those messages, and the generation memory of that owner and epoch — and matches nothing, deleting nothing, if an ownership change or another delete landed since the caller was authorized. Only then is the data covered by the bump physically removed: rows stamped at or before epoch `E` (and unstamped rows), the threads whose parent message is among them (with their datasets, files, thread-session messages and generation memory), and generation memory stored under the old owner and epoch. Rows, threads and generation memory the owner creates in the new epoch meanwhile are left alone. A mismatch returns HTTP 403 and deletes nothing. The owner keeps using the session id afterwards. The route still requires an API key; a session without an owner record and without rows is new, and deleting it removes nothing, threads included.
3. `clear_session_history()` (not caller-initiated) starts a new epoch for whoever owns the session, then removes the rows it made invisible.

The ownership check fails closed — a database error during the lookup denies the deletion rather than falling through to it.

**Reads are gated by the owner record (v2.3).** `session_id` is client-supplied, so an unauthorized *read* would replay another tenant's conversation into the caller's LLM prompt. Since v2.3 reads use the [`chat_session_owners`](#chat_session_owners) access rules, for keyed and keyless callers alike: a keyless caller (`api_keys.enabled: false`, or the `allow_default` lane) can read only `keyless` sessions, and is refused on a keyed session whatever the key settings say. Authorization happens **before context retrieval**, and again **at fetch time**:

- `PipelineChatService.authorize_session_access()` is called from the route before dispatch and raises **403** for a foreign, orphaned (history without an owner record) or `denied` session. It is no longer skipped when the request has no API key. It must run at the route layer because `process_chat_stream` is an async generator — a rejection raised inside it would surface only after the response had begun.
- `ConversationHistoryHandler.get_context()` re-checks and raises `SessionOwnershipError`, as defence in depth for any read path that skips the gate. It deliberately does **not** downgrade this to an empty result: empty context would hide the authorization failure while still letting the caller drive a turn against another tenant's session id.
- **Fetch-time enforcement.** `get_context_messages()`, `get_conversation_history()` and `get_visible_message()` take the caller's key, read the owner record at fetch time, apply the access rules, and query rows with the visibility filter built from that same snapshot: rows stamped in the record's current `epoch` up to its `seq`, plus any `inherited` ranges. Visibility never depends on the caller's key hash. Authorizing up front is not enough on its own: a session can be claimed by someone else between the check and the fetch. A reader whose snapshot shows no record queries nothing; one whose snapshot shows another owner is refused. Rows without `owner_epoch` (written by a pre-v2.3 worker) are invisible to everyone
- **Edits are copy-on-write (v2.3).** Regenerate and edit+regenerate (`add_conversation_turn(..., regenerate_of_message_id=...)`) never update a stored row: each new text is inserted as a new row with the message's `message_key`, keeping its original timestamp (so the message keeps its place, and all its versions share one timestamp), reserved and stamped like any insert, with a `message_hash` unique per reservation so versions never collide on the dedup index. An edit is authorized against the owner record and reserves under the snapshot it was authorized with, with one reservation covering both the prompt and the reply version, so they commit together: an edit from a caller that is no longer the owner stores nothing, one reserved before an ownership change stays in the old epoch (both halves) below anything the new owner writes, and of two concurrent edits one wins both halves. After inserting, an edit checks that the message it versioned still exists; if cleanup removed it meanwhile, its (never visible) versions are removed again and the edit is stored as a new turn. Messages keep their ids: reads return a version under its logical id (`message_key`), and any version's id resolves to the message's current version
- **Which versions count.** Reads resolve versions from one read of the session's visible rows, and a version counts only if (a) its message's first version (`id = message_key`) is among them, so a version can never recreate a message removed by trimming, retention or a delete, even one stored by an edit racing that cleanup or left by a worker that died; and (b) every other message of its edit (`edit_keys`) has its version of that edit (`edit_id`) among them, unless that message itself is gone, so a read between an edit's inserts shows the previous prompt and reply, never half of the edit. The chosen rows are then loaded together with their first versions, and a version whose first version is gone by then is dropped. Cleanup that is not one atomic statement (retention, and trimming on MongoDB) deletes every message's first version before its later versions, so a read whose scan missed a newer version deleted under it (MongoDB cursors have no snapshot isolation) finds the first version gone at that final load: the message reads as removed, never as superseded text. The final load also settles edits rejected only because another of their messages looked unfinished: it re-reads that message's first version, and if it is gone (retention removed the prompt but not the reply, say), the edit counts after all
- **Versions.** After the filter, only the newest visible row (highest `owner_epoch`, `owner_seq`) of each logical message (`message_key`, or the row's own `id`) is returned. Versions are resolved over every visible row of the session *before* any limit, timestamp cutoff or token budget applies: reads first scan lightweight stubs (id, `message_key`, stamps, timestamp) of *every* visible row of the session in one unbounded query, keep the newest version per logical message, then load full rows only for the messages selected. So a superseded version never consumes a limit slot or budget, and never wins at a limit, date or token-budget cutoff, whatever its timestamp. `find_many(limit=None)` means no limit on every backend
- For thread requests, `owner_api_key_hash` on the thread record authorizes turn 1; legacy threads without it fall back to authorizing both the thread session and its parent before either is read. `GET`/`DELETE /api/threads/{id}` no longer skip this for keyless callers: a keyless caller matches no `owner_api_key_hash`
- `POST /api/threads` verifies the caller owns the parent session, then loads the parent message through the visibility filter, before creating a thread on it. A thread lives only as long as that message stays visible: `GET`/`DELETE /api/threads/{id}` and thread chat requests return 404 once it was deleted or hidden by an ownership change, even before cleanup removes the thread
- Generation memory (image/video/document follow-up prompts, stored in `thread_datasets`) is keyed by the session's owner and epoch (`genmem:<adapter>:<session>:<scope>`), so a delete or ownership change makes it unreachable at once. Without a chat history service the unscoped key is used. Memory stored under the pre-v2.3 unscoped key is no longer read for sessions with history
- `GET`/`POST /api/feedback` authorize keyless callers against history too. Only when no chat history service exists is keyless feedback allowed without a check. `POST` also requires the message to be visible to the caller in the session or in one of its threads (clients send feedback on a thread reply under the parent session id), and returns 404 otherwise
- The admin route `GET /admin/chat-history/{session_id}` (`conversations.read`) reads with `as_admin=True`: it skips the access rules but still applies the visibility filter. A session without an owner record has no snapshot to filter by, so it returns no messages rather than raw rows

> **Write race (closed in v2.3).** Before v2.3, ownership was derived from message rows, so two concurrent first writes to the same new `session_id` could both observe an empty session and both stamp their own fingerprint. The first write now claims the session by inserting its `chat_session_owners` record, and the unique index on `session_id` lets exactly one claim through, across workers too. The loser is judged against the winner's record and refused.

The raw key is never persisted in this table. `uploaded_files` is a separate, independent ownership check: as of v2.2 it no longer writes the raw key at all, filtering/comparing by `api_key_hash` (see below) for every row written since; a pre-v2.2 row still carries only the plain-text `api_key` column until rewritten.

---

### chat_session_owners

One record per chat session, created by the session's first write. It answers *who may access the session*, and its counters decide *which stored rows are visible* (see `docs/roadmap/complete/session-ownership-keyless-lanes.md`).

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

**Fields:**
- `id` (TEXT, PK): Unique record ID (UUID)
- `session_id` (TEXT, UNIQUE): The chat session this record owns. The unique constraint is what makes the first-owner claim atomic
- `owner` (TEXT): Who may read and write the session:
  - `key:<sha256 hash>` — callers presenting that API key (hash as in `chat_history.api_key_hash`)
  - `legacy:<masked key>` — keys whose masked form (`...` + last 6 characters) matches; for sessions whose rows predate `api_key_hash`
  - `keyless` — keyless callers only
  - `denied` — nobody, until an admin resolves it
- `epoch` (INTEGER): Starts at 1 when a session is claimed by a write (0 for backfilled sessions). Bumped by admin ownership changes and by session deletes
- `seq` (INTEGER): Last sequence number reserved under the current `epoch`. Every write reserves the next one with a single atomic `UPDATE ... RETURNING` conditioned on the `owner` and `epoch` it was authorized against, and stamps them on its row as `chat_history.owner_epoch`/`owner_seq`. Once `owner` changes, or `epoch` is bumped (even with the same owner), a write authorized before that cannot reserve, so it stores nothing
- `inherited` (TEXT): JSON-encoded list of `{"epoch": N, "max_seq": M}` ranges from earlier epochs whose rows the current owner may see. `[]` for a fresh claim
- `source` (TEXT): How the record was last set: `claim`, `backfill`, `release` or `resolve`
- `changed_at` (TEXT): ISO timestamp of the last ownership change
- `changed_by` (TEXT): Admin who made the last ownership change (`orbit migrate session-owners` for a backfill); `NULL` for claims

**Indexes:** `session_id` is `UNIQUE` (`ChatHistoryService` also creates `idx_chat_session_owners_session_id` UNIQUE, which MongoDB needs for the same guarantee)

**Claim rules** (`ChatHistoryService._claim_session()`):
- No record and no `chat_history` rows: the write inserts the record (`epoch = 1`, `seq = 0`) with the caller as owner. If a concurrent write claimed first, the insert hits the unique constraint and the caller is judged against the winner's record
- No record but `chat_history` rows exist: the record is read again first, since a concurrent first write may have claimed the session and written its row in between; if one now exists, the caller is judged against it. Otherwise the session is **refused for every caller** (fail closed) and logged — such a session is never claimable
- A claim stands even if the message insert after it fails: the session is owned and empty, and only its owner can write the first turn

**Ownership changes** (`ChatHistoryService.change_session_owner()`, admin only: `POST /admin/chat-sessions/release-ownership` and `/resolve-denied`, CLI `orbit sessions release-ownership` / `resolve-denied`):
- One atomic update matched on the `owner`, `epoch` and `seq` just read (retried if a write moved `seq`): sets the new `owner`, `epoch + 1`, `seq = 0`, `source` (`release` / `resolve`), `changed_at`, `changed_by`. Once it lands the former owner can no longer reserve
- With history, `inherited` becomes the previous ranges plus `{epoch, max_seq: seq}`, so the new owner sees everything the former owner saw (for a backfilled `denied` session: `{0, 0}`, every pre-v2.3 row). Without history it is `[]`: old rows stay stored but invisible
- Release applies to `key:` and `legacy:` owners only, and sets `keyless`; resolve applies to `denied` only, and sets `keyless` or `key:<hash>`
- Changes apply only to sessions previewed first: the preview returns a signed `preview_token` (operation, new owner, history choice, each session's `owner` and `epoch`, the admin, a 15-minute expiry), the apply request carries only that token, and a session whose owner or epoch changed since is refused. The signing key is the `system_state` row `chat_session_ownership_preview_secret`, created on first use
- Recorded in `audit_admin_logs` (`admin.chat_session.release_ownership` / `resolve_denied`): actor, history choice, new owner, and per session the former owner and inherited ranges for every session changed, and the sessions refused, if any

---

### conversation_threads

Stores conversation thread metadata for follow-up questions on retrieved datasets from intent/QA adapters.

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

**Fields:**
- `id` (TEXT, PK): Unique thread ID (UUID)
- `parent_message_id` (TEXT): ID of the parent message that triggered the thread (references chat_history.id)
- `parent_session_id` (TEXT): Session ID of the parent conversation
- `thread_session_id` (TEXT): New session ID for the thread conversation
- `adapter_name` (TEXT): Name of the adapter that generated the original response
- `query_context` (TEXT): JSON-encoded query context (original query, parameters, template_id)
- `dataset_key` (TEXT): Key/reference to stored dataset in Redis or fallback storage
- `created_at` (TEXT): ISO format timestamp of thread creation
- `expires_at` (TEXT): ISO format timestamp when thread expires (TTL)
- `metadata_json` (TEXT): JSON-encoded additional metadata
- `owner_api_key_hash` (TEXT): `hash_api_key()` of the key that owned the parent session when the thread was created. Binds the thread — and the thread session it spawns — to that key. Required because on the thread's **first** turn the thread session is still empty and has no owner rows of its own to check; without this record there would be nothing to authorize against. `NULL` for threads created before v1.8, which fall back to authorizing the thread and parent sessions directly

**Indexes:**
- `idx_conversation_threads_parent_message` on `parent_message_id`
- `idx_conversation_threads_parent_session` on `parent_session_id`
- `idx_conversation_threads_thread_session` on `thread_session_id`
- `idx_conversation_threads_expires_at` on `expires_at`
- `idx_conversation_threads_owner` on `owner_api_key_hash`

---

### thread_datasets

Stores retrieved dataset content for conversation threads when Redis storage is unavailable or disabled.

```sql
CREATE TABLE IF NOT EXISTS thread_datasets (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    dataset_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
)
```

**Fields:**
- `id` (TEXT, PK): Dataset key, typically `thread_dataset_{thread_id}_{timestamp}`
- `thread_id` (TEXT): Conversation thread ID associated with the dataset
- `dataset_json` (TEXT): JSON-encoded dataset payload containing query context and raw results
- `expires_at` (TEXT): ISO format timestamp when the fallback dataset expires
- `created_at` (TEXT): ISO format timestamp of dataset creation

**Indexes:**
- `idx_thread_datasets_thread_id` on `thread_id`
- `idx_thread_datasets_expires_at` on `expires_at`

---

### uploaded_files

Stores uploaded file metadata for retrieval and file adapter workflows.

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
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)
```

**Fields:**
- `id` (TEXT, PK): Unique uploaded file ID (UUID)
- `api_key` (TEXT, nullable): Legacy plain-text ownership/filter key. As of v2.2, no longer written on new uploads — every ownership check (`get_file()`, `delete_file()`, `reprocess_file()`, the `/api/files/*` routes) uses `api_key_hash` via `FileMetadataStore.verify_ownership()` instead. Rows written before v2.2 still carry the raw key in this column (no backfill or deletion of existing values)
- `api_key_hash` (TEXT): HMAC-SHA256 hash of the uploading key (via `hash_api_key_for_storage`, same pepper and algorithm as `api_keys.api_key_hash`), used for all ownership checks (`get_file()`, `delete_file()`, `reprocess_file()`, `list_files()`, `get_generated_file_ids_for_session()`) as of v1.23. `NULL` for rows written before v1.23; such rows are excluded from hash-filtered queries and treated as unowned by `verify_ownership()` until rewritten — no bulk backfill (see `docs/roadmap/admin-api-security-hardening.md` Phase 2)
- `filename` (TEXT): Original filename
- `mime_type` (TEXT): File MIME type
- `file_size` (INTEGER): File size in bytes
- `upload_timestamp` (TEXT): Upload timestamp
- `processing_status` (TEXT): Processing state for the file
- `storage_key` (TEXT): Storage key for persisted file content
- `chunk_count` (INTEGER): Number of generated chunks
- `vector_store` (TEXT): Vector store backend name
- `collection_name` (TEXT): Collection/index used for retrieval
- `storage_type` (TEXT): Storage mode, defaults to `vector`
- `metadata_json` (TEXT): JSON-encoded file metadata
- `embedding_provider` (TEXT): Embedding provider used
- `embedding_dimensions` (INTEGER): Embedding vector dimensions
- `created_at` (TEXT): Creation timestamp

**Indexes:**
- `idx_uploaded_files_api_key` on `api_key`
- `idx_uploaded_files_api_key_hash` on `api_key_hash`
- `idx_uploaded_files_processing_status` on `processing_status`

---

### file_chunks

Stores metadata for chunks produced from uploaded files.

```sql
CREATE TABLE IF NOT EXISTS file_chunks (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    chunk_index INTEGER,
    vector_store_id TEXT,
    collection_name TEXT,
    chunk_metadata TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (file_id) REFERENCES uploaded_files(id)
)
```

**Fields:**
- `id` (TEXT, PK): Unique chunk ID (UUID)
- `file_id` (TEXT): Parent uploaded file ID
- `chunk_index` (INTEGER): Chunk position within the file
- `vector_store_id` (TEXT): Vector-store-specific chunk/document ID
- `collection_name` (TEXT): Collection/index holding the chunk embedding
- `chunk_metadata` (TEXT): Serialized chunk metadata
- `created_at` (TEXT): Creation timestamp

**Indexes:**
- `idx_file_chunks_file_id` on `file_id`

---

### audit_logs

Stores audit trail records for conversation logging and compliance.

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
    cost_usd REAL,
    input_rate_per_1m REAL,
    output_rate_per_1m REAL,
    pricing_source TEXT,
    usage_unit TEXT,
    usage_quantity REAL,
    call_type TEXT
)
```

**Fields:**
- `id` (TEXT, PK): Unique audit record ID (UUID)
- `timestamp` (TEXT): ISO format timestamp of the conversation
- `query` (TEXT): The user's query/message
- `response` (TEXT): The system's response (plain text or base64-encoded gzip if compressed)
- `response_plain` (TEXT): always-plaintext copy of `response`, written **only** when `response_compressed` is true (`NULL` otherwise, so it costs nothing in the default, uncompressed configuration). Exists solely so `GET /admin/audit/events?q=...` can still substring-match a compressed response's text — a compressed `response` is base64-gzip, not literal text — and is one of the columns indexed by the FTS5 shadow table (see Indexes below). Never returned by `query_audit_logs()`/the admin API. `NULL` for rows written before v1.24; such rows are not response-text searchable until rewritten — no bulk backfill (see `docs/roadmap/admin-api-security-hardening.md` Phase 4)
- `response_compressed` (INTEGER): Whether response is compressed (1=compressed, 0=plain text)
- `provider` (TEXT): The inference provider used (e.g., `ollama`, `openai`, `anthropic`)
- `blocked` (INTEGER): Whether the query was blocked (1=blocked, 0=allowed)
- `ip` (TEXT): Client IP address
- `ip_type` (TEXT): IP address type ("ipv4", "ipv6", "local", "unknown")
- `ip_is_local` (INTEGER): Whether the IP is local/private (1=true, 0=false)
- `ip_source` (TEXT): IP source ("direct", "proxy", "unknown")
- `ip_original_value` (TEXT): Original IP value before processing
- `api_key_value` (TEXT): API key used for the request (if any), stored **masked** (`...` + last 6 characters, via `mask_api_key`). Display/audit only — never use it for authorization. Used as the logical `api_key` group-by/filter dimension on `GET /admin/observability/usage` (the Costs tab) only as a fallback for rows with no `api_key_id`; two keys sharing their last 6 characters would collapse into one group
- `api_key_timestamp` (TEXT): ISO timestamp when API key was used
- `api_key_id` (TEXT): The requesting key's stable, non-secret document id (`api_keys._id`/`id`), resolved by `AuditService.log_conversation` via a lookup against the raw key at write time. `NULL` for rows written before this column existed, or when the lookup found no matching key (e.g. it was deleted between authorization and this write). The logical `api_key` dimension on `GET /admin/observability/usage` groups/filters on `COALESCE(api_key_id, api_key_value)` — this column when present, the masked value otherwise — so a rotated or renamed key's spend stays under one stable identity going forward. See `docs/roadmap/costs-by-api-key.md` Phase 4
- `session_id` (TEXT): Session identifier for the conversation
- `user_id` (TEXT): User identifier (if authenticated)
- `adapter_name` (TEXT): Adapter used to service the request
- `model` (TEXT): Actual model used for the request after all adapter/default/runtime resolution
- `prompt_tokens` (INTEGER): Input token count reported by the provider; `NULL` if usage was unreported (un-migrated provider, cancelled stream, cache hit)
- `completion_tokens` (INTEGER): Output token count reported by the provider, inclusive of any billed reasoning tokens
- `total_tokens` (INTEGER): `prompt_tokens + completion_tokens`
- `reasoning_tokens` (INTEGER): Reasoning/thinking tokens broken out from `completion_tokens` where the provider reports them separately (OpenAI-shaped `completion_tokens_details`/`output_tokens_details`, Gemini/Vertex `thoughts_token_count`); `NULL` when the provider doesn't report this breakdown
- `cached_prompt_tokens` (INTEGER): Subset of `prompt_tokens` served from a provider-side prompt cache (Anthropic `cache_control` breakpoints, DeepSeek/xAI automatic caching); already included in `prompt_tokens`/`total_tokens`, and priced at a discount when `config/pricing.yaml` has a `cached_input_per_1m` tier for that provider/model (see `docs/token-usage-and-cost-tracking.md`). `NULL` when the provider doesn't report a cache hit
- `cost_usd` (REAL): Estimated cost from `config/pricing.yaml` (see `docs/token-usage-and-cost-tracking.md`). `NULL` means unpriced (no matching rate), distinct from `0.0` which means an explicit free/local rate
- `input_rate_per_1m` (REAL): Input rate ($/1M tokens) used for this estimate, captured at write time so historical rows stay auditable after `pricing.yaml` changes
- `output_rate_per_1m` (REAL): Output rate ($/1M tokens) used for this estimate
- `pricing_source` (TEXT): How the rate was resolved — `exact`, `pattern`, `provider_default`, `local_zero`, `mixed` (several calls, all priced, from different sources), `partial` (at least one call had no price), `unpriced`, or `unreported`
- `usage_unit` (TEXT): Discrete billing unit for media requests (`images`, `seconds`, `characters`, `audio_seconds`, `pages`, `audio_tokens`); `NULL` for token-billed requests
- `usage_quantity` (REAL): Quantity in `usage_unit` for this request; `NULL` for token-billed requests. `cost_usd` is the single summable cost column across both token- and unit-billed requests
- `call_type` (TEXT): Coarse classification of the AI call this row represents — `chat` (text generation, the default), `embedding`, `image`, `video`, `audio`, or `document` (OCR). Set at the usage-recording call site (`record_usage`/`record_media_generation_usage` in `server/inference/pipeline/steps/_utils.py`), not inferred from `provider`/`model`. A chat turn that also folds in retrieval-embedding cost (per `docs/embedding-cost-tracking.md`) is still `chat` — only usage-only rows with no generation call (e.g. the standalone `/api/files/{file_id}/query` audit row) get `embedding`.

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
- `audit_logs_fts`: an FTS5 virtual table (trigram tokenizer) shadowing `provider`, `model`, `adapter_name`, `session_id`, `user_id`, `ip`, `api_key_value`, `query`, `response`, and `response_plain`, kept in sync via insert/update/delete triggers. Used to resolve `GET /admin/audit/events?q=...` as an indexed lookup; falls back to an unindexed, recency-bounded scan when FTS5/the trigram tokenizer isn't available (older SQLite builds) or the term is under 3 characters. See `docs/roadmap/admin-api-security-hardening.md` (Phase 4)

**Configuration:**
The audit storage backend is configured in `config/config.yaml`:

```yaml
internal_services:
  audit:
    enabled: true
    storage_backend: "database"  # "elasticsearch", "sqlite", "mongodb", or "database"
    collection_name: "audit_logs"
    compress_responses: false    # Enable gzip compression for response field
```

When `storage_backend` is set to `"database"`, the audit service uses the same backend as configured in `internal_services.backend.type`.

**Response Compression:**
When `compress_responses: true`, the response field is stored as base64-encoded gzip data. This typically reduces storage by 70-90% for LLM responses. The `response_compressed` field indicates whether decompression is needed when reading. Set to `false` during development/testing to see plain text responses in the database.

---

### audit_admin_logs

Stores audit trail records for privileged operations on `/admin/*` and `/auth/*` endpoints. Populated by the admin-audit middleware when `internal_services.audit.admin_events.enabled` is `true`. Only mutations (POST/PUT/PATCH/DELETE) are recorded; read-only GETs are skipped.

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

**Fields:**
- `id` (TEXT, PK): Unique record ID (UUID)
- `timestamp` (TEXT): ISO format timestamp of the event
- `event_type` (TEXT): Canonical event name (e.g. `auth.login`, `auth.login.failed`, `auth.login.locked_out`, `auth.dashboard.login.denied`, `auth.password.changed`, `admin.api_key.create`)
- `action` (TEXT): Operation class (`CREATE`, `UPDATE`, `DELETE`, `LOGIN`, `LOGOUT`, `CONTROL`)
- `resource_type` (TEXT): Kind of resource affected (`user`, `api_key`, `adapter`, `config`, `prompt`, `session`, `server`, ...)
- `resource_id` (TEXT): Identifier of the affected resource (path param, body field, or actor id, depending on the route)
- `actor_type` (TEXT): Who initiated the action (`user`, `api_key`, `anonymous`)
- `actor_id` (TEXT): User ID for `user` actors; masked API key for `api_key` actors; `NULL` for anonymous
- `actor_username` (TEXT): Username (when the actor is an authenticated user)
- `method` (TEXT): HTTP method (POST/PUT/PATCH/DELETE)
- `path` (TEXT): Concrete request path (not a template)
- `status_code` (INTEGER): HTTP response status
- `success` (INTEGER): `1` if `status_code < 400`, else `0`
- `ip` (TEXT): Client IP address (cleaned)
- `ip_type` (TEXT): IP address type (`ipv4`, `ipv6`, `local`, `unknown`)
- `ip_is_local` (INTEGER): Whether the IP is local/private (1=true, 0=false)
- `ip_source` (TEXT): `direct` or `proxy` (from `X-Forwarded-For`)
- `ip_original_value` (TEXT): Raw IP value before parsing
- `user_agent` (TEXT): Request `User-Agent` header
- `error_message` (TEXT): Short marker for failed requests (e.g. `HTTP 401`)
- `request_summary` (TEXT): JSON-encoded, secret-scrubbed subset of the request body. Per-route allowlists ensure passwords, raw API keys, and prompt bodies are never stored; failed password logins store only the submitted username and the server-defined `invalid_credentials` reason class (including database-error failures), while a durable lockout uses the `auth.login.locked_out` event type. Dashboard authorization denials use `insufficient_permissions`. Config/adapter-config updates record only the list of changed top-level keys (no values).

**Indexes:**
- `idx_audit_admin_logs_timestamp` on `timestamp`
- `idx_audit_admin_logs_actor_id` on `actor_id`
- `idx_audit_admin_logs_event_type` on `event_type`
- `idx_audit_admin_logs_resource_type` on `resource_type`
- `idx_audit_admin_logs_success` on `success`
- `audit_admin_logs_fts`: an FTS5 virtual table (trigram tokenizer) shadowing `event_type`, `action`, `actor_username`, `actor_id`, `path`, `resource_id`, `resource_type`, and `ip`, kept in sync via insert/update/delete triggers — same mechanism as `audit_logs_fts` above; see `docs/roadmap/admin-api-security-hardening.md` (Phase 4)

**Configuration:**
Admin-event auditing is opt-in and configured in `config/config.yaml` under the main audit block:

```yaml
internal_services:
  audit:
    enabled: true                     # Master audit toggle (required)
    admin_events:
      enabled: true                   # Enable admin/auth event auditing
      collection_name: "audit_admin_logs"
```

When `audit.enabled` is `false`, admin-event auditing is forced off regardless of the `admin_events.enabled` flag. Audit write failures are logged and swallowed — they never break the underlying admin action.

---

### feedback

Stores user feedback (thumbs up/down) on chat responses.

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

**Fields:**
- `id` (TEXT, PK): Unique feedback ID (UUID)
- `message_id` (TEXT): Database message ID of the assistant response (references chat_history.id)
- `session_id` (TEXT): Session identifier
- `user_id` (TEXT): Optional user ID (when auth is enabled)
- `feedback_type` (TEXT): Feedback value ("up" or "down")
- `adapter_name` (TEXT): Adapter that generated the response
- `comment` (TEXT): Optional free-text comment accompanying the rating (captured on thumbs-down); `NULL` when none. Bounded to 2000 characters (enforced server-side and by clients)
- `created_at` (TEXT): ISO format timestamp of feedback creation
- `updated_at` (TEXT): ISO format timestamp of last update

**Indexes:**
- `idx_feedback_message_session` (UNIQUE) on `(message_id, session_id)` - one feedback per message per session
- `idx_feedback_session` on `session_id`
- `idx_feedback_type` on `feedback_type`
- `idx_feedback_adapter` on `adapter_name`

---

### system_state

Small durable key/value store for cross-process coordination state that must survive cache flushes and worker restarts — the server pause flag set via `POST /admin/pause` / `POST /admin/resume`, and the `ORBIT_API_KEY_PEPPER` rotation fingerprint tracked by `api_key_service.py`. Not a cache: rows here are never cleared on startup or by any cache-invalidation path.

```sql
CREATE TABLE IF NOT EXISTS system_state (
    id TEXT PRIMARY KEY,
    value INTEGER,
    value_text TEXT
)
```

**Fields:**
- `id` (TEXT, PK): Row key. Rows: `server_paused` (pause_state.py), `api_key_pepper_fingerprint:<collection>` (api_key_service.py), `chat_session_owners_migrated` (session_owner_migration.py: chat history may be served; `value_text` holds the cutover time), `chat_session_ownership_preview_secret` (routes/admin/chat_history.py: key signing ownership-change previews; `value_text` holds 32 random bytes as hex)
- `value` (INTEGER): Boolean value for `server_paused` (1=true, 0=false). `NULL` for other rows.
- `value_text` (TEXT): String value for rows that aren't a boolean flag: the pepper fingerprint (first 16 hex chars of its SHA-256), used to detect pepper rotation across restarts, never the raw pepper itself; the session-owner cutover time (ISO 8601); or the preview signing key. `NULL` for `server_paused`. Separate from `value` because the Postgres backend's `value` column is a strict `INTEGER` and rejects a hex string — see `docs/postgres-schema.md#system_state`.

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
    threshold_percent REAL NOT NULL,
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

**Fields:**
- `id` (TEXT, PK): SHA-256 of rule, period, period start, threshold and transport, so the same threshold can be stored only once
- `rule_id`, `transport` (TEXT): Names from `config/notifications.yaml`
- `period` (TEXT), `period_start` (TEXT): `day`, `week` or `month`, and when it began, in UTC
- `threshold_percent` (REAL): The threshold passed
- `state` (TEXT): `pending`, `delivering`, `retry`, `delivered`, `dead` (given up), or `coalesced` (passed together with a higher threshold, so never sent)
- `payload` (TEXT): The message to send, the same for every attempt. `NULL` when `coalesced`
- `attempts` (INTEGER): Attempts started. A result is stored only if this is still the number of its own attempt, so a stalled worker can't overwrite another's
- `due_at` (TEXT): When a worker may take it: the next attempt, or while `delivering` the end of the current worker's lease. `NULL` when finished
- `response_status` (INTEGER), `error` (TEXT): Result of the last attempt, without the URL or secret
- `changed_at` (TEXT): Last change of state, in UTC

**Indexes:** none; the table stays small.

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

### ID Fields
All `id` fields use UUID v4 format as TEXT:
```
"550e8400-e29b-41d4-a716-446655440000"
```

### Timestamps
All timestamp fields use ISO 8601 format as TEXT:
```
"2025-10-27T12:58:34.123456"
```

### Boolean Fields
Boolean values are stored as INTEGER:
- `1` = True
- `0` = False

### JSON Fields
Fields ending in `_json` store JSON-encoded data as TEXT:
```json
{"key": "value", "nested": {"data": 123}}
```

A few list-valued fields without the suffix are also stored as JSON text and decoded back to lists on read: `users.roles`, `api_keys.allowed_user_ids`/`allowed_emails`, and `chat_session_owners.inherited`.

---

## Compatibility Notes

### MongoDB Field Mapping

When migrating from MongoDB or using code that expects MongoDB format:

| MongoDB Field | SQLite Field | Notes |
|--------------|-------------|-------|
| `_id` | `id` | Converted automatically in abstraction layer |
| ObjectId | UUID string | Both are unique identifiers |
| `metadata` | `metadata_json` | JSON serialization/deserialization |
| ISODate | ISO string | Datetime to/from string conversion |
| Boolean | Integer | 1/0 for true/false |

### Query Translation

MongoDB-style queries are automatically translated to SQL:

| MongoDB Query | SQL Translation |
|--------------|----------------|
| `{"field": "value"}` | `WHERE field = 'value'` |
| `{"field": {"$gt": 10}}` | `WHERE field > 10` |
| `{"field": {"$in": [1, 2, 3]}}` | `WHERE field IN (1, 2, 3)` |
| `{"field": {"$regex": "pattern"}}` | `WHERE field LIKE '%pattern%'` |

---

## Maintenance

### Database File Management

The SQLite database is a single file that can be:
- **Backed up**: Simply copy the `orbit.db` file
- **Restored**: Replace the `orbit.db` file
- **Moved**: Update the `database_path` in config
- **Deleted**: Remove the file to start fresh

### Performance Considerations

SQLite is suitable for:
- Development and testing
- Small to medium deployments
- Single-server setups
- Applications with < 100k chat messages

For larger deployments, consider using MongoDB backend.

### Database Inspection

You can inspect the SQLite database using the `sqlite3` command-line tool:

```bash
# Open the database
sqlite3 orbit.db

# List all tables
.tables

# Show table schema
.schema users

# Query data
SELECT * FROM users;

# Exit
.quit
```

Or use a GUI tool like:
- [DB Browser for SQLite](https://sqlitebrowser.org/)
- [SQLite Studio](https://sqlitestudio.pl/)
- [DBeaver](https://dbeaver.io/)

---

## Migration

### From MongoDB to SQLite

There is no built-in migration tool. To migrate:

1. Export data from MongoDB using `mongoexport`
2. Transform to SQLite-compatible format
3. Import using SQL INSERT statements or Python script

### From SQLite to MongoDB

1. Read data from SQLite using Python
2. Transform IDs (UUID → ObjectId)
3. Insert into MongoDB collections

---

## Security

### Password Storage

User passwords are hashed using PBKDF2 with:
- 600,000 iterations
- SHA-256 hash function
- Salt per password

### API Keys

API keys are **never stored in plaintext**. Only `api_key_hash`, an HMAC-SHA256
digest of the key peppered with `ORBIT_API_KEY_PEPPER` (or `api_keys.hash_pepper`
in config), is persisted; validation hashes the presented key and looks up
that hash. The raw key is returned to the caller once, in the creation
response, and is not recoverable from the database afterward. Set
`ORBIT_API_KEY_PEPPER` to a random secret in production — without it, a
built-in (and logged-as-insecure) default pepper is used so a fresh install
still works. Ensure:
- Database file permissions are restricted
- `ORBIT_API_KEY_PEPPER` is set to a strong random secret and kept out of version control
- Use strong, random API keys
- Rotate keys regularly

### Database File Permissions

Secure the database file:
```bash
chmod 600 orbit.db  # Owner read/write only
```

---

## Troubleshooting

### Common Issues

**Database locked error:**
- SQLite uses file-level locking
- Ensure only one process accesses the database
- Use WAL mode for better concurrency (enabled by default)

**Performance issues:**
- Add indexes for frequently queried fields
- Use VACUUM to reclaim space
- Consider switching to MongoDB for high-traffic scenarios

**Corruption:**
- Run integrity check: `sqlite3 orbit.db "PRAGMA integrity_check;"`
- Restore from backup if corrupted

---

## Version History

- **Unreleased**: Stored cost alerts (matches Postgres)
  - Added the `cost_alert_deliveries` table. It is created at startup, so existing databases need no manual step
  - `install/orbit.db.default` updated in place to include the table

- **v2.3.7** (2026-12-24): Hashed session tokens (matches Postgres v2.3.7; GHSA-v8m8-2f8v-rcqg)
  - `sessions.token` and `mfa_pending.token` now hold a SHA-256 hash. No schema change; existing sessions stop working and users sign in again

- **Unreleased**: Single-use TOTP codes (matches Postgres; GHSA-9pqm-3gq6-v9cw)
  - Added the `mfa_used_totp` table. It is created at startup, so existing databases need no manual step
  - `install/orbit.db.default` updated in place to include the table

- **v2.3.3** (2026-12-18): Authorization version (matches Postgres v2.3.3; GHSA-gv84-pf58-vjf8)
  - Added `users.authz_version` and `sessions.authz_version`. A role change increments the user's version in the same write; a session stores the version it was created under and is rejected once they differ. Delegated user-management changes apply only while the target still has the version they were checked against
  - Existing databases can be upgraded in place, without losing data: `ALTER TABLE users ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;` and `ALTER TABLE sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;` Until both columns exist, the server logs these statements and refuses logins and sessions

- **v2.3** (unreleased): Session owner records (breaking change; matches Postgres v2.3; `docs/roadmap/complete/session-ownership-keyless-lanes.md` §1)
  - Added the `chat_session_owners` table (unique `session_id`) and the `chat_history.owner_epoch`, `owner_seq`, `message_key`, `edit_id` and `edit_keys` columns, with index `idx_chat_history_session_id_owner_epoch_owner_seq` on `(session_id, owner_epoch, owner_seq)`
  - `add_message()` now authorizes every write, keyed or keyless, against the session's owner record: the first write claims the session atomically, and later writes must come from the owner and reserve a sequence number on the record. Closes the concurrent-first-write race that could leave a session with mixed ownership
  - New `DatabaseService.find_one_and_update()` (a single `UPDATE ... RETURNING *` statement on SQLite) for the atomic sequence reservation
  - Reads are authorized against the owner record for keyless callers too, and enforced again at fetch time with the epoch/sequence visibility filter; the keyless short-circuit in `ChatHistoryService.authorize_session()` is removed. **Behavior change:** under `api_keys.enabled: false` or `allow_default: true`, keyless requests are refused (403) on sessions created with a key
  - Deletes (`clear_conversation_history()`, `clear_session_history()`) start a new epoch on the owner record, conditioned on the caller still being the owner, before rows are physically removed; the cascade removes only threads created from the deleted messages and generation memory of the old epoch. The row-based `_api_key_owns_session()` check is removed
  - Threads are usable only while their parent message is visible; generation-memory keys in `thread_datasets` are scoped to the session's owner and epoch
  - Added `chat_history.edit_id` and `edit_keys`: a version counts only once every version of its edit is stored and while its message's first version exists. Retention (and trimming on MongoDB) deletes first versions before later versions
  - Edits and regenerations are copy-on-write: new versions are stored as rows sharing the message's `message_key` and timestamp; messages keep their ids. Rolling-window trimming (`delete_messages_beyond_token_budget()`) now cuts by timestamp alone, so a message's versions are always trimmed together; retention already cuts by timestamp
  - `POST /api/feedback` requires the message to be visible to the caller
  - No startup migration — per the v2.0 clean-schema policy, a SQLite database created before this version must be recreated (keys and prompts can be carried over with `utils/scripts/sync_auth_backends.py`; chat history is not kept). On a pre-v2.3 `chat_history` table the server starts, but chat history is unavailable (history routes answer 503) and the log says to recreate the database. Detected with the new `DatabaseService.table_columns()` (`PRAGMA table_info`): SQLite reads an unknown double-quoted column name as a string literal, so a query cannot detect a missing column
  - Chat history is served only once the session-owner cutover marker exists (`system_state` row `chat_session_owners_migrated`). A new or recreated database has no rows without an owner stamp, so the server writes the marker at first start. MongoDB deployments with pre-v2.3 history run `orbit migrate session-owners` (see `docs/roadmap/complete/session-ownership-keyless-lanes.md`, "Backfill and cutover"); until then history routes answer 503
  - `install/orbit.db.default` updated in place: `chat_history` gained the five columns (it holds no history rows), plus the `chat_session_owners` table and both new indexes
- **v2.2** (2026-10-20): `uploaded_files` stops writing the raw API key (breaking change; matches Postgres v2.2; GHSA-mqqp-549x-j92q)
  - `FileMetadataStore.record_file_upload()` no longer writes `uploaded_files.api_key`; only `api_key_hash` is persisted for new uploads. `api_key` is now nullable (was `NOT NULL`)
  - All ownership checks (`FileProcessingService.get_file()`/`delete_file()`/`reprocess_file()`, and the `/api/files/*` routes) now compare via the new `FileMetadataStore.verify_ownership()` helper (HMAC hash + constant-time compare) instead of equality against the raw stored key
  - No startup migration — per the v2.0 clean-schema policy, a database created before this version must be recreated. A pre-v2.2 row keeps its plain-text `api_key` value until the table is recreated
- **v2.1** (2026-10-06): `system_state.value_text` column (breaking change; matches Postgres v2.1)
  - Added `system_state.value_text` (TEXT) so `api_key_service.py` can persist the `ORBIT_API_KEY_PEPPER` fingerprint without colliding with `value`'s `INTEGER` type — harmless on SQLite's dynamic typing, but the Postgres backend rejected the hex string with `invalid input syntax for type integer` on every reload/restart
  - No startup migration — per the v2.0 clean-schema policy, a database created before this version must be recreated
- **v2.0** (2026-10-04): Runtime schema migrations removed (breaking change; matches Postgres v2.0)
  - `SQLiteService` no longer runs `_migrate_table_schema` (the startup `PRAGMA table_info` + `ALTER TABLE ADD COLUMN` pass) — `CREATE TABLE IF NOT EXISTS` now defines the full, current schema and is the only startup DDL step
  - Dropped the legacy `api_keys.api_key` column (and its `idx_api_keys_api_key` index); `api_keys.api_key_hash` is now `NOT NULL` and the sole lookup key. `ApiKeyService` no longer has a plaintext-key fallback path or a legacy-expiration backfill (`_migrate_legacy_expirations`)
  - **This is a clean-schema release, not an in-place upgrade path**: a database created by a version before this one — which relies on the additive migrations described in the version history below to reach the current schema — must be recreated (or migrated out-of-band) rather than started against this version
- **v1.24** (2026-10-02): Audit free-text search pushed into the datastore (Phase 4 of Admin/API-Key Hardening; matches Postgres v1.14)
  - Added `audit_logs.response_plain` — an always-plaintext copy of `response`, written only when `response_compressed` is true, used only so a compressed response stays searchable (never returned by `query_audit_logs()`)
  - Added the `audit_logs_fts`/`audit_admin_logs_fts` FTS5 trigram shadow tables and sync triggers, so `GET /admin/audit/events?q=...` resolves via an indexed lookup instead of oversampling rows into Python; see the `audit_logs` Indexes note above and `docs/roadmap/admin-api-security-hardening.md` (Phase 4)
  - `response_plain` is created/applied on existing databases through the additive startup migration; the FTS5 shadow tables are created (and backfilled from existing rows) on first startup after upgrade, or left unavailable with a logged warning on a SQLite build without FTS5/the trigram tokenizer — in which case search falls back to a recency-bounded scan. **No bulk backfill** of `response_plain` for pre-existing compressed rows
- **v1.23** (2026-10-02): `uploaded_files` ownership keyed by API-key hash, not the raw key (matches Postgres v1.13)
  - Added `uploaded_files.api_key_hash` (HMAC-SHA256 of the raw key, via `hash_api_key()` — same pepper/algorithm as `api_keys.api_key_hash`) and its index `idx_uploaded_files_api_key_hash`. Applied through the same additive startup migration as other columns (`_migrate_table_schema`)
  - New uploads write both `api_key` (legacy, plain text) and `api_key_hash`; `list_files()` and `get_generated_file_ids_for_session()` now filter by `api_key_hash` instead of the raw `api_key`
  - **No bulk backfill.** A row written before this version has `api_key_hash = NULL` and is excluded from hash-filtered queries until it's rewritten — a known, bounded gap (see `docs/roadmap/admin-api-security-hardening.md` Phase 2). The legacy `api_key` column and its index are unchanged and still populated on every write
- **v1.22** (2026-09-27): API keys are no longer stored in plaintext (matches Postgres v1.12)
  - Added `api_keys.api_key_hash` (HMAC-SHA256 of the raw key, peppered with `ORBIT_API_KEY_PEPPER`/`api_keys.hash_pepper`) and `api_keys.key_suffix` (last 6 chars of the raw key, for masked admin-panel display only). Added its unique, sparse index `idx_api_keys_api_key_hash`
  - The legacy `api_key` column is retained only to satisfy its pre-existing `NOT NULL`/`UNIQUE` constraint; for any key created, renamed, or validated since this version it holds the same hash as `api_key_hash` (never the raw key), not the real plaintext key
  - Existing (pre-upgrade) rows still have the real plaintext key in `api_key` and no `api_key_hash`/`key_suffix`. `ApiKeyService._find_by_raw_key()` lazily hashes and backfills `api_key_hash`/`key_suffix` (and overwrites `api_key` with the hash) the first time each such key is successfully validated — no bulk migration script or maintenance window required, and no functional change to callers
  - `QuotaService` and `ThrottleMiddleware` now key their cache/DB lookups by `api_key_hash` instead of the raw key; `AuditService`'s stable-key-id resolution and the admin panel's masked-key display were updated to match. See `server/services/api_key_service.py`'s `hash_api_key()`/`_find_by_raw_key()`
  - Applied to existing SQLite/PostgreSQL databases through the additive startup migration (`_migrate_table_schema` / `ApiKeyService.initialize()`'s `create_index` calls); MongoDB is schemaless and needs no migration
- **v1.21** (2026-09-14): Bounded chat-history session-list and cleanup queries (matches Postgres v1.11)
  - No new columns. Added two indexes on `chat_history`: `idx_chat_history_user_id_timestamp_id` on `(user_id, timestamp, id)` and `idx_chat_history_session_id_timestamp_id` on `(session_id, timestamp, id)`, backing `DatabaseService.find_user_session_summaries()` and `delete_messages_beyond_token_budget()` respectively — see the new indexes and the "Bounded session-list and cleanup queries" note under `chat_history` above
  - `ChatHistoryService.get_user_sessions()` and `_cleanup_excess_messages()` now compute their results via DB-side grouping/window functions and a `DELETE ... RETURNING` boundary delete instead of fetching up to 10,000 rows into Python and grouping/walking them there; no longer capped at a fixed row count. See `docs/roadmap/chat-history-bounded-aggregation-queries.md`
  - Created on existing databases through the additive startup migration (`create_index` runs idempotently on every startup); MongoDB gained two matching compound indexes (`(user_id, timestamp, _id)` and `(session_id, timestamp, _id)`) via the same code path
- **v1.20** (2026-09-05): API key expiration
  - Added `api_keys.expires_at`, `api_keys.expiration_policy`, `api_keys.expiration_justification`. New keys default to a 90-day lifetime (`api_keys.default_lifetime_days`), capped at 365 days (`api_keys.max_lifetime_days`); a `non_expiring_exception` requires a justification and admin permission. Enforced in `validate_api_key`/`get_adapter_info` before adapter resolution, allowlists, and quotas — an expired explicit key never falls back to `api_keys.allow_default`
  - Pre-existing rows are assigned `expiration_policy: legacy_migration` and `expires_at = migrated_at + api_keys.legacy_migration_lifetime_days` (90) by an idempotent migration run on `ApiKeyService.initialize()`, safe under concurrent workers since it only touches rows with `expires_at IS NULL`
  - Applied to existing SQLite/PostgreSQL databases through the additive startup migration (`_migrate_table_schema`); MongoDB is schemaless and needs no migration. New admin renewal endpoint and `orbit key renew`/`orbit key list --expired`/`--expiring-within-days` CLI support. See `docs/roadmap/complete/authentication/phase-8-api-key-expiration.md`
- **v1.19** (2026-09-04): Admin IP allowlisting
  - Added the `admin_ip_rules` table and its unique index `idx_admin_ip_rules_cidr` on `(cidr)` — CIDR ranges permitted to reach `/admin/*` and the admin-scoped `/auth/*` routes, enforced by the new `AdminIpAllowlistMiddleware`, gated by `auth.admin_ip_allowlist.enabled` (default `false`)
  - Effective allowed set is the union of this table and static `auth.admin_ip_allowlist.default_ranges` config; loopback requests are always exempt so `orbit` CLI commands against the local server are never affected regardless of configuration. New routes: `GET/POST/DELETE /auth/admin-ip-rules[/{rule_id}]`, gated on `users.manage`. See `docs/roadmap/complete/authentication/phase-6-auth-admin-ip-allowlist.md`
  - Created automatically on existing databases via `CREATE TABLE IF NOT EXISTS` / `CREATE UNIQUE INDEX IF NOT EXISTS` on startup — no manual migration needed
- **v1.18** (2026-09-03): Session monitoring
  - Added `sessions.ip_address`, `sessions.user_agent`, and `sessions.last_seen_at`. `ip_address`/`user_agent` are captured at `create_session` time via the same `extract_ip` helper (and trusted-proxy config) already used by the rate-limit middleware; `last_seen_at` is refreshed on `validate_token`, throttled to at most once per 60 seconds
  - New `sessions.manage` RBAC permission (`server/auth/rbac.py`) lets an admin list/revoke sessions belonging to other users; every authenticated user can already list/revoke their own sessions without it, the same way `GET /auth/me` needs no elevated permission. New routes: `GET/DELETE /auth/sessions[/{session_id}]` (self-service) and `GET/DELETE /auth/users/{user_id}/sessions[/{session_id}]` (admin, gated on `sessions.manage`)
  - Applied to existing SQLite/PostgreSQL databases through the additive startup migration (`_migrate_table_schema`); MongoDB is schemaless and needs no migration. All three new columns are `NULL` on rows created before this version until their next login/validation
- **v1.17** (2026-09-01): Durable local account lockout
  - Added `users.failed_login_attempts`, `users.last_failed_login_at`, and `users.locked_until`, which persist configurable local-password account lockouts across cache eviction and restarts. External identity rows do not use these fields.
  - Applied to existing SQLite/PostgreSQL databases through the additive startup migration (`_migrate_table_schema`); MongoDB is schemaless and needs no migration.

- **v1.16** (2026-08-26): External-identity pre-clearing (allowlist)
  - Added the `user_allowlist` table and its unique index `idx_user_allowlist_entry_type_pattern` on `(entry_type, pattern)` — pattern-based approval of external (Entra/Auth0) identities, so that under `auth.providers.access_control: allowlist` (the new default) a subject no rule covers is never provisioned a `users` row on any surface. Columns are identical to `user_blacklist`; the semantics are inverted (empty = deny, deletion withdraws access). See `docs/authentication.md`
  - Created automatically on existing databases via `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` on startup — no manual migration needed. `install/orbit.db.default` updated in place
  - **Behavior change on upgrade, not just schema.** The new default denies every existing external user that no rule covers. The server logs the count at startup; `orbit user allowlist seed-from-existing` grandfathers the current population, or set `access_control: open` to keep the previous behavior
  - No change to `users` — clearance is evaluated from `users.provider`/`email`/`username`, all of which already existed (v1.2)
- **v1.15** (2026-08-22): Chat audit call-type terminology
  - Renamed the default text-generation audit `call_type` from `inference` to `chat`, and renamed the audit-ledger stream contract accordingly.
  - Existing audit data must be cleared before using the new contract; clients must use the new `chat` API values.
- **v1.14** (2026-08-21): Stable API key identity for cost aggregation
  - Added `audit_logs.api_key_id` — the requesting key's stable, non-secret document id, resolved by `AuditService.log_conversation` via a lookup against the raw key at write time (best-effort; `NULL` on lookup failure or when no `api_key_service` is wired in, same as any row written before this column existed)
  - Added index `idx_audit_logs_api_key_id` on it
  - The `api_key` group-by/filter dimension on `GET /admin/observability/usage` now resolves to `COALESCE(api_key_id, api_key_value)` instead of `api_key_value` alone, so a key's spend stays under one identity across a rotation/rename, and two keys sharing a masked suffix (the v1.13 caveat) no longer collide once they've written at least one row with this column populated. Historical rows keep grouping on the masked value — they cannot be backfilled
  - Created automatically on existing databases via the existing `_migrate_table_schema` ADD COLUMN mechanism and `CREATE INDEX IF NOT EXISTS` on startup; `install/orbit.db.default` updated in place. See `docs/roadmap/costs-by-api-key.md` Phase 4
- **v1.13** (2026-08-21): Cost aggregation by API key
  - Added index `idx_audit_logs_api_key_value` on the existing `audit_logs.api_key_value` column, which now backs the `api_key` group-by dimension on `GET /admin/observability/usage` (admin panel Costs tab). Every other groupable dimension already had one
  - No column was added — the masked API key was already recorded on every audit row. See `docs/roadmap/costs-by-api-key.md` for the phased plan; a stable (non-masked) key identifier is deferred to a later phase
  - Created automatically on existing databases via `CREATE INDEX IF NOT EXISTS` on startup; MongoDB and Elasticsearch group on the nested `api_key.key` field and need no migration
  - `install/orbit.db.default` (the default database shipped with new installs) updated in place to include the index
- **v1.12** (2026-08-13): Cached prompt token tracking
  - Added `audit_logs.cached_prompt_tokens` — the subset of `prompt_tokens` served from a provider-side prompt cache (Anthropic `cache_control`, DeepSeek/xAI automatic caching), already priced at a discount by `PricingService.estimate()` when configured; previously computed but silently dropped before reaching the audit ledger
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); MongoDB is schemaless and needs no migration; the Elasticsearch mapping gained an explicit `integer` type for the same reason `reasoning_tokens` has one
  - `install/orbit.db.default` (the default database shipped with new installs) updated in place to include the column
- **v1.11** (2026-08-05): Email-preauthorized API keys
  - Added `api_keys.allowed_emails` (JSON array of normalized email addresses), allowing an administrator to restrict a key before an OIDC user has been JIT-provisioned. A caller matching either `allowed_emails` or `allowed_user_ids` is authorized; any configured allowlist fails closed for anonymous callers
  - Applied to existing SQLite/Postgres databases by the additive startup migration (`_migrate_table_schema`); schemaless backends need no migration

- **v1.10** (2026-08-04): Per-user API key restriction
  - Added `api_keys.allowed_user_ids` (JSON array of ORBIT `users.id`) — lets an admin restrict a key/adapter to specific logged-in users (including JIT-provisioned Entra/Auth0 users) instead of it being usable by anyone who holds the key. `NULL`/empty preserves current unrestricted behavior
  - Enforced in `ApiKeyService.validate_api_key`/`get_adapter_for_api_key` against the caller's authenticated user id (resolved the same way `get_optional_user` already resolves bearer tokens, including external-provider JWTs via the existing `OIDCValidator`/JIT-provisioning pipeline) — no new identity-verification code was needed
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); MongoDB is schemaless and needs no migration
- **v1.9** (2026-07-31): Audit ledger call-type classification
  - Added `audit_logs.call_type` (`inference`, `embedding`, `image`, `video`, `audio`, `document`) and index `idx_audit_logs_call_type` — lets the admin panel Audit Ledger label and filter rows by the kind of AI call instead of showing every row as "Inference"
  - Set at the usage-recording call site (`record_usage`/`record_media_generation_usage`), not inferred from `provider`/`model` after the fact
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); MongoDB and Elasticsearch need no migration (schemaless / dynamic mapping with an explicit `keyword` type added)
  - Existing rows kept `call_type = NULL`, displayed and filterable as `inference` by the admin panel and API; historical embedding/media rows were not retroactively reclassified
- **v1.8** (2026-07-31): Session ownership binding for chat history
  - Added `chat_history.api_key_hash` (SHA-256 of the creating API key) and index `idx_chat_history_api_key_hash` on `(session_id, api_key_hash)`
  - Closes a cross-tenant IDOR on `DELETE /admin/chat-history/{session_id}` and `DELETE /admin/conversations/{session_id}`, which previously checked only that the caller's key was valid, never that it owned the target session
  - Ownership requires *all* rows in a session to match, and `add_message()` refuses to append to a session owned by another key — together these close an escalation where one injected message authorized deletion of the whole session
  - Non-empty sessions with no owner marker are now denied. A2A `tasks/send`/`tasks/sendSubscribe` now propagate their Bearer key into `process_chat` so their history is attributable
  - Added `conversation_threads.owner_api_key_hash` + index `idx_conversation_threads_owner`, binding a thread to its parent session's owner
  - Extended the same rule to **reads**: context retrieval is authorized before it runs, closing a cross-tenant leak where a caller supplying another tenant's `session_id` had that tenant's conversation replayed into their LLM prompt
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); MongoDB is schemaless and needs no migration
  - **Backfill still pending.** Existing rows keep `api_key_hash = NULL` and fall back to the weaker masked-suffix comparison until backfilled. Pre-v1.8 markerless sessions (e.g. old A2A history) are now undeletable through these endpoints until backfilled
- **v1.7** (2026-07-30): Media (image/video/audio/OCR) usage and cost tracking
  - Added `audit_logs.usage_unit`, `usage_quantity` — discrete-unit billing (images, video seconds, TTS characters, STT seconds, OCR pages) for non-token media requests, alongside the existing token columns; `cost_usd` remains the single summable cost column across both
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); see `docs/token-usage-and-cost-tracking.md`
- **v1.6** (2026-07-29): Token usage and cost tracking
  - Added `audit_logs.prompt_tokens`, `completion_tokens`, `total_tokens`, `reasoning_tokens`, `cost_usd`, `input_rate_per_1m`, `output_rate_per_1m`, `pricing_source`
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`); see `docs/token-usage-and-cost-tracking.md`
- **v1.5** (2026-07-22): Multi-worker adapter reload coordination state
  - Added `adapter_reload_state` table (propagates `/admin/reload-adapters` and `/admin/reload-templates` across `performance.workers` processes; see `server/services/adapter_reload_state.py`)
  - Created automatically on existing databases via `CREATE TABLE IF NOT EXISTS` on startup (no manual migration needed)
- **v1.4** (2026-07-22): Server pause coordination state
  - Added `system_state` table (server pause flag; see `server/services/pause_state.py`)
  - Created automatically on existing databases via `CREATE TABLE IF NOT EXISTS` on startup (no manual migration needed)
- **v1.3** (2026-07-18): Feedback comments
  - Added nullable `feedback.comment` for the optional free-text comment captured on thumbs-down
  - Applied to existing databases via the additive-column migration on startup (`_migrate_table_schema`)
- **v1.2** (2026-07-03): External identity provider support
  - Added `users.provider`, `users.external_id`, and `users.email` (all nullable) for JIT-provisioned Entra ID / Auth0 users
  - Applied to existing databases via the additive-column migration on startup
- **v1.1** (2026-05-26): Audit schema updates
  - `audit_logs.backend` renamed to `audit_logs.provider`
  - Added `audit_logs.model`
  - Added `idx_audit_logs_provider` and `idx_audit_logs_model`
- **v1.0** (2025-10-27): Initial SQLite backend implementation
  - Basic tables for users, sessions, api_keys, system_prompts
  - Chat history and archive tables
  - Full compatibility with MongoDB abstraction layer
