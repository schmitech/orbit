# ORBIT Security Architecture

## 1. Introduction

**ORBIT (Open Retrieval-Based Inference Toolkit)** is an open-source AI gateway, retrieval engine, and agent protocol host. It can be deployed on-premises, in private cloud environments, or in isolated air-gapped networks.

ORBIT's core application code and gateway configuration features are distributed under the Apache 2.0 open-source license. Certain capabilities connect to separately operated infrastructure dependencies (e.g. external OIDC Identity Providers like Entra ID/Auth0, the self-hosted Presidio HTTP PII analyzer, cloud secret managers, or cloud object stores).

Achieving compliance for a specific deployment requires validating ORBIT's technical capabilities alongside deployment-specific operational controls, network security, host hardening, storage infrastructure, external service governance, and administrative procedures.

---

## 2. NIST SP 800-53 Rev. 5 Technical Control Mapping

This section maps ORBIT's documented features to NIST SP 800-53 (Rev. 5) control objectives using a three-part analysis:
1. **Documented Capability**: The specific feature implemented in ORBIT.
2. **Potential Control Contribution**: The NIST SP 800-53 control objective supported by the capability.
3. **Deployment Evidence & Responsibilities Required**: Mandatory operational procedures, infrastructure controls, and assessor evidence required.

### 2.1 Access Control (AC)

| NIST Control | Documented Capability | Potential Control Contribution | Deployment Evidence & Responsibilities Required |
| :--- | :--- | :--- | :--- |
| **AC-2 Account Management** | **Deny-by-Default Identity Allowlisting**: `auth.providers.access_control: allowlist` enforces rule-based access control. External Entra ID and Auth0 users can be pre-cleared by email, user ID, or OIDC provider-subject before account provisioning (`orbit user allowlist`, Admin UI, `/auth/allowlist`). | Supports pre-provisioning verification and structured identity lifecycle management for federated accounts. | Evaluators must configure `auth.providers.access_control: allowlist`, verify rule synchronization, and review user provisioning logs. Reference: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md). |
| **AC-3 Access Enforcement** | **6-Role RBAC & Granular Permissions**: Enforces 6 documented roles (`admin`, `operator`, `auditor`, `analyst`, `user-manager`, `user`) covering 11 discrete permissions. API keys can be bound to specific adapters, users, email allowlists, and request quotas. | Provides role-based enforcement over system routes, configuration management, and model proxy paths. | Assessors must verify role bindings in `users` and `api_keys` schema tables and review authorization test suites. <br>Admin IP allowlisting (`auth.admin_ip_allowlist`) further restricts admin dashboard and admin-scoped API access to designated CIDR ranges, opt-in and independent of RBAC ([implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-6-auth-admin-ip-allowlist.md)). References: [RBAC Architecture](https://github.com/schmitech/orbit/blob/main/docs/rbac-architecture.md), [API Keys Guide](https://github.com/schmitech/orbit/blob/main/docs/api-keys.md). |
| **AC-6 Least Privilege** | **OIDC Role Mapping & Adapter Scoping**: Federated JWTs are cryptographically validated against configured IdPs and mapped to local ORBIT users with baseline role assignment set by `auth.providers.default_role` (defaults to `user`). Administrative permissions are assigned locally. | Enables least-privilege scoping for end-user chat/API sessions versus administrative sessions. | System administrators must audit `default_role` settings and verify that administrative permissions are granted only to vetted users. Reference: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md). |
| **AC-7 Unsuccessful Logon Attempts** | **Login Rate Limiting & Durable Account Lockout**: Password and SSO login surfaces enforce configurable, cache-backed fixed-window limits using independent per-IP and normalized-username buckets, with an in-memory fallback when the cache is unavailable. Local-password accounts also persist consecutive failures and automatically lock for a configured duration; the counter is reset after a successful login or configured stale-failure window. The lockout check is applied before password hashing, including WebSocket Basic authentication. | Supports brute-force throttling and limits repeated unsuccessful authentication attempts against both source addresses and target identities. Durable, automatically expiring lockout completes this AC-7 control contribution for local-password accounts. | [Login Rate Limiting evidence](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-1-auth-login-rate-limiting.md) and [Account Lockout evidence](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-3-auth-account-lockout.md) document the implementation and verification coverage. System administrators must configure `auth.login_rate_limit` and `auth.account_lockout`, verify thresholds, cache/fallback behavior, durable-counter persistence, and lockout expiry. |
| **AC-12 Session Termination** | **Allowlist Access Withdrawal**: Removing or narrowing an allowlist rule revokes identity clearance. Active opaque dashboard sessions and provider JWT validation calls fail authorization on subsequent requests within the worker's cache TTL window. | Contributes to automated session and credential access revocation upon account status changes. | Evaluators must configure cache TTL values appropriately and test revocation propagation across multi-worker deployments. Self-service and admin session listing/revocation is gated on the `sessions.manage` permission ([Phase 5 implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-5-auth-session-monitoring.md)). Reference: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md). |

