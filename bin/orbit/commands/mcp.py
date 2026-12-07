"""
MCP OAuth login/status commands.

Unlike every other orbit command, these talk directly to the local
filesystem rather than the running server's HTTP API: they read
config/mcp_clients.yaml's `auth:` block and write to the same
~/.orbit/mcp_oauth/<server>.json file the server process reads via
services.mcp_oauth_token_storage.FileTokenStorage — there's no admin API
surface for "run a loopback OAuth flow from the CLI process," and building
one would mean proxying a browser redirect through the server for no
benefit in ORBIT's single-deployment model.
"""

import argparse
import asyncio
import os
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml
from rich.console import Console
from rich.table import Table

from bin.orbit.commands import BaseCommand
from bin.orbit.utils.output import OutputFormatter

console = Console()

# server/ is added to sys.path so this can import the same services the
# running server uses — see the project_root insertion below.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SERVER_ROOT = _PROJECT_ROOT / "server"
if str(_SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVER_ROOT))

# Unlike the running server (server/main.py's load_environment()), the CLI
# never sourced .env — so a ${VAR}-referenced client_id/client_secret in
# auth: would silently expand to the literal "${VAR}" text and be rejected
# by the authorization server as an unknown/invalid client. Load it here too.
try:
    from dotenv import load_dotenv

    _env_path = _PROJECT_ROOT / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass


def _load_mcp_clients_block(config_path: str) -> dict:
    path = Path(config_path)
    if not path.is_absolute():
        path = _PROJECT_ROOT / config_path
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("mcp_clients") or {}


def _resolve_protocol(config_path: str, server_config: dict) -> str:
    """The `protocol` mode (auto | legacy) this server is dialed with: its own
    entry, else the mcp_clients-level default, else "auto". Resolved by the
    server's own MCPClientManager logic, so precedence and the fallback for
    an invalid value can't drift from what the running server does.

    Both values first get the server's own ${VAR} / ${VAR:-default}
    expansion (config_manager._process_env_vars) — left as a literal
    placeholder, a `${ORBIT_MCP_MODE}` that the server reads as legacy would
    be invalid here and fall back to auto, probing a peer the operator
    configured not to be probed. (Env vars only: the server's optional
    secrets backend is configured in config.yaml, which the CLI doesn't load.)"""
    from config.config_manager import _process_env_vars
    from services.mcp_client_service import MCPClientManager

    def _expanded_protocol(entry: dict) -> dict:
        return _process_env_vars({"protocol": entry["protocol"]}) if "protocol" in entry else {}

    defaults = _expanded_protocol(_load_mcp_clients_block(config_path))
    return MCPClientManager(defaults).protocol_for({**server_config, **_expanded_protocol(server_config)})


def _load_server_config(config_path: str, server_name: str | None = None):
    servers = _load_mcp_clients_block(config_path).get("servers") or []
    if server_name is None:
        return servers
    for entry in servers:
        if entry.get("name") == server_name:
            return entry
    return None


class _CallbackResult:
    received: bool = False
    code: str | None = None
    state: str | None = None
    iss: str | None = None
    error: str | None = None


class _CallbackHTTPServer(HTTPServer):
    """HTTPServer whose wait can be ended from another thread: interrupt()
    sets `stop` (checked between accept slices) and shuts down the
    connection being served, if any — a blocked read on it returns EOF at
    once, so a peer that connected but never finished its request can't
    hold the worker."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._connection: socket.socket | None = None

    def finish_request(self, request, client_address):
        # The lock makes "register this connection" and interrupt()'s
        # "set stop, shut down the registered connection" mutually ordered:
        # a connection accepted after interrupt() sees `stop` and is dropped.
        with self._lock:
            if self.stop.is_set():
                return
            self._connection = request
        try:
            super().finish_request(request, client_address)
        finally:
            with self._lock:
                self._connection = None

    def interrupt(self) -> None:
        with self._lock:
            self.stop.set()
            if self._connection is not None:
                try:
                    self._connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def handle_error(self, request, client_address):
        # A connection cut by interrupt() fails mid-read or mid-reply; that's
        # expected, not worth a traceback on the operator's terminal.
        pass


def _bind_loopback_listener(port: int) -> HTTPServer:
    """Bind 127.0.0.1:port for the OAuth redirect *before* the browser is
    opened, so an authorization server that redirects immediately (an
    existing browser session, instant SSO approval) never hits connection
    refused against a listener that hasn't started yet."""
    result = _CallbackResult()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # silence default stderr logging
            pass

        def do_GET(self):
            if self.server.stop.is_set():
                # Cut by interrupt(): whatever was read is a truncated request,
                # not a redirect (a bare "GET /callback?code=" parses as one).
                return
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            result.code = (params.get("code") or [None])[0]
            result.state = (params.get("state") or [None])[0]
            # RFC 9207 issuer identification: required by authorization
            # servers advertising authorization_response_iss_parameter_supported;
            # the SDK rejects a missing iss for those servers.
            result.iss = (params.get("iss") or [None])[0]
            result.error = (params.get("error") or [None])[0]
            result.received = True
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body>Login complete. You may close this tab.</body></html>")

    server = _CallbackHTTPServer(("127.0.0.1", port), Handler)
    server.result = result  # type: ignore[attr-defined]
    return server


