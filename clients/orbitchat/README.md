# ORBIT Chat App

A standalone chat application for ORBIT that can be installed as an npm package and run as a CLI tool. All API communication is routed through a built-in Express proxy that maps adapter names to backend API keys, so **no secrets ever reach the browser**.

## Installation

### As an npm Package (CLI Tool)

Install globally:
```bash
npm install -g orbitchat
```

Or install locally:
```bash
npm install orbitchat
```

Installed CLI commands:
- `orbitchat` — starts the ORBIT Chat server directly
- `orbitchat-daemon` — shell wrapper with `--start/--stop/--restart/--force-restart/--status`

## Quick Start

1. Define your adapter secrets via the `ORBIT_ADAPTER_KEYS` or `VITE_ADAPTER_KEYS` environment variable:
   ```bash
   # Mapping of Adapter ID -> API Key
   export ORBIT_ADAPTER_KEYS='{"simple-chat":"my-secret-key"}'
   ```

2. Run the CLI:
   ```bash
   orbitchat
   ```

3. Open `http://localhost:5173` — select an agent and start chatting.

> **Tip:** For custom adapter names, descriptions, backend URLs, or multiple adapters pointing to different hosts, create an `orbitchat.yaml` (see `orbitchat.yaml.example`) and pass it via `--config ./orbitchat.yaml`. Without it, adapters default to `http://localhost:3000` with the adapter ID as the display name.

## Architecture

```
Browser  ──X-Adapter-Name──▶  Express proxy  ──X-API-Key──▶  ORBIT backend
                              (bin/orbitchat.js)
```

The frontend never handles API keys. Instead:
- The browser sends an `X-Adapter-Name` header with every API request.
- The Express proxy looks up the adapter, injects the real `X-API-Key`, and forwards the request to the configured backend URL.
- `GET /api/adapters` returns non-secret adapter metadata (name, description, notes, model) — never keys or backend URLs.

## CLI Options

```bash
orbitchat [options]

Options:
  --port PORT        Server port (default: 5173)
  --host HOST        Server host (default: localhost)
  --open             Open browser automatically
  --config PATH      Path to orbitchat.yaml (default: ./orbitchat.yaml)
  --api-only         Run API proxy only (no UI serving)
  --cors-origin URL  Allowed CORS origin in api-only mode (default: *)
  --help, -h         Show help message
  --version, -v      Show version number
```

### Examples

```bash
# Start with a custom config file
orbitchat --config /path/to/orbitchat.yaml

# Start with adapter keys defined inline (defaults to http://localhost:3000)
ORBIT_ADAPTER_KEYS='{"Chat":"mykey"}' orbitchat

# API proxy only — no UI, no build required
orbitchat --api-only --port 5174

# API proxy with restricted CORS origin
orbitchat --api-only --port 5174 --cors-origin http://localhost:3001
```

## API-Only Mode

Use `--api-only` to run the Express proxy **without** serving the built-in chat UI. This is useful when you are building your own frontend and only need the proxy layer to keep API keys off the browser.

```bash
orbitchat --api-only --port 5174
```

In this mode:
- No `dist/` directory or `npm run build` is required.
- CORS headers are added automatically (default `Access-Control-Allow-Origin: *`). Use `--cors-origin` to restrict to a specific origin.
- All `/api/*` proxy routes and `GET /api/adapters` work exactly the same as in full mode.

### API contract for custom UIs

Your frontend needs to do two things:

1. **Discover adapters** — `GET /api/adapters` returns:
   ```json
   {
     "adapters": [
       { "name": "Simple Chat", "description": "...", "notes": "...", "model": "gpt-4o-mini" }
     ]
   }
   ```

2. **Send requests with `X-Adapter-Name`** — every call to `/api/*` must include the header:
   ```
   X-Adapter-Name: Simple Chat
   ```
   The proxy resolves the adapter, injects the real `X-API-Key`, and forwards the request to the backend URL configured for that adapter.

### Endpoint reference

