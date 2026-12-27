# Cost Alerts and Notifications — Implementation Plan

> **Status:** done. All of this plan is built.
> `[x]` is built and tested, `[ ]` is still to build.
>
> **Part 1, budgets (done):** rules in `config/notifications.yaml`, validated at
> startup; the spend per rule and period; and the read-only
> `GET /admin/observability/budgets`. See "Cost budgets" in
> `docs/token-usage-and-cost-tracking.md`. Beyond this plan, it also has weekly
> budgets and a `timezone` per rule.
>
> **Part 2, alerts:**
> 1. Settings, `server/services/notification_transports.py`: done.
> 2. Storage, `server/services/alert_delivery_store.py`: done.
> 3. Webhook, `WebhookTransport` in `notification_transports.py` and
>    `server/services/alert_dispatcher.py`: done.
> 4. Background evaluation, `server/services/cost_alert_scheduler.py`: done, with
>    logs and user docs ("Cost alerts" in `docs/token-usage-and-cost-tracking.md`).
> 5. Prometheus counters, in `server/services/metrics_service.py`: done.

## Summary

Build a transport-neutral cost-alerting system on ORBIT's existing audit cost
aggregates.

The first release will:

- [x] Support webhook notifications.
- [x] Manage rules through YAML.
- [x] Evaluate global or exact-match filtered budgets by provider, model, adapter,
  user, or API key.
- [x] Support daily and monthly calendar budgets in a configured timezone.
- [x] Notify once per threshold, coalescing multiple newly crossed thresholds into
  the highest alert.
- [x] Persist delivery state and retry failures safely across restarts and workers.
- [x] Treat calculated spend as a lower bound when usage is unpriced or unreported.

## Configuration and interfaces

- [x] Add an imported `config/notifications.yaml`, mirrored in
  `install/default-config` and imported by the basic Docker image, disabled by
  default.
- [x] The `cost_alerts` section, with `evaluation_interval_seconds` (10 to 86400)
  and a rule's `transports`.
- [x] The `notifications` section.
- [x] Both are in the shipped files. The rule's `transports` is commented out, so
  budgets can be enabled without a webhook.

The complete file will be:

```yaml
notifications:
  transports:
    operations:
      type: webhook
      url: ${ORBIT_COST_ALERT_WEBHOOK_URL:-}
      signing_secret: ${ORBIT_COST_ALERT_WEBHOOK_SECRET:-}
      timeout_seconds: 10
      max_attempts: 5
      allow_insecure_http: false
      allow_private_network: false

cost_alerts:
  enabled: false
  timezone: UTC
  evaluation_interval_seconds: 60
  rules:
    - id: monthly-total
      enabled: true
      period: month
      budget_usd: 500
      thresholds_percent: [80, 100, 120]
      filters: {}
      transports: [operations]
```

Rules may use exact-match `provider`, `model`, `adapter_name`, `user_id`, and
`api_key` filters — the last scopes a budget to one client, identified by the
stable key id from `docs/roadmap/costs-by-api-key.md` Phase 4 (falling back to
the masked value for a key that has never written an id-bearing audit row,
same as the Costs tab). Validate:

- [x] Unique rule IDs.
- [x] Unique transport IDs. YAML keeps only the last of two equal keys, so the config
  loader records repeated names under `notifications` and startup refuses them.
- [x] Positive budgets.
- [x] Unique, ascending, positive thresholds.
- [x] Supported periods.
- [x] Referenced transports.
- [x] HTTPS webhook URLs with a valid host, unless `allow_insecure_http` is set,
  which must be a recognized true or false value.
- [x] A `signing_secret` of at least 16 characters.
- [x] Required secrets of every transport that an active rule uses. Others are not
  checked, so budgets work without a webhook.
- [x] An `api_key` filter that is a key's id or masked value, never the key itself.

- [x] Transport contract: `send(delivery_id, payload, now)` returns a `SendResult`.
  Webhook is the only type, so there is no registry; the dispatcher takes a
  mapping of transport names to objects with that method.
- [x] Versioned payload (`alert_payload`, `"version": 1`): event and delivery IDs,
  rule, period, timezone, filters, budget, spend, percentage, the threshold and
  all thresholds passed, request count, `requests_without_price` (unpriced and
  unreported together, as in the endpoint), `is_lower_bound`, and timestamps.

Every request has these headers:

| Header | Value |
|---|---|
| `Idempotency-Key` | The delivery ID, the same on every retry |
| `X-Orbit-Timestamp` | Unix time of this attempt |
| `X-Orbit-Signature` | `sha256=` + hex HMAC-SHA256, keyed with `signing_secret`, of the timestamp, a `.` and the exact body |

