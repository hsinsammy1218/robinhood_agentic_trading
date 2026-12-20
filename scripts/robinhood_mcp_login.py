#!/usr/bin/env python3
"""Obtain a Robinhood MCP Bearer token for standalone runs (e.g. Render).

Opens Robinhood's OAuth login in your browser, completes the MCP authorization
code flow, then caches auth materials locally with owner-only permissions.

By default this script never prints access tokens or OAuth authorization URLs,
and never logs raw HTTP failure bodies. Use ``--print-token`` / ``--print-auth-url``
only when you intentionally need those values on a trusted terminal.

Usage:
    python scripts/robinhood_mcp_login.py
    python scripts/robinhood_mcp_login.py --check-ready
    python scripts/robinhood_mcp_login.py --print-token
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import webbrowser
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx
from mcp.shared.auth import AuthorizationCodeResult
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from pydantic import AnyUrl

MCP_URL = "https://agent.robinhood.com/mcp/trading"
CALLBACK_PORT = 3030
CALLBACK_PATH = "/callback"
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}{CALLBACK_PATH}"
CACHE_PATH = Path(__file__).resolve().parent / ".robinhood_mcp_oauth_cache.json"
CACHE_FILE_MODE = 0o600

_INIT_BODY = {
    "jsonrpc": "2.0",
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "robinhood-agentic-trading", "version": "1.0"},
    },
    "id": 1,
}


def write_secure_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with owner-only (0o600) permissions."""

    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, CACHE_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, CACHE_FILE_MODE)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def format_mcp_init_failure(status_code: int) -> str:
    """Build a failure message that never includes a raw response body."""

    return f"MCP initialize failed after OAuth (HTTP {status_code})"


def authorization_header_value(access_token: str) -> str:
    return f"Bearer {access_token}"


def success_lines(
    *,
    cache_path: Path,
    expires_in: int | None,
    has_refresh_token: bool,
    print_token: bool,
    access_token: str | None,
) -> list[str]:
    """Human-readable success output. Tokens appear only when ``print_token`` is set."""

    lines = [
        "[login] Authorization complete.",
        f"[login] Auth cache updated at {cache_path} (owner-only permissions).",
        "[login] Also set ROBINHOOD_ACCOUNT_NUMBER=<your agentic account>",
    ]
    if print_token:
        if not access_token:
            raise ValueError("print_token requested but no access token is available")
        lines.extend(
            [
                "",
                "Set this in Render (Environment) and in your local .env:",
                f"ROBINHOOD_MCP_AUTHORIZATION={authorization_header_value(access_token)}",
            ]
        )
    else:
        lines.append(
            "[login] Token not printed (default). Re-run with --print-token on a trusted terminal if needed."
        )
    if expires_in:
        hours = expires_in // 3600
        lines.append(
            f"[login] Token expires in ~{hours}h ({expires_in}s). Re-run this script when auth fails."
        )
    if has_refresh_token:
        lines.append(
            "[login] Refresh token present in cache; Render cannot auto-refresh — re-run after expiry."
        )
    return lines


