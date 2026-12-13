# Session Ownership in Keyless Lanes — Follow-up to GHSA-3rf4-wv64-52j3

## Summary

The GHSA-3rf4-wv64-52j3 fix (`server/routes/voice_routes.py`) closed the
unauthenticated path into `/ws/voice/{adapter_name}`, added the missing
`authorize_session_access()` call before realtime turns are persisted, and put
`GET /voice/status` behind API-key validation. Three related gaps were found
during that work and deliberately left out of the security patch because they
are opt-in configurations or design cleanups rather than a default-config
bypass. This item tracks them.

1. **Keyless callers can read and write any keyed session** when a deployment
   allows keyless access (`api_keys.allow_default: true`, or keys disabled
   after sessions were created with keys). Affects HTTP chat and the voice
   WebSocket alike. The read side is a cross-tenant disclosure — **this is
   the priority** (see "Rollout").
2. **Shipped realtime adapters don't opt out of the keyless lane.**
3. **`requires_api_key_validation` now carries two unrelated meanings.**

## Status: complete (2026-12-13)

All three items are implemented, each reviewed before the next, and ship
together in one release (`[UNRELEASED]` in the CHANGELOG). §1 was done in five
stages; §3 and §2 followed, together, as planned. An upgraded server refuses
chat history (503) until pre-v2.3 history has owner records, so a release
does not depend on operators remembering the migration.

| Item | Scope | Status |
|------|-------|--------|
| §1 | Session ownership in keyless lanes (stages 1–5 below) | **Done** |
| §3 | `requires_api_key` capability; `requires_api_key_validation` back to its retriever meaning; deprecated voice alias | **Done** |
| §2 | `requires_api_key: true` on every shipped realtime voice adapter | **Done** |

**Follow-ups, not part of this plan:**

- **Remove the deprecated alias** in the release after this one: the
  `uses_deprecated_voice_key_alias()` read in `_handle_voice_websocket`
  (`server/routes/voice_routes.py`), its startup warning
  (`ServiceFactory._warn_deprecated_voice_key_alias()`), and their tests.
- **A2A and `/mcp`** resolve API keys on their own and do not read
  `requires_api_key`; audit them before documenting the flag as covering
  those entry points.
- **Not verified here:** the full test suite, and the MongoDB and Postgres
  backends against live servers (only SQLite was exercised).

| Stage (§1) | Scope | Status |
|-------|-------|--------|
| 1 | Owner records, atomic first-owner claim, write reservation and row stamping | **Done** |
| 2 | Ownership enforced at fetch time: access rules for keyed and keyless callers, visibility predicate, versions | **Done** |
| 3 | Mutations: copy-on-write edits, epoch-bump deletes, version-aware trimming/retention, message-visibility checks on feedback and thread creation | **Done** |
| 4 | Backfill migration (`orbit migrate session-owners`), completion marker and 503 gate, post-cutover legacy-write detection, `allow_default` + issued keys startup warning | **Done** |
| 5 | Admin commands `release-ownership` / `resolve-denied`, audited | **Done** |

### Done in stage 1

- `chat_session_owners` collection/table (`session_id` unique; `inherited`
  stored as JSON text on SQL backends) and `chat_history.owner_epoch`,
  `owner_seq`, `message_key`, with index `(session_id, owner_epoch, owner_seq)`.
- `DatabaseService.find_one_and_update()` on **all three** backends (the plan
  said "both": `PostgresService` exists too). SQLite and Postgres use one
  `UPDATE ... WHERE id = (SELECT ... LIMIT 1) AND <query> RETURNING *`; the
  query is repeated on the outer statement so Postgres re-checks it on the
  latest row version under `READ COMMITTED`. Mongo uses `findOneAndUpdate`
  with `ReturnDocument.AFTER`. A storage failure raises rather than reading as
  "no match".