# How long the callback worker waits for a connection between checks of
# its stop flag. A connection already being read is cut by interrupt().
_CALLBACK_POLL_SECONDS = 0.2


def _wait_for_callback(server: _CallbackHTTPServer) -> _CallbackResult:
    """Block the calling thread until one request arrives on an already-bound
    listener or server.interrupt() is called, then close it and return the
    captured callback params.

    It has to stop promptly when interrupted: on Ctrl-C, asyncio.run()
    cancels the awaiting task but then joins its default executor *before*
    re-raising KeyboardInterrupt, so nothing on the main thread runs until
    this worker returns. Waiting for a connection happens in short slices
    that check `stop`; reading an accepted connection is ended by
    interrupt() shutting that connection down.
    """
    result = server.result  # type: ignore[attr-defined]
    server.timeout = _CALLBACK_POLL_SECONDS
    try:
        while not result.received and not server.stop.is_set():
            server.handle_request()
    except OSError:
        pass  # socket closed under us; the caller is already reporting why
    finally:
        try:
            server.server_close()
        except OSError:
            pass
    return result


async def _await_callback(listener: _CallbackHTTPServer, timeout: float = 300.0) -> _CallbackResult:
    """Run _wait_for_callback in an executor worker for at most `timeout`
    seconds. On timeout, cancellation (Ctrl-C) or failure, interrupt the
    worker, whether it is waiting for a connection or reading one. The
    deadline is enforced here, on the event loop, because the worker can't
    check a clock while blocked reading a stalled connection."""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(loop.run_in_executor(None, _wait_for_callback, listener), timeout)
    except TimeoutError:
        return listener.result  # type: ignore[attr-defined]
    finally:
        listener.interrupt()


async def _prime_static_client(provider, storage, client_id: str, client_secret, redirect_uris: list, scope) -> None:
    """Preset a freshly built OAuthClientProvider with a preregistered
    client_id/client_secret, so it opts out of RFC 7591 dynamic client
    registration instead of attempting it on the first authorization
    request. Setting `provider.context.client_info` alone isn't enough: the
    SDK's own lazy `_initialize()` runs on the first request (since
    `provider._initialized` starts False) and unconditionally overwrites
    `context.client_info` with `await storage.get_client_info()` — usually
    None on a first login — which would clobber this and still trigger
    registration. Load `current_tokens` the same way `_initialize()` would
    (there may already be one from a prior login) and mark the provider
    pre-initialized so `_initialize()` never runs at all.
    """
    from services.mcp_oauth_token_storage import build_static_client_info

    provider.context.client_info = build_static_client_info(client_id, client_secret, redirect_uris, scope)
    provider.context.current_tokens = await storage.get_tokens()
    provider._initialized = True