| Method | Path | Headers | Description |
|--------|------|---------|-------------|
| GET | `/api/adapters` | — | List available adapter metadata (name, description, notes, model) |
| POST | `/api/v1/chat` | `X-Adapter-Name`, `X-Session-ID` | Send a chat message (SSE streaming response) |
| POST | `/api/files/upload` | `X-Adapter-Name` | Upload a file (multipart/form-data) |
| GET | `/api/files` | `X-Adapter-Name` | List uploaded files |
| GET | `/api/files/:id` | `X-Adapter-Name` | Get file info |
| DELETE | `/api/files/:id` | `X-Adapter-Name` | Delete a file |
| GET | `/api/v1/autocomplete?q=...&limit=5` | `X-Adapter-Name` | Autocomplete suggestions |

## Configuring Adapters

Configuration is split between **metadata/URLs** (in `orbitchat.yaml`) and **secrets** (in environment variables).

### 1. Metadata in `orbitchat.yaml`

Define your adapters list in the YAML file:

```yaml
adapters:
  - id: "simple-chat"
    name: "Simple Chat"
    apiUrl: "http://localhost:3000"
    description: "Basic chat interface using the default conversational agent."
  - id: "document-qa"
    name: "Document QA"
    apiUrl: "http://localhost:3000"
    description: "Chat with uploaded documents."
    notes: "Supports PDF, DOCX, and plain text uploads."
```

| Field | Description |
|-------|-------------|
| `id` | **Required.** Unique identifier used to match the API key in `.env` |
| `name` | Display name shown in the agent selector |
| `apiUrl` | Backend URL (defaults to `api.url`, then `http://localhost:3000`) |
| `description` | Short summary shown in dropdowns |
| `notes` | Markdown content shown in the chat empty state |

### 2. Secrets in `.env`

Provide the API keys via `ORBIT_ADAPTER_KEYS` (or `VITE_ADAPTER_KEYS`) as a JSON object keyed by adapter `id`:

```bash
VITE_ADAPTER_KEYS='{
  "simple-chat": "secret-key-1",
  "document-qa": "secret-key-2"
}'
```

The system deep-merges these sources at runtime.

## Configuration

### Runtime Config File

Runtime settings are loaded from `orbitchat.yaml` (see `orbitchat.yaml.example`). The configuration uses a nested structure:

```yaml
application:
  name: "ORBIT Chat"
api:
  url: "http://localhost:3000"
features:
  enableUpload: true
server:
  trustProxy: false
```

Header logos (`header.logoUrl`, `header.logoUrlLight`, `header.logoUrlDark`) support:
- Remote URLs, for example `https://example.com/logo.png`
- Local file paths (absolute or relative to `orbitchat.yaml`), for example `./public/logo.png`

Theme-aware logo selection order:
- Light theme: `header.logoUrlLight` -> `header.logoUrl` -> `header.logoUrlDark`
- Dark theme: `header.logoUrlDark` -> `header.logoUrl` -> `header.logoUrlLight`

Default logo fallback behavior:
- If `header.logoUrlLight` is empty or whitespace, ORBIT Chat uses `/orbit-logo-light.png`.
- If `header.logoUrlDark` is empty or whitespace, ORBIT Chat uses `/orbit-logo-dark.png`.
- These paths are resolved from the app root (Vite `public/` directory), alongside `favicon.svg`.
- Example:
  ```yaml
  header:
    logoUrlLight: ""
    logoUrlDark: ""
  ```
  With this config, light/dark themes automatically use the default files from `public/`.

Server/reverse proxy setting:
- `server.trustProxy` maps directly to Express `app.set('trust proxy', value)`.
- Default is `false`.
- Set `server.trustProxy: 1` when ORBIT Chat is behind a single trusted reverse proxy.

Content Security Policy:
- The server sends an enforcing `Content-Security-Policy` header with the app. Scripts may load only from the app's own origin, the inline config script (allowed by hash), `startupScripts` (their `src` origin, or a hash of their `content`) and nothing else; `eval` and injected inline scripts are blocked. Images and media may load from any `https:` host.
- The Auth0 `domain` or the Microsoft login origin (Entra) is allowed for login automatically. This includes a `VITE_AUTH_DOMAIN` set only at build time: the build records it in `dist/.orbitchat-build.json` (not served), and the server uses it when no domain is set at runtime, as the app does.
- `server.contentSecurityPolicy.directives` appends sources to a directive, for example a script loaded by a startup script:
  ```yaml
  server:
    contentSecurityPolicy:
      directives:
        script-src: ["https://www.googletagmanager.com"]
        connect-src: ["https://www.google-analytics.com"]
  ```
