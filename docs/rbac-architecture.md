# ORBIT Role-Based Access Control (RBAC) Technical Guide

This document details the design, architecture, and enforcement of Role-Based Access Control (RBAC) in ORBIT.

---

## 1. Overview & Core Model

ORBIT implements a **permission-based RBAC model**: every user is just a *user* — there is no separate "admin account type." What a user can do is determined entirely by the **roles** assigned to them, where each role grants a fixed set of **permission** strings. A user may hold multiple roles; their effective permissions are the union of each role's permissions.

Roles and their permission grants are defined in a code registry — `server/auth/rbac.py` — not editable at runtime. This keeps authorization auditable and versioned in git, mirroring the existing `AdapterCapabilityRegistry` pattern (`server/adapters/capabilities.py`).

### Built-in roles

| Role | Permissions | Intent |
|---|---|---|
| `admin` | `*` (wildcard — every permission) | Full administrative access |
| `operator` | `config.manage`, `adapters.manage`, `apikeys.manage`, `prompts.manage`, `system.manage`, `metrics.read`, `logs.read` | Runs day-to-day system operations (config, adapters, API keys, prompts, restart/shutdown) and can read server logs to troubleshoot them; **cannot** read user conversations/feedback or the audit trail — that visibility belongs to `analyst`/`auditor` |
| `auditor` | `logs.read`, `audit.read`, `metrics.read` | Read-only diagnostics and the audit trail, for compliance/observability roles |
| `analyst` | `conversations.read`, `feedback.read` | Reads conversation transcripts and feedback analytics; cannot touch config |
| `user-manager` | `users.manage`, `sessions.manage` | Delegated identity administration — create/deactivate/reset/assign roles, within its own privilege ceiling (see below) |
| `user` | (none) | Standard, non-administrative access — `/auth/me`, `/auth/change-password` |

### Privilege ceiling

`users.manage` does not make its holder equivalent to `admin`. A caller can only assign roles whose permissions it already holds, and can only register, delete, deactivate, activate, reset the password or 2FA of, or change the roles of an account whose permissions it already holds (`can_manage_roles` in `server/auth/rbac.py`). A `user-manager` can therefore manage `user` and other `user-manager` accounts, but cannot create or promote an `admin`/`operator`/`auditor`/`analyst`, or take over an existing one; those actions return `403`. The same ceiling covers indirect ways to cut off or restore an account: ending its sessions, adding, editing or removing a blacklist rule that matches it, and editing or removing the allowlist rule that clears it. Admin IP rules apply to every administrator, so only `admin` can add or remove them; `users.manage` only allows listing them. A holder of `*` is not restricted.

Changing a user's roles increments its `authz_version` in the same write. Every session records the version it was created under, and token validation rejects it once they differ, so a promoted account must sign in again and meet `auth.two_factor.required_for_roles` before using its new permissions. Each delegated change also applies only if the target still has the version the ceiling was checked against: if an admin promotes the account in the meantime, the change fails instead of being applied to the promoted account.

### Permission vocabulary

| Permission | Gates |
|---|---|
| `users.manage` | Register/delete/reset/deactivate/activate users, assign roles, reset another user's 2FA |
| `apikeys.manage` | `/admin/api-keys*`, quota routes |
| `adapters.manage` | `/admin/adapters/*`, reload-adapters, reload-templates, test-query |
| `prompts.manage` | `/admin/prompts*`, render-markdown |
| `config.manage` | `/admin/config*`, config sections |
| `system.manage` | `/admin/info`, `/admin/jobs`, shutdown, restart |
| `logs.read` | `/admin/logs/*` |
| `audit.read` | `/admin/audit/events` |
| `metrics.read` | Metrics WebSocket stream |
| `conversations.read` | `/admin/chat-history/{session_id}`, conversation excerpts in feedback analytics |
| `feedback.read` | Feedback-analytics aggregates |

This decomposition is what makes it possible, for example, to let an `operator` fully run the system — configuration, adapters, API keys, prompts, restart/shutdown, and reading the resulting server logs — without ever being able to read another user's conversation or the audit trail. That's the sensitivity concern that motivated this design: some admin-panel users should not have permission to read or view conversations, without resorting to an all-or-nothing admin flag. Raw server logs are operational output of the system `operator` already runs, so `operator` holds `logs.read` too; the audit trail (a record of *who did what* across the admin panel) is a distinct, more sensitive concern scoped to `auditor` alone — someone who restarts the server or edits config doesn't automatically need to see a history of every admin action ever taken.