- `ChatHistoryService.add_message()` claims a session with no record (insert
  against the unique index; the loser of a race reads the winner's record),
  then reserves `seq` with `find_one_and_update({session_id, owner, epoch},
  {$inc: {seq: 1}})` and stamps the row. Both `insert_one()` outcomes on a
  duplicate claim are handled (all backends raise `DatabaseDuplicateKeyError`;
  a `None` return re-reads and fails if no record exists).
- History without an owner record fails closed, after re-reading the record
  once (a concurrent first write may have claimed the session and written its
  row between the lookup and the row count).
- Tests: `server/tests/test_services/test_session_ownership.py`.

### Done in stage 2

- `authorize_session()` decides from the owner record for every caller; its
  `if not api_key: return True` short-circuit is removed, and it fails closed
  on a storage error. `PipelineChatService.authorize_session_access()` (used
  by `/v1/chat`, `/v1/chat/completions`, `/ws/voice`, A2A), `GET`/`DELETE
  /api/threads/{id}` and `GET`/`POST /api/feedback` no longer skip keyless
  callers. Keyless feedback is still allowed without a check when there is no
  chat history service at all.
- `get_context_messages()`, `get_conversation_history()` and the new
  `get_visible_message()` take the caller's key, read the owner record at
  fetch time and query with the visibility predicate built from that
  snapshot. A new session reads as empty and is not claimed by the read.
- `POST /api/threads` authorizes the parent session first, then loads the
  parent message through `get_visible_message()` (a 404 no longer reveals
  messages in foreign sessions).
- The token-usage warning and the language-detection prior pass the caller's
  key. The admin route `GET /admin/chat-history/{session_id}` reads with
  `as_admin=True`: access rules skipped, visibility filter kept; a session
  without an owner record returns no messages.
- Versions are resolved over **every** visible row before any limit, date
  cutoff or token budget applies: reads scan lightweight stubs (id,
  `message_key`, stamps, timestamp) in one unbounded query
  (`find_many(limit=None)`, now supported on all backends), keep the newest
  version per logical message, then load full rows for the selection only.
- Tests cover read denial (service, `/v1/chat`, `/v1/chat/completions`, voice
  WebSocket), the read race, orphaned history, snapshot/unstamped
  invisibility, release with/without history and legacy reads (simulated by
  editing the owner record until stage 5), versions vs. limits and budgets.

### Done in stage 3

- **Copy-on-write edits.** `add_conversation_turn(...,
  regenerate_of_message_id=...)` authorizes against the owner record, finds
  the message's current visible version, and stores each new text as a new
  row (`_store_version()`): same `message_key` and original timestamp,
  reserved and stamped like an insert, `message_hash` unique per reservation
  (`version:<key>:<epoch>:<seq>`) so versions never hit the
  `(session_id, message_hash)` dedup index. The in-place
  `_replace_message_content()` and its `replace_*_message()` wrappers are
  removed. A keyless or foreign edit raises `SessionOwnershipError` instead of
  silently falling back to an insert.
- **Deletes are epoch bumps.** `clear_conversation_history()` applies the
  access rules, then `_start_new_epoch()`:
  `find_one_and_update({session_id, owner, epoch: E}, {$inc: {epoch: 1},
  $set: {seq: 0, inherited: []}})`. Only if it matched are rows stamped at or
  before `E` (and unstamped rows) removed, then the cascade runs; rows the
  owner writes in the new epoch meanwhile survive. `clear_session_history()`
  (no caller) bumps whichever owner holds the record. The row-based
  `_api_key_owns_session()` is removed.
- **Trimming and retention.** All versions of a message share its timestamp,
  and `delete_messages_beyond_token_budget()` now cuts by timestamp alone
  (`timestamp <= boundary`) on all three backends, so a message's versions are
  always trimmed together (before, ties were broken by id, which is random on
  SQL backends). Retention already cuts by timestamp.
- **Message references.** `get_visible_message()` resolves any id of a
  message (its logical id or a version's id) to the current visible version,
  returned under the logical id; history and context also return versions
  under their logical ids. `POST /api/feedback` requires the message to be
  visible to the caller in the session or one of its threads
  (`feedback_message_visible()`), else 404.
- Tests: paused edit before/after reserving across a release, paused delete
  across a release (rows and threads untouched), delete visibility before
  physical cleanup, delete by another key, trimming and retention with
  versions, identical-content versions, version-id resolution, feedback
  visibility (service and route).

**Review fixes (stage 3):**

- **Delete cascade scoped to the epoch bump.** Threads and generation memory
  carry no stamps, so they are tied to what is stamped: a thread belongs to
  the message it was created from and is usable only while that message is
  visible (`thread_parent_visible()`, checked by the thread routes and the
  chat pipeline; 404 otherwise). After the bump the delete collects the ids of
  the rows it covered and removes only threads whose parent message is among
  them. Generation memory is keyed by the session's owner and epoch
  (`generation_memory_scope()`), so the bump makes it unreachable and cleanup
  removes only the old scope's key. A delete of a session without an owner
  record no longer runs the cascade.
- **Edits commit as one turn.** One reservation (`_reserve_seq(count=2)`)
  covers the prompt and reply versions (`_store_edit()`): a release between
  their inserts neither refuses nor splits the edit, and of two concurrent
  edits one wins both halves.
- **Edits cannot recreate trimmed messages.** After inserting, `_store_edit()`
  checks every versioned row still exists; if cleanup removed one, the new
  versions are deleted again and the edit falls back to a new turn. Any
  cleanup after the check removes the versions with the message (same
  timestamp, same epoch).
- **Consistent version resolution.** `_current_version()` resolves the
  reference and the newest version from one read of the session's visible
  stubs, then loads that version by its own id: a concurrent cleanup can make
  the message disappear (None), never return a superseded version.

**Review fixes, round 2 (stage 3):**

- **Edits appear whole.** Version rows carry `edit_id` and `edit_keys` (new
  `chat_history` columns). `_latest_versions()` counts a version only if every
  message of its edit has its version of that edit among the read rows (or is
  itself gone), so a read between an edit's inserts, or after a worker died
  mid-edit, shows the previous prompt and reply.
- **Versions never recreate a removed message.** A version counts only if its
  message's first version is among the read rows. An edit racing a trim is
  invisible from the moment it lands; the post-insert check in `_store_edit()`
  now only tidies up and falls back to a new turn.
- **MongoDB scans without snapshot isolation.** Retention
  (`_delete_first_versions_first()`) and MongoDB trimming
  (`first_version_field`) delete every message's first version before its
  later versions, and reads load the chosen rows together with their first
  versions (`_load_current()`), dropping a version whose first version is
  gone. A scan that missed a newer version deleted under it therefore finds
  the message removed, never shows superseded text. Covered by tests that
  simulate the stale scan on SQLite; not reproduced on a live MongoDB.
- **Paired message removed under a stale scan (round 3).** Retention can
  remove an edited prompt (first version, then its version) while the reply
  survives the cutoff; a scan that captured the prompt but missed its version
  rejected the reply's completed edit. `_latest_versions()` now keeps such
  blocked newer versions (`_blocked_newer`, with the messages that blocked
  them), and `_load_current()` loads them with the blockers' first versions in
  the same final read: if a blocker is gone, the newer version wins.

### Done in stage 4

- **Cutover gate.** `ChatHistoryService.initialize()` calls
  `check_cutover()` (`services/session_owner_migration.py`). History is served
  only when the completion marker exists (`system_state` row
  `chat_session_owners_migrated`, `value_text` = cutover time). With no marker
  and no row lacking an owner stamp (a new or recreated database) the marker
  is written at startup. Otherwise `unavailable_reason` is set, no indexes or
  background tasks start, and every history operation raises
  `ChatHistoryUnavailableError` from `_get_owner_record()`, the one read every
  operation goes through. `PipelineChatService.authorize_session_access()`
  turns it into 503 for chat, voice and A2A; an app-level exception handler
  (`RouteConfigurator._configure_error_handlers()`) does so for the other
  HTTP routes (threads, feedback, admin history, deletes).
- **Old SQL schema.** A SQL table without the v2.3 columns sets the same gate
  with a message to recreate the database. Detected by the new
  `DatabaseService.table_columns()` (`PRAGMA table_info` /
  `information_schema.columns`; `None` on MongoDB), because SQLite reads an
  unknown double-quoted column name as a string literal, so a query never
  fails on it.
- **Migration.** `orbit migrate session-owners [--dry-run] [--yes]` runs
  `server/migrate_main.py` against the database (no server needed). Pass 1
  tallies unstamped rows per session (read-only, offset-paged: stop-the-world,
  so stable); pass 2 creates each record (epoch 0, seq 0, `source:
  "backfill"`) from the mapping table, then stamps the session's rows (0, 0);
  the marker is written last. A run that stopped midway resumes: a session
  with a backfill record gets its remaining rows stamped. A session with
  unstamped rows but a record from a claim (rows an old worker wrote into a
  v2.3 session) is skipped and reported; those rows stay invisible. After the
  marker, the command changes nothing and reports unstamped rows. It refuses
  to run non-interactively without `--yes`; `--dry-run` reports the mapping
  counts only.
- **Post-cutover legacy writes.** At startup, unstamped rows with a timestamp
  after the marker are logged as an error naming up to 20 sessions (a pre-v2.3
  worker is still in service).
- **`allow_default` warning.** `ApiKeyService.initialize()` logs a warning
  when `api_keys.allow_default` is true and any API key is issued.
- **Review fixes (stage 4).**
  - *Verified backfill.* MongoDB reports a failed read or write as `[]`,
    `None` or `False`, so every step is checked with failure-propagating reads:
    the tallied rows must equal the unstamped count, each owner record is read
    back, each session must have no unstamped rows left, and finally the only
    unstamped rows may be those of skipped sessions (and rows without a session
    id). Any shortfall raises `MigrationIncompleteError` without writing the
    marker; the next run resumes.
  - *Marker must persist.* `write_marker()` reads the marker back. At startup a
    marker that did not persist, or a database error during the check, keeps
    history gated ("restart to retry"); the migration fails instead of
    reporting success.
  - *No side effects before the 503.* `DELETE /admin/conversations/{id}`
    checks `ChatHistoryService.ensure_available()` before deleting any file.
  - *Dry run is read-only.* Opening a SQL database creates tables (and a
    missing SQLite file), so `--dry-run` is refused on SQLite/Postgres before
    the database is opened (they are not migrated in place anyway).
  - *Stateless chat while gated.* A session id the server generated because
    the client sent none (`chat_history.session.auto_generate`) is dropped
    while history is gated, so `/v1/chat` and `/v1/chat/completions` serve the
    request without history instead of answering 503; A2A does the same for a
    generated task id. A client-supplied id still gets 503.
- Tests: `tests/test_services/test_session_owner_migration.py` (one test per
  mapping row, the gate on service calls, the chat gate and an HTTP route,
  the old-schema refusal, backfill end to end, dry run, resume, skipped
  sessions, second run, post-cutover legacy writes, the runner's `--yes`
  rule, the CLI command, the warning).

### Done in stage 5

- **Service.** `ChatHistoryService.change_session_owner()` applies an
  ownership change as one conditional `find_one_and_update` matched on the
  owner, epoch and seq just read, retried (up to 5 times) when a write moved
  `seq`. `preview_ownership_change()` reports, per session, the messages the
  current owner sees, how many distinct writers wrote them, and how many become
  visible to the new owner. `keyed_session_ids()` lists `key:`/`legacy:`
  sessions for `--all-keyed`. Refusals raise `OwnershipChangeError`.
- **API.** Two steps per command, admin only (`require_admin`: the change
  can expose a transcript). `POST /admin/chat-sessions/release-ownership/preview`
  (`session_id` or `all_keyed`) and `.../resolve-denied/preview` (`session_id`,
  `owner`) take a required `history` (`with`/`without`, no default; 422
  otherwise) and return the preview plus a `preview_token`. `POST
  /admin/chat-sessions/release-ownership` and `.../resolve-denied` take only
  that token. A refused change is 409.
- **Audit.** The apply routes are in the `AdminAuditMiddleware` route map.
  The handler publishes the verified history choice, the new owner, and every
  session changed (former owner, inherited ranges) and refused, with no cap;
  the actor comes from the admin login. Previews change nothing and are not
  audited, like other read-only admin calls.
- **CLI.** `orbit sessions release-ownership (--session ID | --all-keyed)
  (--with-history | --without-history) [--yes]` and `orbit sessions
  resolve-denied --session ID --owner key:<hash>|keyless (--with-history |
  --without-history) [--yes]`. argparse refuses a missing or double target or
  history choice before any request. The command previews (table and totals),
  then asks; without a terminal and without `--yes` it stops after the
  preview.
- **Review fixes (stage 5).**
  - *Apply only what was previewed, for every caller.* The preview returns a
    `preview_token`: an HMAC-signed payload of the operation, new owner,
    history choice, exact targets (each session's owner and epoch), the admin
    and an expiry (15 minutes). The signing key is generated once and kept in
    `system_state` (`chat_session_ownership_preview_secret`), shared by all
    workers. Applying takes only the token, so targets cannot be supplied
    directly: a changed token is 400, another operation's token 400, another
    admin's 403, an expired one 409. `change_session_owner(expected_owner=,
    expected_epoch=)` refuses a target whose owner or epoch changed since, so a
    keyed session created during the review is not released and one resolved
    or deleted meanwhile is refused.
  - *Partial results are audited.* Every target is attempted; the audit entry
    lists every session changed and refused (`failed`), uncapped, and the
    response is 409 with both lists.
  - *Preview counts messages.* Versions are resolved (`_latest_versions()`)
    before counting, so an edited message counts once, as reads show it.
  - *Every target is shown.* The CLI lists all previewed sessions before asking.
- Tests: `tests/test_services/test_session_ownership_admin.py` (release with
  and without history, in-flight write across a release both ways, paused
  delete across a release, retry when `seq` moves, refused releases, legacy
  release, resolve denied both ways with preview, input validation, the
  configuration transition cycle at service level, the API with dry run,
  `--all-keyed`, 422 and 409, the audit record, and the CLI rules).

### Done in §3

- **Flag.** `capabilities.requires_api_key` (`AdapterCapabilities.requires_api_key`,
  parsed in `from_config` through `adapter_requires_api_key()` in
  `server/adapters/capabilities.py`). It refuses keyless callers under
  `api_keys.allow_default` and has no effect with `api_keys.enabled: false`.
  `requires_api_key_validation` is unchanged and still only controls the
  retriever's `api_key` kwarg.
- **HTTP.** Enforced in the `get_api_key` dependency (`routes_configurator.py`)
  after the adapter is resolved: a keyless request whose adapter sets the flag
  gets 401 `"API key required for this adapter"`, on every route using that
  dependency (`/v1/chat`, `/v1/chat/completions`, `/v1/chat/stop`,
  `/v1/autocomplete`, `/api/threads`, `/api/feedback`). A keyless request under
  `allow_default` resolves to the first enabled adapter, so in practice the
  flag matters there for that adapter.
- **Voice.** `_handle_voice_websocket` refuses a keyless connection when keys
  are enabled and the adapter sets the flag (same message).
- **Review fix: skills.** A skill (explicit, or auto-detected) can route a
  request to another adapter after `get_api_key` ran, so the rule
  (`refuses_keyless()` in `capabilities.py`) is applied again to the adapter
  that serves it: in `RequestContextBuilder.build_context()` after the skill
  swap (raises `ApiKeyRequiredError`, mapped to 401 by an app exception
  handler; a streamed reply ends with the error event, since its status was
  already sent), and in `/v1/autocomplete` after resolving `skill=`. The query
  cache, read before skill routing, now keys keyed and keyless requests apart,
  so a keyed caller's cached skill reply never reaches a keyless caller. Tested
  through the real chat and autocomplete routes.
- **Deprecated alias.** On realtime voice adapters (`REALTIME_STS_ADAPTER_TYPES`,
  now defined in `capabilities.py`), `requires_api_key_validation: true` still
  refuses keyless voice in both modes, as before, and
  `ServiceFactory._warn_deprecated_voice_key_alias()` logs a warning naming
  each such adapter at startup. Retriever adapters that set the old flag for
  its kwarg meaning are not warned about. Remove the alias read in the release
  after this one.
- **Not covered.** A2A (`a2a_routes.py`) and the `/mcp` server resolve keys on
  their own and do not read the flag; they still need the audit the plan asks
  for before the flag can be said to apply there.
- **Adapter SDK.** Every spec asks "Refuse keyless callers
  (api_keys.allow_default)?" (default no) and the templates write
  `requires_api_key: true` when answered yes.
- **Docs.** Capability reference and the `config/adapters.yaml` header comment.
- Tests: `tests/test_routes/test_requires_api_key.py` (HTTP dependency both
  modes, keyed callers, parsing, independence from the retriever kwarg),
  `tests/test_routes/test_voice_routes_auth.py` (voice both modes with and
  without an `ApiKeyService`, keyed callers, the alias in both modes, the
  startup warning), `tests/test_adapters/test_adapter_sdk.py` (rendering).

### Done in §2

- `requires_api_key: true` is set on every shipped realtime voice adapter, not
  only the three the plan named: `open-ai-real-time-voice-chat`,
  `gemini-live-voice-chat` and `open-ai-real-time-translation`
  (`config/adapters/audio.yaml`, enabled by default) and the 15 grounded
  realtime adapters in `intent.yaml`, `qa.yaml`, `hr.yaml`,
  `customer-orders.yaml`, `contact.yaml`, `ev.yaml`, `business-analytics.yaml`,
  `elasticsearch-logs.yaml` and `mongodb-mflix.yaml` (disabled by default; the
  flag protects them once enabled). Decided 2026-12-13: they open the same paid
  sessions. None uses the deprecated alias. `install/default-config/` has no
  realtime adapters. The grounded realtime voice guide's examples include the
  flag.
- Tests (`test_voice_routes_auth.py`) on the shipped
  `open-ai-real-time-voice-chat` config: keyless refused under
  `allow_default` with no upstream session; keyless accepted with
  `api_keys.enabled: false`, with and without an `ApiKeyService`; keyed callers
  accepted in both modes. A test checks that every shipped realtime adapter sets
  the flag and none relies on the alias.

### Decisions taken during implementation

- **Open question (below): `allow_default` + issued keys → startup warning.**
  Keep allowing the combination; log a warning at startup when
  `allow_default: true` and the key store is non-empty. Lands in stage 4.
- **No startup column migration; v2.3 is a breaking schema release.** Per the
  v2.0 clean-schema policy (`docs/sqlite-schema.md`, `docs/postgres-schema.md`),
  the new columns and table exist only in `CREATE TABLE`. A server started on a
  pre-v2.3 SQL database must be **recreated** (decided 2026-12-13): the server
  detects the old table at startup and refuses chat history (503) with a
  message saying so. Chat history on SQLite/Postgres is not carried over; API
  keys and prompts can be, with `utils/scripts/sync_auth_backends.py`. The
  in-place backfill is therefore for MongoDB; it is backend-agnostic, but on a
  current-schema SQL database it finds nothing to do.
- **Marker written automatically when there is nothing to migrate.** A new or
  recreated database, or one whose rows all carry owner stamps, gets the
  completion marker at first start, so new installs never see the 503.
- **Reservation is conditioned on owner *and* epoch**, as specified. A write
  paused across its own owner's delete is refused rather than landing in the
  new epoch.
- **First versions carry no `message_key`**: a row's logical message is
  `message_key`, or its own id. No id is generated before insert, and
  pre-upgrade rows need no key.
- **Versions keep the original timestamp**, so history order is unchanged
  and trimming/retention, which cut by timestamp, remove a message's versions
  together.
- **Message ids stay stable across edits.** Clients keep addressing a message
  by the id it was first stored under (regenerate, feedback, threads), as
  with in-place edits, so reads present versions under their logical id. A
  superseded version's id is therefore *resolved to the current version*
  rather than rejected: no reference ever reaches superseded content.
- **Feedback on thread replies.** OrbitChat sends feedback on a thread reply
  under the parent session id, while the reply is stored under the thread's
  session, so the message check also looks in the session's threads.
- **Trimming counts superseded versions.** The budget walk still sums every
  stored row, so a heavily edited session is trimmed somewhat earlier than its
  visible content alone would require. Conservative, not a leak.
- **Deletes still require an API key** (unchanged route behaviour); a keyless
  owner of a keyless session cannot delete it.
- **Generation memory under the old unscoped key is not migrated.** With chat
  history, memory is read only under the owner/epoch-scoped key, so the first
  generation follow-up after upgrading starts without memory. Deletes still
  remove the unscoped key.
- **No multi-row transactions needed.** Edit atomicity and the
  no-recreation rule are enforced on read, so they hold on every backend and
  across worker crashes: see "Review fixes, round 2" above.

## 1. Keyless access to keyed sessions

### Problem

Session ownership is enforced only when the caller has an API key, on both
the read and the write side:

- **Read.** `ChatHistoryService.authorize_session()`
  (`server/services/chat_history_service.py`) returns `True` whenever
  `api_key` is empty. Both gates rely on it:
  `PipelineChatService.authorize_session_access()` (the up-front 403 on the
  routes) and `ConversationHistoryHandler.get_context()`
  (`server/services/chat_handlers/conversation_history_handler.py`, the
  defense-in-depth check right before the fetch). The fetch itself,
  `ChatHistoryService.get_context_messages(session_id, ...)`, takes no caller
  identity and filters only by `session_id`. A keyless caller naming a keyed
  `session_id` therefore gets the owner's conversation replayed into its LLM
  prompt — a cross-tenant **disclosure**, not just a lockout.
- **Write.** `ChatHistoryService.add_message()` runs the ownership check only
  `if api_key and ...`; with `api_key=None` it appends a row with
  `api_key_hash = NULL` to whatever `session_id` the client supplied.
  Writers: `conversation_history_handler.py` (`store_turn`, HTTP chat) and
  `base_realtime_websocket_handler.py` (`_persist_turn`, OpenAI Realtime and
  Gemini Live).
- **Lockout.** `_api_key_owns_session()` requires *every* row to match the
  caller's hash (`owned == total`), so one NULL-hash row permanently locks the
  owner out (403 on `/v1/chat`, `/v1/chat/completions`, `/api/threads`,
  `/api/feedback`).
- **Write race.** Ownership is decided by separate `count()` queries followed
  by a separate `insert_one()`. Two first writes to an empty session (keyed
  vs keyless, or two different keys) can both see `total == 0`, both insert,
  and leave mixed ownership. With several workers an in-process lock cannot
  prevent this.
- **Read race.** Authorization and fetch are separate steps. A keyless
  request can be authorized while the session is empty, then — after another
  request claims the session and writes the first keyed turn — fetch that
  turn. Authorizing up front is not enough; the fetch must enforce ownership.

Under the default config this is unreachable: `allow_default` defaults to
`false` and is not set in `config/config.yaml`, so every chat and voice entry
point requires a valid key. It becomes reachable when an operator enables
`allow_default` on a deployment that also issues real keys, or disables API
keys on a deployment whose history already holds keyed sessions.

### Ownership model

Two separate questions, answered by two separate mechanisms:

- **Who may access the session** — decided by the session's owner record.
- **Which stored rows are visible** — decided by the *epoch and sequence
  stamps* on each row, checked against the owner record. Visibility never
  depends on the caller's key hash, so admin ownership changes and legacy
  owners cannot drift out of step with the fetch filter.

#### Owner record

`chat_session_owners`, one per session, `session_id` unique:

| Field       | Meaning |
|-------------|---------|
| `owner`     | `key:<sha256 hash>`, `legacy:<masked suffix>`, `keyless`, or `denied` |
| `epoch`     | Integer, starts at 1 on claim (0 for backfilled sessions); bumped on every admin ownership change |
| `seq`       | Last sequence number reserved under the current `epoch` |
| `inherited` | List of `{epoch, max_seq}` from earlier epochs whose rows the current owner may see |
| `source`, `changed_at`, `changed_by` | Audit: `claim` / `backfill` / `release` / `resolve` |

Every message row written after the upgrade carries `owner_epoch` and
`owner_seq`. Backfilled rows get `owner_epoch = 0`, `owner_seq = 0`.
`api_key_hash` keeps being written for audit and compatibility but is no
longer used for visibility.

#### Access rules (same on read and write)

| `owner`                  | Allowed callers |
|--------------------------|-----------------|
| `key:<hash>`             | Callers presenting that key |
| `legacy:<masked suffix>` | Keys whose masked suffix matches (today's fallback, made explicit) |
| `keyless`                | Keyless callers only |
| `denied`                 | Nobody, until an admin resolves it |

- **No record and no history rows:** the session is new. Reads return no
  history; the first write claims it.
- **No record but history rows exist:** **fail closed** (403 / refuse) and
  log it. Never treated as claimable.
- **Ownership markers are never dropped implicitly.** A keyed session stays
  keyed whatever `api_keys.enabled` / `allow_default` say later; keyless
  callers are denied on it in every mode. Only the admin commands change an
  owner.

#### Visibility predicate (same for every owner state)

Given an owner-record snapshot `R` read at fetch time, a row is visible iff

```
row.session_id = R.session_id AND (
     row.owner_epoch = R.epoch AND row.owner_seq <= R.seq          -- current epoch
  OR (row.owner_epoch, row.owner_seq) within some {epoch, max_seq} in R.inherited
)
```

Per state:

- `key:<hash>` claimed fresh: epoch 1 rows only.
- `key:<hash>` / `legacy:<suffix>` / `keyless` from backfill: `epoch = 0`,
  every pre-upgrade row of the session (all stamped epoch 0) is visible —
  so legacy masked rows stay readable by their legacy owner.
- After an admin change (release or resolve): the new epoch's rows, plus
  whatever earlier epochs the command chose to inherit (below).
- `denied`: access is refused before any fetch; no predicate is evaluated.

Rows without `owner_epoch` (written by a pre-upgrade worker after cutover)
match nothing and are therefore invisible to everyone.

**Versions.** Edits are stored as new rows (see "Mutations of existing
history"), each carrying `message_key`, the id of the logical message it
versions (a row's own id for its first version). After applying the predicate,
the fetch keeps, per `message_key`, only the visible row with the highest
`(owner_epoch, owner_seq)`. Pre-upgrade rows are single versions at `(0, 0)`.

### Proposed fix

1. **Atomic first-owner claim.** Before the first write to a session with no
   record, `add_message()` calls `insert_one()` on `chat_session_owners`
   (`epoch = 1`, `seq = 0`), relying on a unique index on `session_id`
   created in `ChatHistoryService._create_indexes()`
   (`create_index(..., unique=True)` is supported by all three database
   backends: MongoDB, SQLite and Postgres).
   If the unique constraint rejects the insert, it reads the existing record
   and applies the access rules. Storage enforces uniqueness, so the guarantee
   holds across workers. Verify whether each backend's `insert_one()` raises
   or returns `None` on a duplicate key, and handle both.
2. **Write reservation.** Each write — insert, edit or delete (see
   "Mutations of existing history") — reserves its sequence number with one
   conditional update on the owner record:
   `update_one({session_id, owner: <caller's owner value>, epoch: E}, {$inc: {seq: 1}})`,
   which must return the post-increment `seq` **atomically**, and stamps the
   row with `owner_epoch = E`, `owner_seq = <reserved seq>`. If the update matches nothing (owner changed,
   epoch bumped, record `denied`), the write is refused with
   `SessionOwnershipError`. **The reservation is the commit point.** A write
   that reserved before an ownership change belongs to the old epoch even if
   its row arrives after the change: it is visible to the new owner exactly
   when the change inherited that epoch (`--with-history`), and invisible
   otherwise. A write that had not reserved when the change landed cannot
   reserve at all and stores nothing.
   `DatabaseService.update_one` only returns a bool, so add a
   `find_one_and_update`-style method (Mongo `findOneAndUpdate` with
   `returnDocument: after`; SQLite `UPDATE ... RETURNING` in one statement).
   A separate read-back is not acceptable: if an ownership change lands
   between the increment and the read, the writer would stamp the old epoch
   with the new epoch's counter.
3. **Claim without a message.** If the claim succeeds but the message insert
   fails, **the claim stands**: the session is owned and empty. The same owner
   may retry and write the first turn; every other caller (other key,
   keyless) is denied. No compensating delete — a delete-then-reclaim window
   would reopen the race. A reserved-but-unwritten `seq` simply leaves a gap.
4. **Ownership enforced at fetch time.** `get_context_messages()` and every
   other history read that feeds a model or a response (thread datasets,
   `/api/threads`, feedback lookups) take the caller identity, read the owner
   record, apply the access rules, and query rows with the visibility
   predicate built from that same snapshot. A reader whose snapshot shows no
   record queries nothing, so a concurrent claim cannot leak rows to it.
   `authorize_session()` keeps its up-front role (fast 403 before work
   starts); its `if not api_key: return True` short-circuit is removed.
5. **Admin ownership changes.** Both are a single conditional update on the
   owner record — `update_one({session_id, epoch: E, seq: S}, {owner: <new>,
   epoch: E+1, seq: 0, inherited: <...>})` — retried if `seq` moved between
   read and update. Once it lands, the former owner can no longer reserve, so
   it can neither add nor change anything the new owner sees.

   **The history choice is mandatory.** Each command requires exactly one of
   `--with-history` / `--without-history` and refuses to run with neither
   (no default), including for bulk `--all-keyed`. Both choices disclose or
   hide something consequential: a release can expose a keyed transcript to
   anonymous callers, and resolving a `denied` session can expose several
   writers' messages to one owner. Before applying, the command prints what
   becomes visible to whom (sessions, message counts, and for `denied`
   sessions the number of distinct writers) and asks for confirmation;
   non-interactive runs must also pass `--yes`. The choice is recorded in the
   audit entry.
   - `orbit sessions release-ownership (--session ID | --all-keyed)
     (--with-history | --without-history) [--yes]` sets `owner = keyless`.
     `--with-history` sets `inherited` to the previous `inherited` entries
     plus `{E, S}`: every message stored under the former owner becomes
     visible to keyless callers — including writes the former owner had
     already reserved at the cutover whose rows arrive afterwards (see
     "Write reservation"). `--without-history` keeps `inherited` empty: the
     session id stays usable, old rows stay stored but invisible.
   - `orbit sessions resolve-denied --session ID --owner key:<hash>|keyless
     (--with-history | --without-history) [--yes]` resolves a `denied`
     session. For a backfilled `denied` session `--with-history` inherits
     `{0, 0}`, i.e. every pre-upgrade row, including those of other writers.
   - Both commands are audited (who, when, old owner, new owner, history
     choice, inherited ranges).
6. **Mutations of existing history.** See "Mutations of existing history".
7. **Backfill with a stop-the-world cutover.** See "Backfill and cutover".

### Mutations of existing history

Every caller-initiated change to stored history goes through the same
reservation as an insert, so one rule — *the reservation is the commit point*
— governs inserts, edits and deletes alike. No caller path modifies or deletes
a visible row in place.

- **Edits and regenerations** — `add_conversation_turn(...,
  regenerate_of_message_id=...)`, `replace_assistant_message()`,
  `replace_user_message()` (today `_replace_message_content()`, which updates
  rows in place). These become **copy-on-write**: the new content is inserted
  as a new row with the same `message_key`, reserved and stamped like any
  insert. The fetch picks the newest visible version (see "Versions").
  Consequences:
  - A former owner's edit that had not reserved when an ownership change
    landed is refused and stores nothing.
  - One that reserved before the change belongs to the old epoch: visible
    only under `--with-history`, and it can never override an edit made by
    the new owner, whose rows have a higher epoch.
  - Check the `(session_id, message_hash)` unique dedup index: versions of
    one message must not collide with it (exclude version rows from it or
    include `message_key`/`owner_seq` in the key).
- **Session deletes** — `clear_conversation_history()`,
  `clear_session_history()`, and the cascade in `_cascade_delete_session()`
  (threads, files, generation memory). A delete is first an **epoch bump that
  keeps the owner**:
  `update_one({session_id, owner: <caller's owner value>, epoch: E}, {epoch: E+1, seq: 0, inherited: []})`.
  That makes every existing row invisible at once and is itself conditioned on
  the caller still being the owner. Only after it succeeds are rows and
  cascaded data physically removed (best-effort cleanup of rows that are
  already invisible). A former owner's paused delete that resumes after a
  release fails the condition (owner changed) and deletes nothing; a delete
  and a release racing each other are ordered by whichever conditional update
  lands first. The session id stays usable by the same owner afterwards, as
  today.
- **System maintenance** is not caller-initiated and is not reserved:
  token-count updates (`_tokenization_worker`, `_backfill_token_counts`)
  change metadata only; rolling-window trimming (`_cleanup_excess_messages` /
  `delete_messages_beyond_token_budget`) and retention
  (`_cleanup_old_conversations`, `_cleanup_inactive_sessions`) delete by age
  or budget regardless of owner. Update them to treat a logical message's
  versions as one unit (trim or expire all versions together, never just the
  newest, which would resurrect an older one).
- **Other history-referencing writes** — `/api/feedback` and thread creation
  from a message — must check that the referenced message is visible to the
  caller under the fetch rules before writing.

### Backfill and cutover

The migration (`orbit migrate session-owners`) maps each existing session
from its rows. "Unmarked" means `api_key_hash IS NULL AND api_key IS NULL`.

| Rows in the session | Owner |
|---------------------|-------|
| One distinct `api_key_hash`, no NULL-hash rows | `key:<hash>` |
| One distinct `api_key_hash` plus any NULL-hash rows (unmarked or legacy-masked) | `denied` |
| Several distinct `api_key_hash` values | `denied` |
| All NULL-hash, one distinct masked `api_key`, no unmarked rows | `legacy:<suffix>` |
| All NULL-hash, masked `api_key` mixed with unmarked rows, or several masked keys | `denied` |
| All unmarked | `keyless` |

It stamps every existing row `owner_epoch = 0`, `owner_seq = 0`, writes the
owner records with `epoch = 0`, and records a completion marker.

SQLite and Postgres databases created before v2.3 are not migrated in place:
they must be recreated (see "Decisions taken during implementation"). The
procedure below is for MongoDB.

Cutover procedure (this upgrade does **not** support a rolling deploy):

1. **Drain every history writer of the old version** — all ORBIT server
   workers/replicas, before the migration starts. A write landing mid-backfill
   could create a session the migration has already passed over, or add a row
   after a session was classified.
2. Run the migration: `orbit migrate session-owners` (`--dry-run` first to
   see the mapping counts).
3. Start only upgraded workers. On startup, when chat history is enabled and
   the marker is absent, an upgraded server refuses to serve history-backed
   routes (chat, voice, threads, feedback) with 503; other routes start
   normally. (Without pre-v2.3 rows, as on a new database, the marker is
   written at startup.)
4. **Keep old-version workers out of service permanently after cutover.** The
   upgrade guide and CHANGELOG state this explicitly.

Defense in depth if an old worker does write after cutover: its rows carry no
`owner_epoch`, so the visibility predicate never returns them; a session it
creates has history but no owner record, so it fails closed. Upgraded workers
also count rows with `owner_epoch` missing and `timestamp` after the marker,
and log an error naming the session if any are found.

### Acceptance criteria

- **Read denial:** with `allow_default: true`, a keyless `/v1/chat` request
  naming a keyed session gets 403, and none of the owner's messages reach the
  model context (assert on the prompt passed to the inference step).
- **Write denial:** the same request writes no row; the owner can still read
  and continue the session afterwards.
- Same two checks over `/ws/voice/{adapter}` (extend
  `server/tests/test_routes/test_voice_routes_auth.py`): denial is sent, no
  handler is constructed, no row written.
- **Write race:** a keyed and a keyless first write (and, separately, two
  different keys) fired concurrently at the same empty session
  (`asyncio.gather`; SQLite in unit tests, Mongo in integration). Exactly one
  claims; the other gets `SessionOwnershipError`; the session never holds
  mixed ownership.
- **Read race:** a keyless reader is paused (injected `asyncio.Event`)
  between authorization and fetch; meanwhile a keyed writer claims the
  session and writes a turn; the reader resumes and receives none of the
  keyed turn, and its own later write is refused.
- **Claim without message:** inject a failure into the message insert after
  a successful claim. The owner record exists with zero rows; a retry by the
  same key succeeds; a different key and a keyless caller are both denied.
- **Fail closed on missing record:** a session with history rows but no owner
  record is denied to keyed and keyless callers alike, on read and write.
- **Release with history:** key A writes 3 turns; release `--with-history`;
  a keyless caller sees all 3 and can append; key A is denied.
- **Release without history:** same setup, `--without-history`; the keyless
  caller sees 0 rows and can append; the 3 old rows are still stored.
- **Release vs. in-flight write:** key A reserves a seq, is paused before its
  row insert; release runs; A resumes and inserts. With `--with-history` the
  row (reserved before the release, arriving after it) is visible to the new
  owner; a second write by A attempted after the release fails to reserve and
  stores nothing. With `--without-history` neither is visible.
- **Release vs. paused edit:** key A starts an edit (regenerate) of a stored
  message and is paused after authorization, before reserving; the session
  is released `--with-history`; A resumes. The edit is refused, no row is
  written, and the keyless owner still sees the original content. Variant:
  A is paused *after* reserving; on resume its version is stored under the
  old epoch, and a subsequent edit of the same message by the new owner is
  what the new owner sees.
- **Release vs. paused delete:** key A starts `clear_conversation_history`
  and is paused before its epoch bump; the session is released
  `--with-history`; A resumes. The delete is refused, nothing is removed
  (rows, threads, files, generation memory), and the new owner still sees
  the full history.
- **Delete visibility:** after a successful delete by the owner, the history
  is empty to that owner immediately, even before physical cleanup finishes,
  and the owner can keep using the session id.
- **Mandatory history choice:** `release-ownership` and `resolve-denied`
  (single session and `--all-keyed`) exit with an error and change nothing
  when neither `--with-history` nor `--without-history` is given, or when
  both are; non-interactive runs without `--yes` change nothing.
- **Maintenance and versions:** rolling-window trimming and retention never
  leave an older version of a message visible after removing its newest
  version.
- **Legacy reads:** a backfilled `legacy:<suffix>` session returns its
  pre-upgrade rows to the matching key; after release `--with-history`, the
  same rows are visible to keyless callers.
- **Resolve denied:** a backfilled `denied` session resolved to `key:A`
  `--with-history` shows all pre-upgrade rows to A; `--without-history`
  shows none.
- **Backfill mapping:** one table-driven test per row of the mapping table,
  explicitly including *one distinct hash plus unmarked rows → `denied`* and
  *one distinct hash plus legacy-masked rows → `denied`*. History routes
  return 503 before the marker exists and serve normally after.
- **Post-cutover legacy write:** a row inserted without `owner_epoch` after
  the marker is invisible to every caller and triggers the logged error; a
  new session created that way fails closed.
- **Configuration transition, full cycle:**
  1. keys enabled: key A creates sessions S1 and S3;
  2. restart with `api_keys.enabled: false`: a keyless request on S1 is
     denied; a new keyless session S2 works;
  3. release S1 `--with-history`: keyless access to S1 works and shows A's
     earlier turns;
  4. restart with `api_keys.enabled: true`: key A is denied on S1 (now
     `keyless`) and on S2; S3 (never released) is still readable and
     writable by key A; keyless callers are refused on all three unless
     `allow_default` is on, and then only on S1 and S2.
- Existing `chat_history_service` ownership tests still pass (updated where
  they asserted the old caller-hash visibility).

### Open question (decided)

Should `allow_default` and issued API keys be allowed together at all? An
alternative is to log a startup warning (or refuse to start) when
`allow_default: true` and the key store is non-empty. Decide before
implementing; the ownership changes above are needed either way.

**Decision (2026-12-12): startup warning.** The combination stays allowed;
the server logs a warning at startup when `allow_default: true` and the key
store is non-empty. Implemented in stage 4.

## 2. Realtime adapters should refuse the keyless lane

### Problem

The three realtime speech-to-speech adapters in `config/adapters/audio.yaml`
(`open-ai-real-time-voice-chat`, `gemini-live-voice-chat`,
`open-ai-real-time-translation`) ship with
`requires_api_key_validation: false`. With `allow_default: true`, anyone can
open a paid OpenAI Realtime / Gemini Live session through them.

Setting the *current* flag to `true` is not a drop-in fix: in
`_handle_voice_websocket` the check `requires_auth and not api_key` fires in
both keyless modes, so it would also break keyless voice for deployments
running `api_keys.enabled: false` — a compatibility change those operators
did not ask for.

### Proposed fix

Ship this together with §3: set the **new** `requires_api_key: true` flag on
the three realtime adapters in `config/adapters/audio.yaml` (they are not part
of `install/default-config/`, so nothing to mirror there). Do not set
`requires_api_key_validation` on them; that name is reserved as a deprecated
alias for existing operator configs (§3).

`requires_api_key` closes the `allow_default` lane only. With
`api_keys.enabled: false` there are no keys to present, so the adapter stays
usable keylessly — operators who disabled keys keep working voice. (If the
decision is instead to block keyless voice in both modes, document it in the
CHANGELOG as a breaking change for `enabled: false` deployments.)

### Acceptance criteria

- `allow_default: true`, keyless `/ws/voice/open-ai-real-time-voice-chat`:
  denied with `"API key required for this adapter"`, no upstream session.
- `api_keys.enabled: false`, keyless connection to the same adapter: connects
  (with and without an initialized `ApiKeyService`).
- Keyed connections unaffected in both modes (orbitchat proxy and
  `clients/realtime-voice` both send `api_key`).

## 3. Split the overloaded `requires_api_key_validation` flag

### Problem

`AdapterCapabilities.requires_api_key_validation`
(`server/adapters/capabilities.py`) is documented as "needs api_key for
ownership validation" and controls whether the API key is forwarded to the
retriever as a kwarg (file/QA adapters scope documents by key). The voice
route now also reads the raw config value to mean "refuse keyless callers."
Those are different concerns: an operator enabling the gate on a retriever
adapter would also change retriever kwargs, and vice versa.

### Proposed fix

Introduce `requires_api_key: bool` ("never serve this adapter through the
`allow_default` lane"; no effect when `api_keys.enabled: false`), parsed in
`AdapterCapabilities.from_config`. Enforce it in:

- `_handle_voice_websocket` (`server/routes/voice_routes.py`);
- the HTTP `get_api_key` dependency in `server/routes/routes_configurator.py`,
  which today guards `/v1/chat`, `/v1/chat/completions`, `/v1/chat/stop`,
  `/v1/autocomplete`, `/api/threads` (POST/GET/DELETE) and `/api/feedback`
  (POST/GET).

Other entry points that resolve keys on their own — A2A
(`server/routes/a2a_routes.py`) and the `/mcp` server — are not covered by
that dependency; audit them separately before claiming the flag applies
there.

Deprecated alias: the voice route keeps honoring
`requires_api_key_validation: true` from existing operator configs for one
release, with its current semantics (blocks keyless in both modes) and a
startup deprecation warning naming the adapter; then remove that read. Shipped
configs never use the alias. Update the adapter SDK spec
(`server/adapter_sdk/specs.py`) and docs.

### Acceptance criteria

- New flag documented and parsed; unit tests for `from_config`.
- HTTP (on the routes listed above) and WebSocket tests: an adapter with
  `requires_api_key: true` rejects a keyless request under
  `allow_default: true` and accepts one under `api_keys.enabled: false`.
- An operator config with only `requires_api_key_validation: true` still
  blocks keyless voice and logs the deprecation warning.
- Retriever kwarg behavior unchanged for adapters that set
  `requires_api_key_validation`.

## Rollout

- **Release A — §1 (priority).** The HTTP read-side disclosure stays open in
  mixed-mode deployments until §1 ships; the realtime flags do not touch it.
  Release A carries the owner records, row stamping, the gated backfill
  migration with its stop-the-world cutover, fetch-time enforcement, and the
  admin commands. The CHANGELOG and upgrade guide must call out: drain all
  old workers before migrating, no rolling deploy, keep old workers out of
  service afterwards, and keyed sessions stay unavailable to keyless callers
  after keys are disabled until released.
- **If §1 slips past Release A**, record the deferral here with a reason and
  a target release, and publish interim guidance for operators until it
  ships:
  - do not combine `api_keys.allow_default: true` with issued API keys; and
  - **keep API keys enabled** (`api_keys.enabled: true`) on any deployment
    whose chat history already contains keyed sessions — disabling keys
    reopens the same keyless read/write path to those sessions.
- **Release A (if ready) or A+1 — §3 + §2 together.** New flag, shipped
  realtime adapters set `requires_api_key: true`, alias kept for operator
  configs. No behavior change for `api_keys.enabled: false` deployments.
- **The release after §3 — remove the alias read** from the voice route.

**Outcome:** §1, §3 and §2 all landed for Release A, so no deferral or interim
guidance was needed. The alias removal remains for the following release (see
"Status").