### 2.2 Audit and Accountability (AU)

| NIST Control | Documented Capability | Potential Control Contribution | Deployment Evidence & Responsibilities Required |
| :--- | :--- | :--- | :--- |
| **AU-2 / AU-3 Event Logging & Content** | **Structured Audit Event Logging**: Captures inference requests, authentication events, administrative changes, and API key mutations across SQLite, PostgreSQL, MongoDB, or Elasticsearch backends. Authentication coverage includes successful, failed, rate-limited, and durable-lockout password logins; dashboard authorization denials; and password changes/resets. Records timestamps, user IDs, masked keys, adapters, models, token counts, call types (`chat`, `embedding`, `vision`, `stt`, `tts`, `image`, `video`), and local cost estimates. | Provides audit event generation and detailed record content for security monitoring. | System integrators must enable `internal_services.audit.enabled: true` and configure a resilient storage backend. Authentication failure records use a fixed server-side reason taxonomy and redact passwords, hashes, tokens, and account-existence details. See [Authentication Audit Trail Coverage evidence](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-4-auth-audit-trail-coverage.md). Reference: [Token Usage and Cost Tracking](https://github.com/schmitech/orbit/blob/main/docs/token-usage-and-cost-tracking.md). |
| **AU-6 Audit Review & Reporting** | **Admin Observability & Cost Dashboards**: Web UI Audit viewer and Costs tab enable filtering events by user, API key, adapter, provider, and call type with historical API key masking suffix resolution. | Supports administrative audit review, triage, and usage analysis. | Assessors must verify RBAC restrictions on audit routes (`auditor` / `admin` roles) and review audit log retention procedures. Reference: [Token Usage and Cost Tracking](https://github.com/schmitech/orbit/blob/main/docs/token-usage-and-cost-tracking.md). |
| **AU-9 Audit Protection** | **Separate Admin Event Clearing**: Setting `internal_services.audit.admin_events.clear_on_startup: false` preserves administrative and authentication audit history across server restarts even if inference logs are cleared. | Supports separate administrative audit-retention settings. | **Deployment Responsibility**: Log immutability, WORM storage, tamper-evidence, and remote syslog export must be implemented at the host/database layer. Reference: [Default Configuration](https://github.com/schmitech/orbit/blob/main/install/default-config/config.yaml). |
| **AU-10 Identity Attribution** | **Strict Auth Mode**: Enabling `auth.require_authenticated_user: true` mandates that inference API calls carry a verified user identity alongside API keys. | Provides user-level attribution for API requests. | **Deployment Responsibility**: A bearer token provides attribution but not mathematical non-repudiation (tokens can be shared). Note: `/health` remains unauthenticated, and `/mcp` requires non-strict mode or separate routing. Reference: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md). |

### 2.3 Identification and Authentication (IA)

| NIST Control | Documented Capability | Potential Control Contribution | Deployment Evidence & Responsibilities Required |
| :--- | :--- | :--- | :--- |
| **IA-2 Identification & Authentication** | **OIDC/SSO Integration, Native TOTP 2FA & Keyring**: Supports Microsoft Entra ID (Azure AD) and Auth0 OIDC SSO protocols. Password authentication uses PBKDF2-SHA256 hashing. OS Keyring integration is available for credential storage. Local password accounts can additionally enroll native TOTP-based two-factor authentication (`auth.two_factor.enabled`), with `required_for_roles` (default `["admin"]`) mandating enrollment for administrative accounts before they can obtain a full session. | Can participate in MFA enforced by the configured identity provider (federated accounts), and independently enforces a second authentication factor for local accounts, including a mandatory-MFA control for administrative roles. | Integrators must enforce MFA at the OIDC Identity Provider level for federated accounts, and configure `auth.two_factor` (`enabled`, `required_for_roles`, `rate_limit`) plus the `ORBIT_MFA_ENCRYPTION_KEY` secret for local accounts. Evidence: [Two-Factor Authentication implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-7-auth-2fa.md) and its verification test suite (`server/tests/test_auth/test_mfa.py`, 13 tests covering enrollment confirmation gating, blocked login without a valid TOTP/recovery code, single-use recovery-code consumption under concurrency, and required-role enrollment/self-disable enforcement). Reference: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md). |
| **IA-5 Authenticator Management** | **Local Password Policy & API Key Lifecycle Management**: Local account creation, password changes, resets, and default-admin provisioning enforce configurable length, character-class, and common-password requirements. API keys are securely generated, stored and managed in the API-key store (`api_keys`), and masked in audit ledgers (`orbit_...`). Keys can be deactivated instantly (`active: 0`), bounded by request quotas, or restricted by user/email allowlists. New keys enforce a default 90-day lifetime (`expires_at`, configurable `api_keys.default_lifetime_days`) capped at a maximum (`api_keys.max_lifetime_days`, default 365 days); expired keys are rejected on every API-key authentication path before adapter resolution, allowlists, and quotas. Explicit non-expiring exceptions require admin permission and a recorded justification. Administrators can renew a key's expiration or grant an exception through an audited admin operation; pre-existing keys are migrated to a finite expiration automatically and idempotently on service startup. | Supports password policy enforcement, key management, masking, rapid deactivation, and enforceable finite-lifetime credential management for API keys. | See [Password Complexity implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-2-auth-password-complexity.md) and [API Key Expiration implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-8-api-key-expiration.md) for the implemented policies and verification coverage. This completes the API-key portion of the IA-5 authenticator-management control contribution: key expiration enforcement contributes to but does not alone satisfy the complete NIST IA-5 requirement without deployment evidence of key issuance/renewal procedures, monitoring of expiring-soon keys, and periodic non-expiring-exception review. References: [API Keys Guide](https://github.com/schmitech/orbit/blob/main/docs/api-keys.md), [SQLite Schema](https://github.com/schmitech/orbit/blob/main/docs/sqlite-schema.md). |

### 2.4 System and Communications Protection (SC)

| NIST Control | Documented Capability | Potential Control Contribution | Deployment Evidence & Responsibilities Required |
| :--- | :--- | :--- | :--- |
| **SC-8 Transmission Confidentiality** | **HTTPS & TLS Encryption**: Supports HTTPS over TLS 1.2 or later with forward-secrecy ciphers for REST endpoints, OpenAI-compatible proxy routes, and WebSockets (`/ws`). | Protects communications confidentiality and integrity in transit. TLS 1.3 connections can use hybrid post-quantum key exchange when the OpenSSL runtime and the client both support it ([5.4](#54-post-quantum-readiness)). Connections to the internal Elasticsearch and Redis services verify the server's certificate by default when TLS is used. | Operators must configure valid TLS certificates and enforce HTTPS termination at ORBIT or an upstream reverse proxy (e.g. NGINX). They must also use `https` for the internal Elasticsearch and `use_ssl` for Redis, and keep `verify_certs` on. Reference: [Server Guide](https://github.com/schmitech/orbit/blob/main/docs/server.md). |
| **SC-13 / SC-28 Cryptographic Storage** | **Opt-in File & Content Encryption**: `files.encryption.enabled: true` combined with adapter `capabilities.requires_encryption: true` enforces AES-256-GCM encryption for stored file bytes and the storage backend's metadata sidecar. Extracted document text, vector-store chunk text, chat history, and audit records are not covered by this feature and rely on storage-layer/infrastructure encryption instead (see `config/config.yaml`, `files.encryption`). | Protects uploaded file content at rest; does not by itself protect extracted/indexed text or other application data stores. | **Roadmap Note**: Cloud KMS integration, envelope encryption, and automated key rotation are documented future enhancement roadmap items. Extending encryption-at-rest coverage to extracted/chunk text is a separate, currently unimplemented enhancement. Reference: [File Adapter Guide](https://github.com/schmitech/orbit/blob/main/docs/adapters/file-adapter-guide.md). |

### 2.5 System and Information Integrity (SI)

| NIST Control | Documented Capability | Potential Control Contribution | Deployment Evidence & Responsibilities Required |
| :--- | :--- | :--- | :--- |
| **SI-4 System Monitoring** | **Metrics & Health Monitoring**: Prometheus-compatible metrics endpoint (`/ws/metrics`), health checks (`/health`), worker status, circuit breakers, and rate-limiting telemetry. | Contributes to system monitoring and operational integrity tracking. | System administrators must connect `/ws/metrics` to enterprise monitoring tools (e.g. Prometheus/Grafana) and establish alerting rules. Reference: [Default Configuration](https://github.com/schmitech/orbit/blob/main/install/default-config/config.yaml). |
| **SI-10 Input Validation** | **Intent SQL Query Safety & File Verification**: Intent-retrieval SQL execution paths parse generated queries with an AST validator enforcing single, read-only statements (`SELECT`). Uploaded files undergo MIME/magic-number checking via `Magika`. | Provides input validation over specific database query execution paths and uploaded files. | **Limitations**: Query guards apply specifically to intent-retrieval paths. Magika provides file-type verification, not antivirus/malware sandboxing or content disarm and reconstruction (CDR). Reference: [Changelog](https://github.com/schmitech/orbit/blob/main/CHANGELOG.md) (v2.15.3). |

---

## 3. AI Security Guardrails & OWASP LLM Risk Mitigations

This section maps documented ORBIT capabilities to the OWASP Top 10 for LLM
Applications risk areas. The mapping describes risk reduction and containment;
it does not claim universal jailbreak, prompt-injection, hallucination, or
unsafe-output prevention. Several controls are optional and must be enabled and
configured by the deploying organization. External moderation, identity,
secret-management, storage, model, and tool services remain part of the
deployment authorization boundary and require separate assessment.

```
                    +-------------------------------------------------+
                    |       Client / File / Retrieval / Tool Input     |
                    +-------------------------------------------------+
                                            |
                                            v
                    +-------------------------------------------------+
                    |  1. Identity Allowlist & OIDC Authentication     |
                    |     (AC-2, AC-6, AU-10)                          |
                    +-------------------------------------------------+
                                            |
                                            v
                    +-------------------------------------------------+
                    |  2. Configurable Safety Moderation Gate         |
                    |     (request/response; optional)                |
                    +-------------------------------------------------+
                                            |
                                            v
                    +-------------------------------------------------+
                    |  3. Adapter / Skill / Model Scope & Routing      |
                    |     (AC-3, AC-6, SI-10)                          |
                    +-------------------------------------------------+
                                            |
                                            v
                    +-------------------------------------------------+
                    |  4. Retrieval / Intent / Tool Guardrails        |
                    |     (templates, AST SQL, skills, context caps)  |
                    +-------------------------------------------------+
                                            |
                                            v
                    +-------------------------------------------------+
                    |  5. Output / Usage Monitoring & Audit             |
                    |     (AU-2, AU-3, SI-4, quotas, cost controls)   |
                    +-------------------------------------------------+
```

### 3.1 OWASP LLM Top 10 Risk Mitigation Mapping

#### LLM01: Prompt Injection

ORBIT provides layered containment controls, but no universal direct- or
indirect-prompt-injection detector. Injection may arrive in user input,
conversation history, uploaded documents, retrieved or web content, MCP/A2A
messages, or tool results.

- **Configurable safety moderation**: When `safety.enabled: true`, ORBIT can
  screen requests and responses using OpenAI, Anthropic, Llama Guard 3,
  Shieldstral, or local PII-focused moderators. This is a policy gate, not a
  dedicated prompt-injection detector. The deployment must select the moderator,
  define policy coverage, and test inbound and outbound behavior.
- **Intent template validation and approval**: Natural-language structured-data
  requests match configured templates; templates can be validated and optionally
  require administrator approval before use.
- **Read-only query enforcement**: Generated SQL is parsed and rejected unless
  it is a single, read-only, size-limited statement. This contains injection
  attempting database modification, but applies to guarded intent-SQL paths only.
- **Adapter, skill, and model scoping**: Skills are bound to adapters, automatic
  skill routing is optional and disabled by default, and `allowed_models` can
  constrain model selection per adapter. API-key and RBAC controls further limit
  invocation.
- **MCP skill playbooks and context limits**: File- and database-authored
  playbooks, progressive loading, priority admission, and the maximum three
  skills/24 KB per turn reduce uncontrolled tool-context expansion. JIT skill
  injection occurs after a bound tool's first invocation and does not protect
  that initial invocation.
- **Retrieval monitoring and refusal behavior**: Retrieval confidence, candidate
  scores, guard rejections, disambiguation, and Misses triage expose suspicious
  or low-confidence routing. Document and image generation skills refuse to
  invent filler when required files or matching context are unavailable.

**Residual risk and assessment evidence**: ORBIT does not establish that
retrieved or tool-returned text is instruction-free, does not cryptographically
separate trusted instructions from untrusted content, and does not guarantee
that an LLM follows a playbook. Assessors should require tests covering direct,
indirect, multi-turn, document, web, MCP, A2A, and tool-result attacks, plus
evidence of enabled moderation, routing settings, denied tool calls, guard
rejections, and low-confidence retrieval review.

#### LLM02: Sensitive Information Disclosure

- **Request and response moderation**: Configurable moderation backends can
  screen requests and responses; deployment policy must define blocked
  categories.
- **PII detection**: Presidio supports roughly 100 configurable entity types
  through a self-hosted HTTP analyzer; `privacy_filter` provides an in-process,
  air-gapped alternative. Detected PII is blocked, not redacted.
- **Failure behavior**: Presidio failures are blocked by default through
  `safety.allow_on_timeout: false`; `privacy_filter` fails open on technical
  errors. This difference must be tested for the selected deployment.
- **Access and secret controls**: OIDC/RBAC, strict authenticated-user mode,
  adapter scoping, file encryption, and secret-manager resolution reduce
  unauthorized data access and credential exposure.
- **Grounding guard**: Document-generation skills refuse to generate filler when
  requested attachments are missing or unretrieved; this is not a general
  confidentiality guarantee.

#### LLM03: Supply Chain

- ORBIT supports local, self-hosted, and cloud inference providers, per-adapter
  provider/model overrides, and `allowed_models` restrictions.
- AWS Secrets Manager, Azure Key Vault, and GCP Secret Manager integrations can
  keep provider credentials out of ordinary configuration.
- YAML capability and security settings can be version-controlled, reviewed,
  and promoted through change management.

**Limitations**: These capabilities do not establish model/dependency
provenance, signature verification, vulnerability scanning, or secure-update
controls. Those remain deployment and supply-chain responsibilities.

#### LLM04: Data and Model Poisoning

- Approved retrieval paths, optional administrator approval for intent templates,
  read-only SQL guards, confidence bands, and Misses triage constrain or expose
  some unsafe retrieval behavior.
- Retrieval outcomes, guard rejections, confidence, user feedback, and audit
  events support review of suspicious data or model behavior.

**Limitations**: ORBIT does not provide general training-data provenance,
corpus-poisoning detection, model-weight validation, or semantic integrity
guarantees for external documents, web content, vector stores, or tools.

#### LLM05: Improper Output Handling

- Response moderation can block policy-violating model responses when the safety
  layer is enabled.
- Read-only SQL validation, Magika file-type verification, adapter/model
  scoping, and bounded tool-skill context provide downstream boundary controls.

**Limitations**: Moderation is not HTML/Markdown sanitization, output encoding,
schema validation, malware scanning, sandboxing, CDR, or validation of tool
arguments and downstream commands. Integrators must safely render and consume
ORBIT output.

#### LLM06: Excessive Agency

- MCP tool skills and procedural playbooks provide explicit guidance and tool
  boundaries for external MCP calls.
- Skill allowlisting and adapter scoping limit which capabilities an adapter can
  invoke; automatic routing is optional and disabled by default.
- Context hard limits enforce a maximum of three skills/24 KB per turn,
  priority-based admission, and body-redacted skill audit logging.
- MCP/A2A and async integrations expand the trust boundary and require
  deployment-specific authorization, tool inventory, least privilege, and
  approval controls. A playbook does not make an external tool trustworthy.

#### LLM07: System Prompt Leakage

- Static prompt blocks, scoped adapters, bounded skill loading, and redacted
  skill-body audit records reduce accidental exposure of internal context.
- Secret-manager resolution keeps provider credentials out of prompts and
  ordinary configuration values.

**Limitations**: These controls do not guarantee that system prompts, hidden
instructions, retrieved content, or tool metadata cannot be elicited. Prompt
prefix stabilization is a performance optimization, not a cryptographic or
mathematical jailbreak defense.

#### LLM08: Vector and Embedding Weaknesses

- Hybrid semantic/keyword scoring, reranking, confidence bands, intent
  validation, row caps, and retrieval telemetry provide retrieval controls.
- Configured vector-store backends, adapter/API-key scoping, RBAC, and optional
  encrypted file/content storage provide related access and storage controls.

**Limitations**: The documented capabilities do not establish tenant-aware
authorization filtering for every vector backend, embedding-inversion
resistance, poisoned-vector detection, or provenance/integrity validation.
These properties must be verified for each data source and deployment.

#### LLM09: Misinformation

- Grounded retrieval, reranking, confidence/clarification behavior, row caps,
  Misses triage, and refusal to fabricate missing document context reduce some
  unsupported answers.
- Per-response feedback, request history, retrieval outcomes, and audit events
  provide review signals.

**Limitations**: These are grounding and review aids, not factuality proofs,
source verification, citation correctness, or guarantees against hallucination.
Deployment procedures should define when human review or authoritative-source
validation is required.

#### LLM10: Unbounded Consumption

- Per-key daily/monthly quotas, priority-based throttling, rate limiting, and
  request telemetry constrain consumption.
- Per-turn skill/context caps, dynamic history budgeting, and configured
  model/media limits reduce uncontrolled token and media use.
- Local token/media cost estimation and dashboards report usage by model,
  provider, adapter, user, request type, and API key, with pricing staleness
  tracking.

**Limitations**: Local prices are estimates rather than provider invoices, and
quota enforcement does not prevent distributed abuse across identities or keys.
Operators must define aggregate tenant, network, and provider-side limits where
required.

### 3.2 OWASP Control Configuration & Assessment Evidence

For an authorization assessment, the deploying organization should retain:

- the effective guardrail, moderator, adapter, skill, model, MCP, A2A, and
  retrieval configurations;
- evidence that moderation is enabled, the selected policy is approved,
  timeout/failure behavior is intentional, and request/response paths were
  tested;
- approved intent templates, adapter/skill/model allowlists, tool inventories,
  external-service trust decisions, and least-privilege assignments;
- prompt-injection, unsafe-output, PII, retrieval-isolation, tool-abuse, quota,
  and failover test results;
- audit records and monitoring alerts for moderation decisions, retrieval guard
  rejections, tool calls, low-confidence retrievals, quota events, and
  administrative changes; and
- documented residual-risk acceptance for universal prompt-injection prevention,
  model/dependency provenance, corpus-poisoning detection, output sanitization,
  vector-store isolation, and factuality verification.

---

## 4. Alignment with NIST AI Risk Management Framework (AI RMF 1.0)

ORBIT's design supports organizational alignment with the four core functions of the **NIST AI RMF 1.0**:

* **GOVERN**: Enables version-controlled capability management (`config/*.yaml`), 6-role RBAC (`admin`, `operator`, `auditor`, `analyst`, `user-manager`, `user`), identity allowlists, and separate administrative audit-retention settings (`clear_on_startup: false`).
* **MAP**: Intent template validation maps natural language user queries to validated/configured SQL/API retrieval paths and explicit tool boundaries.
* **MEASURE**: [Phase 4 intent telemetry](../roadmap/intent-template-retrieval.md#phase-4--close-the-loop) tracks retrieval outcomes, confidence scores, and row caps, surfacing low-confidence queries in the Admin Panel **Misses** triage view.
* **MANAGE**: Integrated circuit breakers, provider fallbacks, and hot adapter reloading enable active management of provider outages and system updates without server downtime.

---

## 5. Security & Governance Enhancements Roadmap

ORBIT maintains an active security architecture roadmap to extend its security controls and address operational requirements for accredited environments:

### 5.1 Authentication & Access Control Hardening
- **Account Lockout Controls**: Local-password accounts automatically lock after configurable consecutive failed attempts. Lockout state is durable, applies to password and WebSocket Basic-auth verification, resets after a successful login or stale-failure window, and expires automatically rather than requiring administrator unlock. Evidence: [Account Lockout implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-3-auth-account-lockout.md). This completes the account-lockout portion of the AC-7 unsuccessful-logon-attempts control contribution.
- **Expanded Audit Trail Coverage**: Authentication audit logging records redacted failed-login, rate-limit, durable-lockout, dashboard-authorization-denial, password-change, and password-reset events through the existing multi-backend audit service. Evidence: [Authentication Audit Trail Coverage implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-4-auth-audit-trail-coverage.md).
- **Session Monitoring & Revocation**: Sessions record source IP, user agent, and a throttled last-activity time. Every authenticated user can list and revoke their own sessions; a new `sessions.manage` permission lets an administrator do the same for any user, surfaced in the admin panel's user detail view. Session revocation is recorded in the audit ledger as `auth.session.revoke`. Evidence: [Session Monitoring implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-5-auth-session-monitoring.md).
- **Admin Network IP Allowlisting**: CIDR-based network restriction (`auth.admin_ip_allowlist`) limiting administrative dashboard and admin-scoped API access to authorized management subnets, independent of identity/RBAC and opt-in. Loopback access is always exempt so `orbit` CLI commands against the local server are never affected, and a rule removal that would exclude the requesting administrator's own current IP requires explicit confirmation. Evidence: [Admin IP Allowlisting implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-6-auth-admin-ip-allowlist.md).
- **Native Two-Factor Authentication**: TOTP-based multi-factor authentication for local password accounts, opt-in via `auth.two_factor.enabled` and mandatory for a configurable set of roles (`required_for_roles`, default `["admin"]`) - an unenrolled account in a required role cannot obtain a full session. Enrollment is confirmation-gated (a valid code must be presented before activation) and issues one-time recovery codes; login becomes a two-step exchange (password, then TOTP/recovery code) throttled independently of the password-login rate limits; an optional "remember this device" window reduces re-prompting; TOTP secrets are encrypted at rest (AES-256-GCM); and an administrator with `users.manage` can reset a locked-out user's 2FA, recorded in the audit ledger as `auth.mfa.admin_reset`. Evidence: [Two-Factor Authentication implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-7-auth-2fa.md). This completes the AC-7/IA-2 native-MFA control contribution for local-password accounts.
- **API Key Expiration & Lifecycle Management**: Enforceable key expiration (`expires_at`, 90-day default lifetime, 365-day maximum), rejection of expired keys on every API-key authentication path, explicit admin renewal workflows, auditable non-expiring exceptions requiring justification, and idempotent legacy key migration on startup. This completes the API-key portion of the IA-5 authenticator-management control contribution. Evidence: [API Key Expiration implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/authentication/phase-8-api-key-expiration.md).

### 5.2 Cryptography & Data Protection
- **Cloud KMS & Envelope Encryption**: Cloud KMS, envelope encryption, and key rotation: planned future enhancement; see the file-encryption roadmap ([File Encryption Roadmap](../adapters/file-adapter-guide.md#future-enhancements)).

### 5.3 Resource & Budget Governance
- **Cost Budgets & Alerts**: Daily, weekly or monthly budgets with spend thresholds, overall or for one provider, model, adapter, user or API key, and signed webhook alerts when a threshold is passed. Alerts are checked at an interval and never block requests. Evidence: [Cost Alerts implementation plan](https://github.com/schmitech/orbit/blob/main/docs/roadmap/complete/cost-alerts-and-notifications.md).

### 5.4 Post-Quantum Readiness

ORBIT is partly ready for post-quantum cryptography. Key exchange comes first, because traffic recorded today could be decrypted later, while signatures can't be forged retroactively. This section is an engineering assessment, not a claim of FIPS 140-3 validation.

| Area | Assessment | Remaining limitation |
| :--- | :--- | :--- |
| **Inbound TLS 1.3 key exchange** | Hybrid X25519MLKEM768 negotiated in the environments listed below. | Depends on the OpenSSL build and configuration, and on the client. Falls back to classical key exchange without notice. Behind a reverse proxy, the proxy decides. |
| **Inbound TLS 1.2** | Accepted for compatibility. | Always classical key exchange, so recorded sessions are exposed to later decryption. |
| **TLS server certificates** | Classical signatures. | Needs post-quantum certificates from public CAs, and clients that accept them. |
| **OIDC token verification** | RS256 only. | Needs ML-DSA support in the identity provider and in PyJWT. |
| **File encryption** | AES-256-GCM with a symmetric key. There is no public-key step for Shor's algorithm to attack, and a 256-bit key keeps a large margin against Grover's. | Opt-in. Doesn't cover extracted text, chunks, chat history or audit records. Uses one static key from an environment variable, without rotation. |
| **API key, session and webhook hashing** | SHA-256 and HMAC-SHA-256, with no known practical quantum attack. | Relies on high-entropy secrets, and on how they were delivered: a key sent over classical TLS could later be recovered from a recording. |
| **Password hashing** | PBKDF2-SHA256. | Strength is limited by the password itself, with or without quantum computers. |
| **Outbound TLS** (LLM providers, databases, caches) | Not assessed. | Each client library and remote endpoint must be tested separately. |

**Observed negotiation**

Checked on January 1, 2027, with ORBIT's own `TLS_CIPHERS`. `0x11EC` is X25519MLKEM768 and `0x001D` is X25519 (classical).

| Environment | OpenSSL | Groups configuration | Negotiated group |
| :--- | :--- | :--- | :--- |
| Python 3.12 virtual environment on macOS | 3.6.3 | Build defaults | `0x11EC` |
| Same | 3.6.3 | `X25519MLKEM768:X25519` | `0x11EC` |
| Same | 3.6.3 | `X25519` | `0x001D` |
| Docker image `schmitech/orbit`, built from the v2.5.4 release | 3.5.10 | Image defaults | `0x11EC` |
| Docker flavor images `orbit-ollama`, `orbit-openai`, `orbit-gemini`, `orbit-openrouter`, `orbit-cohere` and `orbit-llamacpp` | 3.5.10 | Image defaults | `0x11EC` |

These are in-memory handshakes where client and server share one OpenSSL runtime. A running ORBIT server was also checked over HTTPS in the macOS environment: it negotiated X25519MLKEM768 with `openssl s_client`, and still accepted X25519-only and TLS 1.2 clients.

The Docker images were built locally for x86_64. **Not verified**: images already published or built at another time, the `llamacpp-cuda` flavor, other architectures, other operating systems and Python builds, browsers and other clients, and reverse proxies.

OpenSSL's version alone doesn't establish support, so verify each deployment with the check in the [Server Guide](../server.md#post-quantum-key-exchange). `server/tests/test_server/test_tls_post_quantum.py` guards against ORBIT's TLS settings preventing hybrid key exchange.

---

## 6. Document References

- **NIST SP 800-53 Rev. 5**: [NIST CSRC Publication Detail](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final)
- **NIST AI RMF 1.0**: [NIST AI Risk Management Framework](https://www.nist.gov/itl/ai-risk-management-framework)
- **OWASP Top 10 for LLM**: [OWASP LLM Security Project](https://owasp.org/www-project-top-10-for-large-language-model-applications/)
- **ORBIT Capability Matrix**: [ORBIT Capability Matrix](https://github.com/schmitech/orbit/blob/main/docs/ORBIT_CAPABILITY_MATRIX.md)
- **ORBIT Authentication Guide**: [Authentication Guide](https://github.com/schmitech/orbit/blob/main/docs/authentication.md)
- **ORBIT PII Moderation Guide**: [PII Moderation Guide](https://github.com/schmitech/orbit/blob/main/docs/security/pii-moderation.md)
- **ORBIT Role-Based Access Control**: [RBAC Architecture](https://github.com/schmitech/orbit/blob/main/docs/rbac-architecture.md)