Receivers should compare the signature in constant time and refuse old
timestamps, so that a captured request can't be replayed.

## Implementation design

### Service lifecycle

- [x] Add a `CostAlertService` (`server/services/cost_alert_service.py`), created
  after the audit service.
- [x] `CostAlertScheduler` starts after database, audit and pricing, and only when a
  rule has `transports`.
- [x] Evaluation and sending are two background tasks, so neither delays the other.
- [x] Cancel background tasks and release delivery leases during graceful
  shutdown.
- [x] Do not create tasks or make outbound requests when cost alerts are disabled.
- [x] **Restart required for rule changes in v1.** `cost_alerts`/`notifications`
  config is loaded at startup, consistent with `pricing.yaml` and every other
  imported config file — no hot-reload path. Editing rules or transports
  requires a server restart to take effect; document this plainly in the
  admin-facing docs so operators don't expect a `reload-adapters`-style
  live update. Revisit hot-reload only if this becomes a real operational
  pain point post-launch. An invalid rule stops startup, but doesn't block
  adapter or MCP reloads.

### Cost evaluation

- [x] Calculate calendar-day and calendar-month boundaries with `zoneinfo`.
- [x] Query the existing audit aggregate for each enabled rule.
- [x] **Filters are in place on all four audit backends** (SQLite, Postgres,
  MongoDB, and Elasticsearch): `aggregate_usage()` accepts `provider`/
  `adapter_name`/`model`/`user_id`/`call_type`/`api_key` (see each strategy's
  `_FILTERABLE_DIMENSIONS`), so alert rules need no further backend work for
  them. `api_key` resolves the Phase 4 stable id with a masked-value
  fallback. `user_id` is an exact match, also available as a query parameter
  of `GET /admin/observability/usage` and from the Costs tab.
- [x] Add a strict aggregation path for alerts so backend failures are recorded as
  evaluation failures instead of appearing as zero spend
  (`AuditService.aggregate_usage_strict`). It also refuses partial
  Elasticsearch answers.
- [x] Compare known `cost_usd` against each configured percentage of `budget_usd`.
- [x] If multiple unseen thresholds are crossed in one evaluation, enqueue only
  the highest notification and persist the lower thresholds as
  coalesced/satisfied (`AlertDeliveryStore.enqueue`).
- [x] Reset threshold state naturally when a new calendar period begins: the
  period is part of the row's ID.
- [x] Call it from the background evaluation. Every period that ended since
  the last check is checked once more, until that works, without holding back the
  current one.
- [x] Never estimate missing costs. Continue evaluating known spend and label it
  as a lower bound (`is_lower_bound`, `requests_without_price`). Requests with
  `pricing_source: "partial"` count as missing a price; messages blocked by
  moderation before any model call don't.
- [x] Include these pricing-coverage gaps in the webhook payload.

### Durable delivery

- [x] Persist threshold and delivery records in the shared application database,
  supporting SQLite, PostgreSQL, and MongoDB (the internal-services backends —
  Elasticsearch is an audit-only backend and never stores this state regardless
  of which backend audit events use).
- [x] Use deterministic IDs derived from the rule, period, threshold, and
  transport. One table, `cost_alert_deliveries`, holds both the thresholds and
  the deliveries.
- [x] States: `pending`, `delivering`, `retry`, `delivered`, `dead`, `coalesced`.
- [x] Store the attempt count, response status, and error. One column, `due_at`,
  is both the next attempt time and the lease expiry.
- [x] Atomically claim deliveries so multiple workers cannot send the same event
  concurrently, and reclaim expired leases after worker failure. The attempt
  number guards the result, so a stalled worker can't overwrite another's.
- [x] Store only fixed texts, the HTTP status or the type of a network error, never
  the URL, the secret or the receiver's answer.

Delivery remains at-least-once; webhook receivers should use the idempotency key
to collapse the narrow send-before-ack failure window.

- [x] Network errors, timeouts, HTTP 408/429 and 5xx are retried after 30 seconds,
  doubled each time, or after `Retry-After` if longer; at most an hour. Any other
  answer outside 2xx, including a redirect, fails permanently.

### Webhook security and observability

- [x] Require HTTPS unless `allow_insecure_http` is explicitly enabled. Certificates
  are always verified.
- [x] Sign the time and the exact request body with the HMAC-SHA256 secret.
- [x] Refuse private, loopback and carrier-grade NAT addresses unless
  `allow_private_network` is set. Cloud metadata addresses and
  `security.ssrf_denylist` are always refused, also inside an IPv6 address.