def local_connection_ready(
    cache_path: Path,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Report whether local MCP auth materials look present without network I/O.

    Never returns secret values — only readiness booleans and non-sensitive hints.
    """

    source = os.environ if env is None else env
    env_auth = (source.get("ROBINHOOD_MCP_AUTHORIZATION") or "").strip()
    env_has_authorization = bool(env_auth)
    account_configured = bool((source.get("ROBINHOOD_ACCOUNT_NUMBER") or "").strip())

    cache_has_access_token = False
    cache_has_client_info = False
    cache_readable = False
    if cache_path.exists():
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            cache_readable = isinstance(raw, dict)
            if cache_readable:
                tokens = raw.get("tokens")
                if isinstance(tokens, dict):
                    token = tokens.get("access_token")
                    cache_has_access_token = isinstance(token, str) and bool(token.strip())
                cache_has_client_info = isinstance(raw.get("client_info"), dict)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            cache_readable = False

    ready = env_has_authorization or cache_has_access_token
    return {
        "ready": ready,
        "env_has_authorization": env_has_authorization,
        "cache_has_access_token": cache_has_access_token,
        "cache_has_client_info": cache_has_client_info,
        "cache_readable": cache_readable,
        "account_configured": account_configured,
        "cache_path": str(cache_path),
    }


class FileTokenStorage(TokenStorage):
    """Persist OAuth client registration and tokens with owner-only atomic writes."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._tokens: OAuthToken | None = None
        self._client_info: OAuthClientInformationFull | None = None
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if "client_info" in data:
            try:
                self._client_info = OAuthClientInformationFull.model_validate(data["client_info"])
            except Exception:
                self._client_info = None
        if "tokens" in data:
            try:
                self._tokens = OAuthToken.model_validate(data["tokens"])
            except Exception:
                self._tokens = None

    async def _save(self) -> None:
        payload: dict[str, Any] = {}
        if self._client_info is not None:
            payload["client_info"] = self._client_info.model_dump(mode="json")
        if self._tokens is not None:
            payload["tokens"] = self._tokens.model_dump(mode="json")
        if not payload:
            return
        write_secure_json(self._path, payload)

    def access_token_in_memory(self) -> str | None:
        """Return the in-memory access token string, if any (never prints it)."""

        if self._tokens is None:
            return None
        token = self._tokens.access_token
        if isinstance(token, str) and token.strip():
            return token.strip()
        return None

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens = tokens
        await self._save()

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self._client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client_info = client_info
        await self._save()


def resolve_authorization_header(
    cache_path: Path = CACHE_PATH,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return a Bearer Authorization header from env or cached tokens (in memory).

    Preference order:
    1. ``ROBINHOOD_MCP_AUTHORIZATION`` from ``env`` / process environment
    2. Access token loaded into memory from the login helper cache file

    Never prints or logs the resolved value.
    """

    source = os.environ if env is None else env
    env_auth = (source.get("ROBINHOOD_MCP_AUTHORIZATION") or "").strip()
    if env_auth:
        return env_auth

    storage = FileTokenStorage(cache_path)
    token = storage.access_token_in_memory()
    if not token:
        return None
    if token.lower().startswith("bearer "):
        return token
    return authorization_header_value(token)


class _CallbackHandler(BaseHTTPRequestHandler):
    callback_data: dict[str, Any]

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if "code" in query:
            self.callback_data["iss"] = query.get("iss", [None])[0]
            self.callback_data["code"] = query["code"][0]
            self.callback_data["state"] = query.get("state", [None])[0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h1>Robinhood callback received</h1>"
                b"<p>Return to the terminal. Do not refresh this page.</p></body></html>"
            )
            return
        if "error" in query:
            self.callback_data["error"] = query["error"][0]
            self.send_response(400)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            msg = escape(query["error"][0]).encode()
            self.wfile.write(
                b"<html><body><h1>Authorization failed</h1><p>" + msg + b"</p></body></html>"
            )
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, _format: str, *_args: Any) -> None:
        return


class CallbackServer:
    def __init__(self) -> None:
        self.callback_data: dict[str, Any] = {"code": None, "state": None, "error": None}
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        data = self.callback_data

        class Handler(_CallbackHandler):
            callback_data = data

        self._server = HTTPServer(("127.0.0.1", CALLBACK_PORT), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        print(f"[login] Callback server listening on {REDIRECT_URI}", file=sys.stderr)

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=2)

    async def wait_for_code(self, timeout: float = 300.0) -> tuple[str, str | None]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.callback_data.get("code"):
                return self.callback_data["code"], self.callback_data.get("state")
            if self.callback_data.get("error"):
                raise RuntimeError(f"OAuth error: {self.callback_data['error']}")
            await asyncio.sleep(0.1)
        raise TimeoutError("Timed out waiting for Robinhood OAuth callback")


def make_redirect_handler(
    *,
    print_auth_url: bool,
    open_browser: Callable[[str], bool] | None = None,
    log: Callable[[str], None] | None = None,
) -> Callable[[str], Any]:
    """Build the OAuth redirect handler used during interactive login."""

    opener = open_browser or webbrowser.open
    logger = log or (lambda message: print(message, file=sys.stderr))

    async def redirect_handler(authorization_url: str) -> None:
        logger("[login] Opening browser for Robinhood login...")
        if print_auth_url:
            logger(
                "[login] If the browser does not open, visit the authorization URL "
                "(printed because --print-auth-url was set):"
            )
            logger(authorization_url)
        else:
            logger(
                "[login] Authorization URL not printed (default). "
                "Re-run with --print-auth-url if the browser does not open."
            )
        opener(authorization_url)

    return redirect_handler


async def _login(
    *,
    cache_path: Path = CACHE_PATH,
    print_auth_url: bool = False,
    open_browser: Callable[[str], bool] | None = None,
) -> OAuthToken:
    storage = FileTokenStorage(cache_path)
    callback_server = CallbackServer()
    callback_server.start()

    redirect_handler = make_redirect_handler(
        print_auth_url=print_auth_url,
        open_browser=open_browser,
    )

    async def callback_handler() -> AuthorizationCodeResult:
        print("[login] Waiting for browser redirect (do not refresh the success page)...", file=sys.stderr)
        code, state = await callback_server.wait_for_code()
        return AuthorizationCodeResult(code=code, state=state, iss=callback_server.callback_data.get("iss"))

    oauth = OAuthClientProvider(
        server_url=MCP_URL,
        client_metadata=OAuthClientMetadata(
            client_name="robinhood-agentic-trading",
            redirect_uris=[AnyUrl(REDIRECT_URI)],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
        ),
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )

    try:
        async with httpx.AsyncClient(auth=oauth, follow_redirects=True, timeout=120.0) as http_client:
            # One request triggers OAuth once (streamable_http_client can race and burn the auth code).
            response = await http_client.post(
                MCP_URL,
                json=_INIT_BODY,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
            )
            if response.status_code >= 400:
                raise RuntimeError(format_mcp_init_failure(response.status_code))
    finally:
        callback_server.stop()

    tokens = await storage.get_tokens()
    if not tokens or not tokens.access_token:
        raise RuntimeError("OAuth completed but no access token was stored")
    return tokens


def _print_failure(exc: BaseException) -> None:
    # SDK exceptions can contain response bodies, callback URLs or credentials.
    print(
        f"[login] Failed ({type(exc).__name__}). Check connection and retry sign-in.",
        file=sys.stderr,
    )


async def refresh_cached_login(path: Path) -> bool:
    """Renew an existing public client grant without browser or order access."""
    storage = FileTokenStorage(path)
    old = await storage.get_tokens()
    client = await storage.get_client_info()
    if not old or not old.refresh_token or not client or not client.client_id:
        return False
    if client.client_secret or client.token_endpoint_auth_method != "none":
        return False
    async with httpx.AsyncClient(follow_redirects=False, timeout=20) as session:
        response = await session.post(
            "https://api.robinhood.com/oauth2/token/",
            data={"grant_type": "refresh_token", "refresh_token": old.refresh_token,
                  "client_id": client.client_id, "resource": MCP_URL},
        )
    if response.status_code != 200:
        print(f"[login] Refresh failed (HTTP {response.status_code}).", file=sys.stderr)
        return False
    token = OAuthToken.model_validate(response.json())
    if not token.access_token.strip():
        return False
    token.refresh_token = token.refresh_token or old.refresh_token
    token.scope = token.scope or old.scope
    await storage.set_tokens(token)
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Robinhood MCP OAuth login helper. By default does not print tokens or "
            "authorization URLs."
        )
    )
    parser.add_argument(
        "--print-token",
        action="store_true",
        help="Print ROBINHOOD_MCP_AUTHORIZATION=Bearer … (off by default).",
    )
    parser.add_argument(
        "--print-auth-url",
        action="store_true",
        help="Print the OAuth authorization URL if the browser may not open (off by default).",
    )
    parser.add_argument(
        "--check-ready",
        action="store_true",
        help="Offline local readiness check for cached/env MCP auth (no network).",
    )
    parser.add_argument(
        "--cache-path",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--refresh", action="store_true", help="Renew local cached login only.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cache_path = args.cache_path or CACHE_PATH

    if args.refresh:
        try:
            if asyncio.run(refresh_cached_login(cache_path)):
                print("[login] Local OAuth cache renewed.")
                return 0
        except Exception as exc:
            _print_failure(exc)
            return 1
        print("[login] Local login could not be renewed. Sign in again.", file=sys.stderr)
        return 1

    if args.check_ready:
        status = local_connection_ready(cache_path)
        # Safe summary only — never dump secrets.
        print(
            "[login] Local MCP connection readiness: "
            f"{'ready' if status['ready'] else 'not ready'}"
        )
        print(
            "[login] "
            f"env_auth={status['env_has_authorization']} "
            f"cache_token={status['cache_has_access_token']} "
            f"cache_client={status['cache_has_client_info']} "
            f"account={status['account_configured']} "
            f"cache_readable={status['cache_readable']}"
        )
        return 0 if status["ready"] else 2

    print("[login] Stop any other running login scripts first (Ctrl+C).", file=sys.stderr)
    try:
        tokens = asyncio.run(
            _login(
                cache_path=cache_path,
                print_auth_url=args.print_auth_url,
            )
        )
    except Exception as exc:
        _print_failure(exc)
        return 1

    for line in success_lines(
        cache_path=cache_path,
        expires_in=tokens.expires_in,
        has_refresh_token=bool(tokens.refresh_token),
        print_token=args.print_token,
        access_token=tokens.access_token,
    ):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