class MCPLoginCommand(BaseCommand):
    """Run the browser OAuth login flow for one MCP server and store its token."""

    def __init__(self, formatter: OutputFormatter):
        self.formatter = formatter

    @property
    def name(self) -> str:
        return "mcp login"

    @property
    def description(self) -> str:
        return "Log in to an OAuth-protected MCP server via the browser"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("server_name", help="Name of the server under mcp_clients.servers")
        parser.add_argument("--config", default="config/mcp_clients.yaml", help="Path to mcp_clients.yaml")
        parser.add_argument("--port", type=int, default=None, help="Override the server's auth.redirect_port")

    def execute(self, args: argparse.Namespace) -> int:
        server_config = _load_server_config(args.config, args.server_name)
        if server_config is None:
            self.formatter.error(f"Server '{args.server_name}' not found in {args.config}")
            return 1

        auth_cfg = server_config.get("auth") or {}
        if auth_cfg.get("type") != "oauth2":
            self.formatter.error(
                f"Server '{args.server_name}' has no auth: {{type: oauth2}} block configured — nothing to log in for"
            )
            return 1

        url = server_config.get("url", "")
        if not url:
            self.formatter.error(f"Server '{args.server_name}' has no url configured")
            return 1

        port = args.port or auth_cfg.get("redirect_port", 8765)
        scopes = auth_cfg.get("scopes") or []
        # ${VAR} references: _load_server_config is a raw yaml.safe_load with
        # no substitution pass, unlike MCPClientManager._expand_headers on
        # the server side — expand here explicitly, or a literal
        # "${GOOGLE_OAUTH_CLIENT_ID}" string reaches the provider as the
        # client_id. Matches _expand_headers's expandvars semantics: an
        # unset variable is left as the literal "${VAR}" text rather than
        # silently becoming an empty string.
        client_id = auth_cfg.get("client_id")
        if client_id:
            client_id = os.path.expandvars(str(client_id))
        client_secret = auth_cfg.get("client_secret")
        if client_secret:
            client_secret = os.path.expandvars(str(client_secret))

        # Negotiate exactly as the running server will: a server marked
        # `protocol: legacy` (it ignores the 2026-07-28 probe) must not be
        # probed here either, or login would stall on that probe.
        protocol = _resolve_protocol(args.config, server_config)

        # Bound here (not inside _login) so this exact socket can be closed
        # below on every exit — success (a still-valid token means no
        # callback ever consumed it), failure, and Ctrl-C (see that handler).
        listener = _bind_loopback_listener(port)
        try:
            asyncio.run(self._login(
                args.server_name, url, scopes, port, client_id, client_secret, listener, protocol=protocol,
            ))
        except KeyboardInterrupt:
            # By the time this runs, asyncio.run() has already cancelled the
            # login task and joined the callback worker — _await_callback
            # stops that worker on cancellation, so the join is prompt (see
            # _wait_for_callback). The listener is closed in the finally below.
            self.formatter.warning("Login cancelled.")
            return 130
        except Exception as e:  # noqa: BLE001 - surfaced to the operator as a login failure
            self.formatter.error(f"Login failed: {e}")
            return 1
        finally:
            listener.server_close()

        self.formatter.success(
            f"Logged in to '{args.server_name}'. Token stored; ORBIT will refresh it automatically."
        )
        return 0

    async def _login(
        self,
        server_name: str,
        url: str,
        scopes: list,
        port: int,
        client_id: str | None = None,
        client_secret: str | None = None,
        listener: HTTPServer | None = None,
        protocol: str = "auto",
    ) -> None:
        from mcp.client import Client
        from mcp.client.auth import OAuthClientProvider
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
        from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        # The caller binds the loopback listener (before opening the
        # browser, and before the SDK calls redirect_handler, which happens
        # strictly before callback_handler — see
        # OAuthClientProvider._perform_authorization_code_grant) so it can
        # close this exact socket on every exit. One bound here is ours to close.
        if listener is None:
            listener = _bind_loopback_listener(port)
            try:
                return await self._login(
                    server_name, url, scopes, port, client_id, client_secret, listener, protocol=protocol,
                )
            finally:
                listener.server_close()

        async def redirect_handler(authorize_url: str) -> None:
            console.print(f"[blue]Opening browser for authorization:[/blue]\n  {authorize_url}")
            if not webbrowser.open(authorize_url):
                console.print("[yellow]Could not open a browser automatically — open the URL above manually.[/yellow]")

        async def callback_handler() -> AuthorizationCodeResult:
            result = await _await_callback(listener)
            if result.error or not result.code:
                raise RuntimeError(f"Authorization callback did not return a code (error={result.error})")
            return AuthorizationCodeResult(code=result.code, state=result.state, iss=result.iss)

        redirect_uris = [f"http://127.0.0.1:{port}/callback"]
        metadata = OAuthClientMetadata(
            redirect_uris=redirect_uris,
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=" ".join(scopes) or None,
            client_name="ORBIT",
        )
        fingerprint = compute_fingerprint(url, client_id, scopes, port)
        storage = FileTokenStorage(server_name, fingerprint=fingerprint)
        # Must run before anything below reads from storage: a stored token
        # for a different identity (url/client_id/scopes/redirect_port
        # changed since the last login) must never be handed to the SDK or
        # to _prime_static_client — both would otherwise send a bearer token
        # minted for the old configuration to the new endpoint instead of
        # starting a fresh authorization flow.
        await storage.check_and_apply_fingerprint()
        provider = OAuthClientProvider(
            server_url=url,
            client_metadata=metadata,
            storage=storage,
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
        )
        if client_id:
            await _prime_static_client(provider, storage, client_id, client_secret, redirect_uris, metadata.scope)

        headers = {"Accept": "application/json, text/event-stream"}
        # Same connection as the server's (MCPClientManager._create_connection):
        # mcp.client.Client in the server's `protocol` mode — "auto" probes
        # `server/discover` (2026-07-28) and falls back to `initialize`,
        # "legacy" sends `initialize` directly.
        async with (
            create_mcp_http_client(headers=headers, auth=provider) as http_client,
            Client(streamable_http_client(url, http_client=http_client), mode=protocol, cache=None) as client,
        ):
            # Protocol negotiation (`server/discover` or `initialize`) and
            # `tools/list` don't require credentials on every provider
            # (Google Drive's MCP endpoint answers them unauthenticated) —
            # only an actual tool call is. The SDK's OAuthClientProvider
            # only starts the interactive authorization-code flow (opening
            # the browser, exchanging the code, storing tokens) in response
            # to a real 401, so without this call connecting alone would
            # report "logged in" without ever having run the OAuth dance.
            # Any one authenticated tool call is enough to trigger it — its
            # own result (success or business-logic error) is irrelevant
            # here, only the 401 challenge it provokes.
            tools = (await client.list_tools()).tools
            if tools:
                await client.call_tool(tools[0].name, {})

        if not provider.context.current_tokens or not provider.context.current_tokens.access_token:
            raise RuntimeError(
                f"No token was issued by '{url}' — the server may not require "
                "OAuth for the calls this command made, or the authorization "
                "flow did not complete."
            )

        # The SDK only ever discovers authorization-server metadata (notably
        # token_endpoint) in-memory during this flow and never persists it —
        # save it now so a later refresh (possibly from a freshly started
        # server process, long after this CLI process has exited) knows the
        # right token endpoint instead of falling back to
        # OAuthClientProvider's default "<MCP resource origin>/token", which
        # is wrong whenever the token endpoint is on another origin.
        if provider.context.oauth_metadata is not None:
            await storage.set_oauth_metadata(provider.context.oauth_metadata)

        # A successful login clears any previously recorded credential
        # failure (refresh_rejected/fingerprint_mismatch) and, via
        # set_tokens above, already stamped the file with this login's
        # fingerprint — restoring `ready` on both the CLI and the panel.
        await storage.clear_last_error()