- [x] Check the resolved address that is then connected to, so a DNS answer can't
  change in between. Follow no redirects and use no proxy.
- [x] Never log or store webhook credentials, authorization headers, signatures or
  the receiver's answer.
- [x] Only administrators decide where alerts go: `notifications` in an adapter file,
  which operators can write, is ignored.
- [x] Log delivery attempts, retries and dead-lettered notifications.
- [x] Log failed evaluations and threshold crossings.
- [x] A timestamp of the last alert given up, for alert rules: a counter misses a
  failure before the first scrape after a start.
- [x] Prometheus counters for evaluations and deliveries, labelled by status
  and transport without exposing rule secrets or recipient URLs.

## Test plan

### Configuration

- [x] Enabled and disabled configurations.
- [x] Environment-resolved URLs and secrets.
- [x] Duplicate rule IDs, malformed budgets, invalid thresholds, and unsupported
  periods.
- [x] Duplicate and missing transports, and insecure or malformed URLs.

### Evaluation

- [x] Daily and monthly boundaries.
- [x] Configured timezone and daylight-saving transitions.
- [x] Period resets.
- [x] Global and exact provider, model, adapter, user, and API key filters —
  the last against both a Phase-4 stable id and, for a key that has never
  written an id-bearing row, its masked value.
- [x] One event per threshold and period (in the store).
- [x] Multi-threshold jump coalescing (in the store).
- [x] Known spend with unpriced or partly priced requests, reported by the endpoint.
- [x] Known-spend alerts containing unpriced or unreported requests.
- [x] Aggregate-backend failures that must not be interpreted as zero spend.

### Delivery

- [x] Versioned payload serialization.
- [x] HMAC signatures and idempotency headers.
- [x] HTTP 2xx success.
- [x] Permanent HTTP 4xx failures.
- [x] HTTP 408/429/5xx retries.
- [x] `Retry-After`, timeouts, exponential backoff, and maximum attempts.
- [x] Lease recovery after worker termination.
- [x] Restart deduplication and concurrent-worker claims.
- [x] Secret and header redaction in logs.
- [x] Refused addresses, changing DNS answers, redirects, proxies and untrusted
  certificates (`test_webhook_alerts.py`).

### Storage and compatibility

- [x] Backend contract tests for SQLite, PostgreSQL, and MongoDB outbox state
  (`test_alert_delivery_store.py`). Not yet run on a live PostgreSQL server.
- [x] Rule-evaluation tests exercising a `user_id`-filtered and an
  `api_key`-filtered rule end to end (`TestCostBudgetContract`). The aggregate filters themselves are
  already covered per backend: `user_id` in
  `server/tests/test_services/test_audit_user_filter.py`, `api_key` from
  `docs/roadmap/costs-by-api-key.md` Phase 3/4. Elasticsearch has no
  outbox-state tests (it never stores that data — see "Durable delivery"
  above).
- [x] Schema creation. The table is new and created at startup, so existing
  installations need no migration.
- [x] Existing cost tracking and observability behavior remains unchanged when
  alerts are disabled.

## Assumptions

- Webhook is the only initial transport; email is a future transport using the
  same interface and outbox.
- Rules are YAML-managed with no admin CRUD API or UI in the first release.
- Budgets use estimated local pricing, not provider billing APIs.
- Crossing a budget sends notifications but does not block inference requests.
- Cost alerting requires inference audit events and cost tracking to be enabled.

## Known gaps in v1

- **Evaluation cadence vs. real-time spend.** A 60s poll interval means a
  runaway spend spike (e.g. a bug looping an expensive model call) can exceed
  a configured budget by a meaningful margin before the first alert fires.
  This is an accepted tradeoff for a notification feature (vs. a hard spend
  cap), not an oversight — document it in user-facing docs so operators don't
  assume near-real-time enforcement.
- **No hard spend enforcement (deliberate v1 decision).** Crossing a budget
  only notifies — it never blocks or throttles inference. "Budget alert"
  language can imply enforcement to some readers, so this is called out
  explicitly: notification-only is the intended v1 scope, not a gap to
  revisit before implementation.
- **Rule/transport changes require a restart.** No hot-reload path for
  `cost_alerts`/`notifications` config in v1 (see "Service lifecycle" above)
  — consistent with `pricing.yaml` and other imported config, but worth
  surfacing here as a deliberate v1 constraint rather than only in the
  lifecycle section.
