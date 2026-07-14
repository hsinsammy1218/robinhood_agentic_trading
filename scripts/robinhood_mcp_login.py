#!/usr/bin/env python3
"""Obtain a Robinhood MCP Bearer token for standalone runs (e.g. Render).

Opens Robinhood's OAuth login in your browser, completes the MCP authorization
code flow, then prints the value to set as ROBINHOOD_MCP_AUTHORIZATION.

Usage:
    python scripts/robinhood_mcp_login.py

Copy the printed line into Render (or your local .env). The token expires;
re-run this script and update Render when live MCP calls start failing auth.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import webbrowser
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from pydantic import AnyUrl

MCP_URL = "https://agent.robinhood.com/mcp/trading"
CALLBACK_PORT = 3030
CALLBACK_PATH = "/callback"
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}{CALLBACK_PATH}"
CACHE_PATH = Path(__file__).resolve().parent / ".robinhood_mcp_oauth_cache.json"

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


class FileTokenStorage(TokenStorage):
    """Persist OAuth client registration between runs; tokens stay in memory."""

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
        except (OSError, json.JSONDecodeError):
            return
        if "client_info" in data:
            self._client_info = OAuthClientInformationFull.model_validate(data["client_info"])

    async def _save_client_info(self) -> None:
        if not self._client_info:
            return
        payload = {"client_info": self._client_info.model_dump(mode="json")}
        self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self._client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client_info = client_info
        await self._save_client_info()


class _CallbackHandler(BaseHTTPRequestHandler):
    callback_data: dict[str, Any]

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if "code" in query:
            self.callback_data["code"] = query["code"][0]
            self.callback_data["state"] = query.get("state", [None])[0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h1>Robinhood MCP authorized</h1>"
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


async def _login() -> OAuthToken:
    storage = FileTokenStorage(CACHE_PATH)
    callback_server = CallbackServer()
    callback_server.start()

    async def redirect_handler(authorization_url: str) -> None:
        print("[login] Opening browser for Robinhood login...", file=sys.stderr)
        print(f"[login] If the browser does not open, visit:\n{authorization_url}\n", file=sys.stderr)
        webbrowser.open(authorization_url)

    async def callback_handler() -> tuple[str, str | None]:
        print("[login] Waiting for browser redirect (do not refresh the success page)...", file=sys.stderr)
        return await callback_server.wait_for_code()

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
                raise RuntimeError(
                    f"MCP initialize failed after OAuth ({response.status_code}): {response.text[:500]}"
                )
    finally:
        callback_server.stop()

    tokens = await storage.get_tokens()
    if not tokens or not tokens.access_token:
        raise RuntimeError("OAuth completed but no access token was stored")
    return tokens


def _print_failure(exc: BaseException) -> None:
    import traceback

    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            _print_failure(sub)
        return
    print(f"[login] Failed: {exc}", file=sys.stderr)
    traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)


def main() -> int:
    print("[login] Stop any other running login scripts first (Ctrl+C).", file=sys.stderr)
    try:
        tokens = asyncio.run(_login())
    except Exception as exc:
        _print_failure(exc)
        return 1

    header_value = f"Bearer {tokens.access_token}"
    print("\nSet this in Render (Environment) and in your local .env:\n")
    print(f"ROBINHOOD_MCP_AUTHORIZATION={header_value}")
    print("\nAlso set:")
    print("ROBINHOOD_ACCOUNT_NUMBER=<your agentic account>")
    if tokens.expires_in:
        print(
            f"\nToken expires in ~{tokens.expires_in // 3600}h ({tokens.expires_in}s). "
            "Re-run this script when auth fails."
        )
    if tokens.refresh_token:
        print("(Render cannot auto-refresh — re-run this script after expiry.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