---

## 2. Architecture & Data Flow

```mermaid
sequenceDiagram
    participant Client
    participant FastAPI Router
    participant Dependency (auth_dependencies.py)
    participant AuthService (auth_service.py)
    participant RBAC Registry (auth/rbac.py)
    participant Database

    Client->>FastAPI Router: Administrative request (Bearer Token or Cookie)
    FastAPI Router->>Dependency: Depends(require_permission("<resource permission>"))
    Dependency->>AuthService: validate_token(token)
    AuthService->>Database: Query active session & user document (roles: [...])
    Database-->>AuthService: User document
    AuthService->>RBAC Registry: permissions_for_roles(user.roles)
    RBAC Registry-->>AuthService: union of permission strings
    AuthService-->>Dependency: user_info dict (id, username, role, roles, permissions, active)

    alt user_info.permissions has required permission (or "*")
        Dependency-->>FastAPI Router: Authorized
        FastAPI Router->>Client: 200 OK Response
    else Missing permission
        Dependency-->>FastAPI Router: Raise HTTPException(403 Forbidden)
        FastAPI Router-->>Client: 403 Forbidden
    end
```

Every authorization checkpoint in the codebase reads from a single choke point: `AuthService._user_info()` (`server/services/auth_service.py`), which resolves a user's `roles` and computes `permissions = permissions_for_roles(roles)` once. All three enforcement paths below build on top of that projection.

---

## 3. Database Schema

Users are stored in the `users` collection (MongoDB) or `users` table (SQLite/PostgreSQL).

### Schema representation:
```javascript
{
  "_id": ObjectId("..."),
  "username": "developer",
  "password": "base64_encoded_pbkdf2_hash",
  "role": "admin",                      // primary/display role (backward compat, first entry of roles)
  "roles": ["admin"],                   // source of truth: full list of assigned roles
  "active": true,                       // inactive users cannot validate tokens
  "created_at": ISODate("2026-07-09T12:00:00Z"),
  "last_login": ISODate("2026-07-09T19:24:00Z")
}
```

> [!NOTE]
> The database enforces a `UNIQUE` index on the `username` field. For standard local logins, the username is chosen by an administrator. For external users, it follows a `"{provider}:{subject}"` format.

`roles` is the source of truth; `role` is kept as a denormalized primary/display value (`roles[0]`) for backward compatibility with older UI and API surfaces. On SQLite/PostgreSQL, `roles` is stored as a JSON-encoded string column (both are `TEXT`, with no native array type) and transparently encoded/decoded by `sqlite_service.py` / `postgres_service.py`; MongoDB stores it as a native array.

A one-time, idempotent backfill (`AuthService._backfill_roles()`, run on every service `initialize()`) assigns `roles = [role]` to any user row created before multi-role support existed, so legacy single-role users keep working without manual migration.

---

## 4. Key Code Components & References

