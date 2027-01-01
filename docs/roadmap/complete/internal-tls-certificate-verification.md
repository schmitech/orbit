# Certificate Verification for Internal Elasticsearch and Redis — Implementation Plan

**Status:** Done (2027-01-01). Not yet tested against a real Elasticsearch or Redis over TLS.

## Summary

Verify server certificates by default on ORBIT's internal Elasticsearch
connections, and make TLS work, with verification, for the internal Redis
cache. Private CAs are supported through a CA file, and verification can be
turned off explicitly.

- **Elasticsearch** accepts any certificate today. Someone able to intercept
  the connection can read the Elasticsearch password and everything ORBIT
  writes, including audit records.
- **Redis** can't use TLS at all today: `use_ssl: true` fails before
  connecting. Operators who need Redis are left with plaintext.

Both services are disabled by default, so connections change only for
deployments that turned them on. One exception: malformed TLS settings
(`verify_certs`, `redis.use_ssl`) stop startup even if the service is disabled.

## Decisions

1. **ORBIT refuses to start** when audit is stored in Elasticsearch and the
   certificate fails verification or the CA file is invalid. Ordinary outages
   and the optional Elasticsearch logging keep today's behavior.
2. **Verification is on by default right away**, with an explicit opt-out.
3. **Audit doesn't use `info()`**, which needs the cluster-level `monitor`
   privilege. It relies on the `indices.exists()` call it already makes,
   which needs only index-level privileges
   ([Elasticsearch privileges](https://www.elastic.co/docs/reference/elasticsearch/security-privileges)).

## Current state

Checked by running ORBIT's own classes against local TLS servers with a
self-signed certificate (redis-py 8.2.1, elasticsearch-py 9.6.2).

| Connection | Code | Today |
| :--- | :--- | :--- |
| Elasticsearch logging | `server/services/logger_service.py:75` | `verify_certs: False`, hard-coded |
| Elasticsearch audit | `server/services/audit/elasticsearch_audit_strategy.py:127` | Same. The password was sent to an untrusted server |
| Elasticsearch admin audit | `server/services/audit/elasticsearch_admin_audit_strategy.py:76` | Same |
| Redis cache | `server/services/cache_backends/redis_provider.py:214-217` | Passes `ssl=True` to `ConnectionPool`, which rejects it with a `TypeError`. The cache is disabled and nothing is sent |

Details that shape the design:

- **No warning.** All three Elasticsearch clients also set
  `ssl_show_warn: False`.
- **`ping()` hides the reason.** On a certificate error it returns `False`
  instead of raising, and the three callers ignore the result. In the test,
  `LoggerService` logged "Successfully connected" just before failing.
- **Audit failures are swallowed at four levels**, so changing only the
  clients would not stop startup:
  - `elasticsearch_audit_strategy.py:152`
  - `elasticsearch_admin_audit_strategy.py:93`
  - `audit_service.py:191` and `:218`
  - `service_factory.py:694`

  Above these, `initialize_all_services` and the lifespan handler already
  re-raise.
- **The logger's failure hides the audit failure.** `LoggerService` starts
  first (`service_factory.py:170,178`) and sets `elasticsearch.enabled` to
  `False` in the shared config when it fails. Audit then never tries to
  connect, and reports Elasticsearch as "disabled in configuration".

## Configuration

The same two settings for both services, with the names the Elasticsearch
vector retriever already uses:

```yaml
internal_services:
  elasticsearch:
    verify_certs: true    # Check the server's certificate (https nodes only)
    # ca_certs: "/path/to/ca.pem"   # CA file for a private or self-signed certificate
  redis:
    use_ssl: false
    verify_certs: true    # Check the server's certificate (when use_ssl is true)
    # ca_certs: "/path/to/ca.pem"
```

**Strict parsing.** Add both `verify_certs` settings to `_SECURITY_FLAGS` in
`server/config/config_manager.py`, which exists so that a typo can't turn a
protection off. Don't use `is_true_value`, which reads anything it doesn't
recognize as false. Checked with the existing function:

| Value | Result |
| :--- | :--- |
| Missing or null | Left out, so the default applies: verification on |
| `true`/`false`, and the other words the function accepts | Real boolean |
| `ture`, an empty string (an unset environment variable), `2` | Startup fails, naming the setting |

Add `internal_services.redis.use_ssl` as well: a typo there silently means
plaintext. As with the existing flags, an invalid value is rejected even if
the service is disabled.

Turning verification off logs a WARNING at every startup that names the
service and the setting.

## Implementation

### 1. Shared TLS helper and exception

- **`CertificateConfigurationError`**: one dedicated exception for failed
  verification and for an unusable CA file.
- **CA file check**: load the file with the `ssl` module before creating a
  client. Left to themselves, the two libraries report a bad file at different
  times and with different errors.
- **Classification**: find the underlying `ssl.SSLCertVerificationError` and
  use its `verify_code`. Each message names the service, the cause and the fix:

  | Cause | How it is detected | Message points to |
  | :--- | :--- | :--- |
  | Untrusted CA or self-signed | `verify_code` 18, 19, 20 or 21 | `ca_certs` |
  | Expired | `verify_code` 10 | Renewing the server's certificate |
  | Hostname mismatch | `verify_code` 62, or 64 for an IP address | The configured `node` or `host` |
  | CA file missing | `FileNotFoundError` | The `ca_certs` path |
  | CA file unreadable | `PermissionError`, other `OSError` | File permissions or path type |
  | CA file malformed | `ssl.SSLError` while loading | PEM format |
  | Any other verification failure | Other codes | OpenSSL's own message |

  Messages for expired certificates and wrong hostnames don't suggest turning
  verification off.
- **Trap**: elasticsearch-py nests errors in `.errors`, and aiohttp's
  `ClientConnectorCertificateError` passes an `isinstance` check for
  `SSLCertVerificationError` but has no `verify_code`. The real error is in
  its `certificate_error`. redis-py keeps it in `__cause__`.

### 2. Elasticsearch

- Use the helper's TLS arguments in all three clients, and only for `https`
  nodes: the client raises `ValueError` for `ca_certs` on an `http` node.
- **Audit strategies**: remove `ping()` and let `indices.exists()` be the
  connection check. Keep the 5-second limit on that call, so an unreachable
  server doesn't hold up startup longer than today.
- **`LoggerService`**: remove `ping()` and put the same limit on the `info()`
  call it already makes, so it needs no new privilege. Log success only after
  that call returns.
- **`LoggerService`** stops changing the shared config when it fails. Its own
  checks also test `self.es_client`, so clearing the client is enough.

### 3. Stopping startup when audit can't verify the certificate

- Re-raise `CertificateConfigurationError` ahead of the broad handler at each
  of the four levels listed above. Close the client first.
- All other exceptions keep their current handling.
- `LoggerService` logs the error and continues, as it does today.
- With several workers, uvicorn stops the parent process when a worker fails
  at startup, so there is no restart loop. In a test with the installed
  version, the exit code was 3 with one worker but 0 with two. A process
  manager that restarts only on failure would read 0 as a clean stop, so
  document it.

This applies at startup. A certificate that expires while ORBIT is running
still causes failed writes that are only logged, as for any other outage.

### 4. Redis

- Use `connection_class=redis.SSLConnection` when `use_ssl` is true, instead
  of the unsupported `ssl` argument. Map the settings to `ssl_cert_reqs` and
  `ssl_ca_certs`.
- Keep hostname checking on whenever verification is on.
- Add both settings to `_create_cache_key`. Otherwise two configurations that
  differ only in verification would share one client.
- On a certificate failure, log the classified error and disable the cache, as
  for any Redis failure today. Never retry without verification.

### 5. Configuration and docs

- Add the settings to `config/config.yaml` and
  `install/default-config/config.yaml`, changing no other default.
- Document private CAs, the opt-out, startup refusal and the upgrade steps in
  `docs/server.md`.
- Update SC-8 in `docs/security/nist-sp800-53-and-ai-security.md`.
- Add a CHANGELOG entry with a **May need action** note.

## Upgrade impact

| Deployment | Effect |
| :--- | :--- |
| Elasticsearch, publicly trusted certificate | None expected |
| Elasticsearch **audit**, private or self-signed certificate | **ORBIT doesn't start** until `ca_certs` is set or verification is turned off |
| Elasticsearch **logging only**, private or self-signed certificate | Elasticsearch logging stops, with an error, until the same fix |
| Elasticsearch over `http` | None. Still unencrypted |
| Redis with `use_ssl: true` | **The cache starts working** if the certificate is trusted. See below |
| Redis with `use_ssl: false` | None. Still unencrypted |
| Either service disabled | None, unless a TLS setting is malformed. Then **ORBIT doesn't start** |

- **Redis starts being used, and cleared.** Until now these deployments ran
  without the Redis cache. Once it connects, quotas and cached data start
  using it. `clear_cache_on_startup` is `true` by default, so each start also
  deletes keys matching `prompt:*`, `session:*`, `thread:*`,
  `thread_dataset:*`, `rate_limit:*`, `cache:*`, `qcache:*` and `temp:*` in
  the configured database. These patterns aren't specific to ORBIT: if other
  applications or ORBIT instances share that database, give ORBIT its own `db`
  or turn clearing off **before upgrading**.
- **CAs trusted only by the operating system** may need `ca_certs` for
  Elasticsearch, because elasticsearch-py uses its own bundle (certifi) by
  default.

## Verification

Automated tests use local TLS servers and certificates generated per test, so
they need no real Elasticsearch or Redis.

**Connections**, for each of the three Elasticsearch clients and for Redis:

- An untrusted certificate is rejected, and the server receives no
  credentials.
- The same certificate is accepted with `ca_certs`.
- Expired certificates, wrong hostnames, and missing, unreadable or malformed
  CA files each produce their own actionable error.
- `verify_certs: false` connects and logs the warning.

**Configuration** (extend `server/tests/test_config/test_security_flags.py`):

- Invalid and empty values stop startup, even if the service is disabled.
- Missing and null values use each setting's own default:

  | Setting | Default |
  | :--- | :--- |
  | `redis.use_ssl` | `false` |
  | `redis.verify_certs` | `true` |
  | `elasticsearch.verify_certs` | `true` |

- Shipped defaults other than the new settings are unchanged.

**Startup**, through the real application lifespan:

- A certificate failure in either audit strategy, conversation or admin,
  reaches the application boundary and stops startup. So does an invalid CA
  file.
- This still holds when `LoggerService` fails first on the same certificate.
- A connection timeout or refused connection doesn't stop startup, and takes
  no longer than today.
- A certificate failure that affects only logging doesn't stop startup.

**Regressions:**

- Plaintext Redis and `http` Elasticsearch still work, including an `http`
  node with `ca_certs` set.
- An audit account without the `monitor` privilege still works: `HEAD /` and
  `GET /` return 403, and audit initializes.
- Redis providers that differ only in `verify_certs` or `ca_certs` don't share
  an instance.

**Manual, before release:** one real Elasticsearch and one real Redis over TLS.

## Out of scope

- **Outbound Redis and Elasticsearch datasources.** The retrievers already
  verify by default. Two small gaps could be follow-ups: the Redis retriever
  has no CA setting, and neither does `elasticsearch_datasource.py`.
- **PostgreSQL.** The default `sslmode: prefer` encrypts when possible but
  doesn't verify the certificate. It deserves its own plan.
- **MySQL intent retriever: likely bug, to confirm separately.** It passes
  `use_ssl=True` unless `ssl_disabled` is set
  (`server/retrievers/base/mysql_connection_mixin.py:59`). The installed
  mysql-connector-python rejects that argument when called directly.
- **Client certificates (mutual TLS)** and certificate pinning.
