# Security Policy

## Supported Versions

Only the versions on the [Releases page](https://github.com/schmitech/orbit/releases) are supported:

| Version         | Supported          | Notes                                             |
| --------------- | ------------------ | ------------------------------------------------- |
| 2.3.6           | :white_check_mark: | Latest, recommended                               |
| 2.3.3 – 2.3.5   | :white_check_mark: | Upgrade to 2.3.6 to get all current security fixes |
| 2.3.2 and older | :x:                |                                                   |
| 2.4.x – 2.23.x  | :x:                | Discontinued; **older** than 2.3.3 (see below)    |

- **Security fixes ship in a new release.** They are not backported, so the fix for a supported version is to upgrade to the latest one.
- **2.3.x replaces 2.23.x.** The 2.4.x – 2.23.x line was discontinued in December 2026 and development continued from 2.3.x. Although 2.23.2 looks newer than 2.3.6, it is not, and tools that sort by version number may get this wrong.
- **Before upgrading**, check the [changelog](CHANGELOG.md) for breaking changes and database upgrade steps.

The OrbitChat client (`clients/orbitchat`) has its own version numbers and [changelog](clients/orbitchat/CHANGELOG.md). Use its latest version.

## Reporting a Vulnerability

**Do not report vulnerabilities in public issues, pull requests or discussions.**

Report them privately through GitHub: [**Report a vulnerability**](https://github.com/schmitech/orbit/security/advisories/new), or use the repository's **Security** tab.

### What to Include

- The ORBIT version or commit, and how it is deployed (Docker, release archive or source)
- The affected component, endpoint or file
- The access an attacker needs: none, an API key, or a user account and its role
- Steps to reproduce, ideally with a minimal proof of concept
- Any configuration that differs from the defaults
- The potential impact, and a suggested fix if you have one

Remove real API keys, passwords and personal data from logs and configuration files before sending them.

### Testing Guidelines

- Test only on an ORBIT instance you own or have permission to test.
- Do not access, change or delete other people's data, or disrupt a service others use.
- Please keep the details private until a fix is released.

### Response Timeline

- **Initial response**: we aim to acknowledge reports within 48 hours
- **Status updates**: every 7 days
- **Resolution**: we strive to resolve critical vulnerabilities within 30 days

### What to Expect

- **If accepted**: we work with you on a fix, release it, and publish a security advisory. We credit you in the advisory unless you prefer to remain anonymous.
- **If declined**: we explain why the report was not considered a security vulnerability.

## Security Advisories

Fixed vulnerabilities are published as [GitHub Security Advisories](https://github.com/schmitech/orbit/security/advisories) and listed in the [changelog](CHANGELOG.md). To be notified, choose **Watch → Custom → Releases and Security alerts** on the repository.

## Securing a Production Deployment

Some defaults are meant for local evaluation. Review these settings in `config/config.yaml` before exposing ORBIT to a network.

**Credentials**
- Change the default admin password, and delete the sample `default-key` API key.
- Keep secrets in environment variables or a [secrets manager](docs/security/secrets-management-setup.md), never in configuration files.

**Access**
- Turn on [two-factor authentication](docs/authentication.md#two-factor-authentication-2fatotp) (`auth.two_factor.enabled`, off by default).
- Restrict admin routes by IP address with the [admin IP allowlist](docs/authentication.md#admin-ip-allowlisting) (`auth.admin_ip_allowlist`, off by default).
- Give each user the [least-privileged role](docs/rbac-architecture.md#built-in-roles) they need.
- To require a signed-in user as well as an API key, set [`auth.require_authenticated_user`](docs/authentication.md#requiring-an-authenticated-user).

**Network**
- Serve all traffic over HTTPS, through a reverse proxy or `general.https` (off by default).
- Replace the wildcard in `security.cors.allowed_origins` with your own origins.
- Turn on [rate limiting](docs/rate-limiting-architecture.md) (`security.rate_limiting.enabled`, off by default).
- If you enable `trust_proxy_headers`, also set `trusted_proxies`; an empty list trusts every proxy header.
- Use `security.ssrf_denylist` to block private networks that MCP servers should not reach.

**Monitoring**
- Turn on audit logging for admin and sign-in events (`admin_events` under `internal_services.audit`, off by default).

For general security questions that don't involve a vulnerability, open a [GitHub issue](https://github.com/schmitech/orbit/issues).