class MCPStatusCommand(BaseCommand):
    """Show whether OAuth-configured MCP servers currently have a stored token."""

    def __init__(self, formatter: OutputFormatter):
        self.formatter = formatter

    @property
    def name(self) -> str:
        return "mcp status"

    @property
    def description(self) -> str:
        return "Show OAuth login status for MCP servers"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("server_name", nargs="?", help="Show only this server")
        parser.add_argument("--config", default="config/mcp_clients.yaml", help="Path to mcp_clients.yaml")

    def execute(self, args: argparse.Namespace) -> int:
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        servers = _load_server_config(args.config)
        oauth_servers = [s for s in servers if (s.get("auth") or {}).get("type") == "oauth2"]
        if args.server_name:
            oauth_servers = [s for s in oauth_servers if s.get("name") == args.server_name]
            if not oauth_servers:
                self.formatter.error(
                    f"Server '{args.server_name}' not found or has no auth: {{type: oauth2}} block"
                )
                return 1

        if not oauth_servers:
            self.formatter.info("No OAuth-configured MCP servers found")
            return 0

        table = Table(show_header=True, header_style="bold magenta")
        table.add_column("Server")
        table.add_column("Status")
        table.add_column("Expires")
        table.add_column("Client registered")

        _STATUS_DISPLAY = {
            "ready": "[green]ready[/green]",
            "not_logged_in": "[yellow]not logged in[/yellow]",
            "needs_relogin": "[red]needs relogin[/red]",
        }

        for server in oauth_servers:
            name = server.get("name", "")
            auth_cfg = server.get("auth") or {}
            url = server.get("url", "")
            # _load_server_config is a raw yaml.safe_load with no ${VAR}
            # substitution (unlike the server's own config loading) — expand
            # client_id here too, or the fingerprint computed here would
            # differ from the one MCPClientManager computes server-side.
            client_id = auth_cfg.get("client_id")
            if client_id:
                client_id = os.path.expandvars(str(client_id))
            fingerprint = compute_fingerprint(
                url, client_id, auth_cfg.get("scopes") or [],
                auth_cfg.get("redirect_port", 8765),
            )
            storage = FileTokenStorage(name, fingerprint=fingerprint)
            # Mirrors _build_oauth_provider's pre-warm: a stored token for a
            # different identity (config changed, or a legacy pre-fingerprint
            # file) must be invalidated here too, so `mcp status` agrees with
            # the admin panel's oauth_status for the same server.
            asyncio.run(storage.check_and_apply_fingerprint())
            tokens, client_info, last_error = asyncio.run(self._read_status(storage))

            if last_error is not None:
                oauth_status = "needs_relogin"
            elif tokens is not None:
                oauth_status = "ready"
            else:
                oauth_status = "not_logged_in"

            expires_display = "-"
            if tokens is not None:
                expires_display = f"{tokens.expires_in}s from last refresh" if tokens.expires_in else "unknown"

            table.add_row(
                name, _STATUS_DISPLAY[oauth_status], expires_display, "yes" if client_info else "no",
            )

        console.print(table)
        return 0

    @staticmethod
    async def _read_status(storage):
        return await storage.get_tokens(), await storage.get_client_info(), await storage.get_last_error()