- `server.contentSecurityPolicy.reportOnly: true` sends `Content-Security-Policy-Report-Only` instead, to find what a policy would block before enforcing it. `enabled: false` removes the header.

### Environment Variables

Adapter secrets are provided via:
- `ORBIT_ADAPTER_KEYS` (Preferred)
- `VITE_ADAPTER_KEYS`

Auth secrets are read from:
- `VITE_AUTH_DOMAIN`
- `VITE_AUTH_CLIENT_ID`
- `VITE_AUTH_AUDIENCE`

The CLI loads `.env` and `.env.local` from the current working directory on startup.

## Development

### Local Development Setup

Clone the repository and install dependencies:

```bash
npm install
npm run dev
```

### Building for Production

```bash
npm run build
```

The output is written to `dist/`. Serve it with:

```bash
orbitchat --port 8080
```

`public/` assets are copied into `dist/` during build. Because the npm package publishes `dist/`, default logo assets such as `orbit-logo-light.png` and `orbit-logo-dark.png` are included in published builds.

## Troubleshooting

### `GET /api/adapters` returns 404

This means orbitchat started with no adapters configured in `orbitchat.yaml`. Check:

1. `orbitchat.yaml` contains a non-empty `adapters` list with unique `id` values.
2. The CLI startup logs show "Loaded N configured adapters".

### No Adapters Available

If the agent selector shows no adapters:
1. Verify that `orbitchat.yaml` contains the adapters you intend to expose.
2. Check the CLI startup logs for "Loaded N configured adapters".
3. Ensure the browser is using the expected configuration file.

Configured adapters without a matching non-empty `ORBIT_ADAPTER_KEYS` (or `VITE_ADAPTER_KEYS`) entry remain visible, but requests to them return `503` until their secret is configured.

### Stale Configuration

If you've updated `orbitchat.yaml` but don't see changes:
1. The CLI watches the YAML file and should restart automatically.
2. Clear browser site data/localStorage for the app origin to ensure no stale session state is being used.

### `ERR_ERL_UNEXPECTED_X_FORWARDED_FOR` (rate limit + reverse proxy)

If you see a log like:

```txt
ValidationError: The 'X-Forwarded-For' header is set but the Express 'trust proxy' setting is false (default).
code: 'ERR_ERL_UNEXPECTED_X_FORWARDED_FOR'
```

this usually means ORBIT Chat is running behind a reverse proxy (Nginx, ingress controller, load balancer, Cloudflare, etc.) that adds `X-Forwarded-For`, but Express is still using the default `trust proxy = false`.

Why this matters:
1. The app still runs (this is a validation warning), but guest rate limiting may identify client IPs incorrectly.
2. In the worst case, many users can be rate-limited as if they were a single client.

How to prevent it:
1. If you are behind a trusted reverse proxy, set this in `orbitchat.yaml`:
   ```yaml
   server:
     trustProxy: 1
   ```
2. If you are not intentionally behind a proxy, remove unexpected `X-Forwarded-For` injection in your network path.
3. As a temporary workaround, disable guest rate limiting in `orbitchat.yaml`:
   ```yaml
   guestLimits:
     rateLimit:
       enabled: false
   ```

Reference: https://express-rate-limit.github.io/ERR_ERL_UNEXPECTED_X_FORWARDED_FOR/

### `install-scripts` warning for `browser-tabs-lock`

During `npm install -g orbitchat` you may see:

```txt
npm warn install-scripts 1 package had install scripts blocked because they are not covered by allowScripts:
npm warn install-scripts   browser-tabs-lock@1.3.0 (postinstall: node scripts/postinstall.js)
```

This is harmless — `browser-tabs-lock` (a transitive dependency of `@auth0/auth0-react`) only prints a promotional console message in its postinstall script. npm blocks install scripts from dependencies by default unless the top-level project explicitly allows them, so this warning is expected and does not affect functionality.

To silence it, allow the script explicitly:

```bash
npm install -g --allow-scripts=browser-tabs-lock orbitchat
```

## Security

- The browser **never** sees real API keys. The Express proxy maps adapter names to keys server-side.
- `GET /api/adapters` only exposes non-secret metadata (name, description, notes, model) — never keys or backend URLs.
- Keep `VITE_ADAPTER_KEYS` out of source control.
- Run the proxy behind HTTPS in production.