### A. RBAC Registry
[`server/auth/rbac.py`](file:///Users/remsyschmilinsky/Downloads/orbit/server/auth/rbac.py) is the single source of truth for role → permission mappings:
*   **`ROLE_PERMISSIONS`**: dict of role name → set of permission strings (the table in section 1).
*   **`permissions_for_roles(roles)`**: computes the union of permissions across a list of roles; expands to every permission if any role holds the `*` wildcard.
*   **`has_permission(user_info, permission)`** / **`has_any_permission(user_info)`**: the checks used throughout the route dependencies.
*   **`is_valid_role(role)`** / **`get_role_names()`**: used wherever role input is validated (user creation, CLI, admin panel).

### B. FastAPI Dependencies
Defined in [auth_dependencies.py](file:///Users/remsyschmilinsky/Downloads/orbit/server/routes/auth_dependencies.py):

*   **[`get_current_user`](file:///Users/remsyschmilinsky/Downloads/orbit/server/routes/auth_dependencies.py)**: Extracts and validates the bearer token, returning the `user_info` dict (including `roles`/`permissions`).
*   **[`require_permission(*permissions)`](file:///Users/remsyschmilinsky/Downloads/orbit/server/routes/auth_dependencies.py)**: Dependency factory for the administrative control plane. It requires a bearer-token user holding every named permission; inference API keys never grant administrative access.
*   **`require_admin`**: Retained as a thin alias requiring the wildcard permission (`*`), for any code path that genuinely needs "must be a full admin."

`server/routes/admin/_shared.py` builds one `require_permission(...)` dependency per resource group (`apikeys_auth`, `adapters_auth`, `prompts_auth`, `config_auth`, `system_auth`, `logs_auth`, `audit_auth`, and `conversations_auth`). API keys remain inference credentials and are not accepted by these management routes.

### C. Admin & Route Helpers (cookie/WebSocket)
Cookie-based authentication for the server-rendered admin panel lives in [auth_helpers.py](file:///Users/remsyschmilinsky/Downloads/orbit/server/routes/auth_helpers.py):

*   **`get_admin_user`**: Validates the `dashboard_token` cookie and allows panel entry to anyone holding **at least one** admin permission (`has_any_permission`) — not just `role == "admin"`. Per-tab/per-route access is enforced separately by the specific permission each route or tab requires.
*   **`authenticate_websocket_admin`**: Restricts WebSocket channels (live metrics) to users holding `metrics.read`.

### D. Authentication Service
User and role management lives in [auth_service.py](file:///Users/remsyschmilinsky/Downloads/orbit/server/services/auth_service.py):

*   **`_user_info`**: Builds the auth-context dict returned by every login/validate call, including `roles` and the computed `permissions` list.
*   **`create_user(username, password, role="user", roles=None)`**: Validates all assigned roles against the registry (`is_valid_role`); `roles` defaults to `[role]` when omitted.
*   **`set_role(user_id, role)`** / **`set_roles(user_id, roles)`**: Atomically replace a user's role assignment; `set_role` is a single-role convenience wrapper over `set_roles`.
*   **`_backfill_roles()`**: One-time migration described in section 3.

### E. Admin Panel UI Gating
`server/admin/admin_panel.js`'s `TABS` array declares a `permission` per tab (e.g. Feedback → `feedback.read`, Users → `users.manage`, Settings → `config.manage`); tabs the current user's `permissions` don't satisfy are hidden from navigation entirely. The feedback-analytics endpoint additionally gates the conversation-excerpt enrichment block (rated prompt/response text, user identity) on `conversations.read`, separately from the `feedback.read` permission required for the aggregate stats — so an `operator` can see satisfaction trends without ever reading a transcript.

A tab can also bundle sub-sections gated by a *different* permission than the tab itself. The Ops tab is visible on `system.manage` alone (it holds restart/shutdown), but its server-log viewer additionally requires `logs.read` — `renderOps()` checks this client-side and skips building the log viewer (and its network calls) entirely rather than rendering a panel that would just 401. `operator` holds both permissions today and sees the viewer; the gate still matters for any future/custom role holding `system.manage` without `logs.read`.

The Overview tab follows the same pattern in the opposite direction: it declares no required permission (anyone who can load the panel sees it), but its entire content is the live-metrics dashboard fed by the `/ws/metrics` WebSocket, which requires `metrics.read`. `renderOverview()` therefore checks `metrics.read` client-side and renders a permission notice without opening the socket — otherwise roles like `analyst` and `user-manager` would sit on empty charts and a 5-second reconnect loop against a socket the server will always refuse. For the same reason, `renderShell()` won't *land* a user on Overview when they lack `metrics.read` (it picks the first tab whose content they can actually use), and the WebSocket `onclose` handler stops retrying on the 4401/4403 permission close codes instead of looping.

### F. CLI
`orbit register --roles operator,auditor` and `orbit user set-roles --username NAME --roles operator,auditor` assign multiple roles; `orbit user roles` lists all registered role names from the server (`GET /auth/roles`).

---

## 5. External Identity Providers (OIDC / SSO) Role Mapping

ORBIT supports external token validation and Admin Panel SSO via **Microsoft Entra ID** and **Auth0**. Roles are handled as follows:

1.  **JIT Provisioning Role**:
    When a user signs in for the first time via an external provider, a local user account is automatically provisioned just-in-time (JIT). The role defaults to the configured `default_role` parameter (defined in the `auth.providers.default_role` block in `config.yaml`, defaulting to `"user"`), stored as `roles: [default_role]`.
2.  **SSO Admin Promotion**:
    When users sign in through the Admin Panel SSO (`/admin/auth/{provider}/login`), ORBIT verifies their email or provider subject against the `auth.providers.admin_sso.admin_users` allowlist:
    *   If they match, they are provisioned or **re-promoted** to `roles: ["admin"]` on every login using `provision_sso_user()` — the allowlist is authoritative and always wins. If an admin has manually assigned a non-admin role to an allowlisted identity, it is overwritten back to `admin` on their next SSO login; remove the identity from `admin_users` to make a demotion stick.
    *   If they do not match, the login is **not automatically rejected**: ORBIT still looks up/JIT-provisions the account and admits it if the identity already holds *any* admin-panel permission (e.g. `operator`, `auditor`, `analyst` assigned manually via the Users tab or `orbit user set-roles`). Only an identity with no admin-panel permissions at all (the default for a brand-new external user, who is provisioned with the plain `user` role) is rejected with `not_authorized`.
3.  **Role Permanence**:
    Once provisioned, a non-allowlisted external user's roles are managed entirely locally within ORBIT and are **never** overwritten on subsequent logins — an admin can assign, change, or revoke their roles at any time via the Users tab or CLI, and it takes effect on their next login. This permanence does **not** apply to allowlisted identities (see above), which are always forced back to `admin`.

---

## 6. Architecture & Design Rationale

### A. Security Isolation (Principle of Least Privilege)
*   **Fine-grained administrative safeguards**: Each admin capability area (config, adapters, API keys, prompts, system control, logs, audit, conversations, feedback) is gated by its own permission, so a role can be granted exactly the operations it needs and nothing more.
*   **Conversation content isolation**: `conversations.read` is a distinct permission from every other admin capability, including `feedback.read` — an `operator` running the system day-to-day never needs, and never gets, the ability to read what users said to the assistant.
*   **Audit-trail isolation**: `audit.read` is excluded from `operator` — running the system does not require seeing a history of every admin action taken across the panel. That visibility is scoped to `auditor` alone. `logs.read`, by contrast, is granted to `operator`: raw server logs are operational output of the system it runs, not an auditing concern.
*   **Mitigation of compromised credentials**: Front-end client applications (e.g. `orbitchat`) consume inference APIs with standard `user` bearer tokens and/or API keys. The entire administrative control plane accepts permission-bearing user tokens only, so a leaked inference API key cannot read transcripts or reach management routes.

### B. Just-in-Time (JIT) Provisioning and SSO Allowlisting
*   **Organization-wide access**: When external identity providers are enabled, any authenticated organization member is JIT-provisioned with the configured default role (typically `user`, granting no admin permissions).
*   **Allowlisted administrators**: Identities on the `auth.providers.admin_sso.admin_users` allowlist are always promoted to (and kept at) `admin`, regardless of any role assigned to them locally.
*   **Non-allowlisted admin-panel access**: An identity that is *not* on the allowlist can still log into the Admin Panel via SSO once an admin assigns it a scoped role (`operator`, `auditor`, `analyst`, `user-manager`) locally — the allowlist only controls automatic promotion to full `admin`, not eligibility for the admin panel in general.

### C. Attribution & Auditing
*   **Audit separation**: Distinguishes administrative configuration changes from routine API consumption or chat interactions.
*   **User attribution**: Enables fine-grained attribution of query logs, quotas, and chat histories to specific standard users, while roles like `operator` and `user-manager` maintain control over global quotas, resources, and account administration without needing conversation access.

---

## 7. Future Roadmap Items

### A. Group/Claim Role Mapping for SSO
*   **Goal**: Automatically map external OIDC token group/role claims (e.g. Azure AD groups or Auth0 metadata roles) directly to one or more ORBIT roles.
*   **Implementation**: Inspect the decoded claims inside `oidc_validator.py` and `admin_sso_service.py` to assign roles based on configured group memberships.

### B. Namespace/Collection Scoping for API Keys & Users
*   **Goal**: Enforce fine-grained permissions for specific database adapters or prompt collections based on resource scoping, beyond the current per-adapter binding on API keys.
*   **Implementation**: Add resource scopes to the inference authorization path without allowing those scopes to authorize administrative control-plane routes.

### C. Role-Based Rate Limiting & Quota Bypassing
*   **Goal**: Ensure high-volume client chat interactions do not starve system resources or lock out administrative tasks.
*   **Implementation**: Update `quota_service.py` checking logic to bypass rate limits and quota verification for users holding `system.manage` (or the wildcard).

### D. DB-editable custom roles
*   **Goal**: Allow organizations to define additional roles or adjust permission grants without a code change, for deployments whose administrative structure doesn't fit the built-in roles.
*   **Implementation**: Introduce `roles`/`role_permissions` tables alongside the code registry, with the registry acting as the immutable set of built-in defaults.
