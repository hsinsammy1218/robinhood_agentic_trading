"""Offline regression tests for scripts/robinhood_mcp_login.py (fake data only)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest
from pydantic import AnyUrl

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
LOGIN_PATH = SCRIPTS_DIR / "robinhood_mcp_login.py"


@pytest.fixture(scope="module")
def login_mod():
    spec = importlib.util.spec_from_file_location("robinhood_mcp_login_under_test", LOGIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Keep the module name unique so pytest reloads cleanly across runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fake_client_info(login_mod):
    return login_mod.OAuthClientInformationFull(
        client_id="fake-client-id-for-tests",
        client_secret="fake-client-secret-cccccccccccccccccccccccc",
        redirect_uris=[AnyUrl("http://127.0.0.1:3030/callback")],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        client_name="robinhood-agentic-trading-test",
    )


def _fake_tokens(login_mod, *, with_refresh: bool = True):
    return login_mod.OAuthToken(
        access_token="fake-access-token-dddddddddddddddddddddddddddd",
        token_type="Bearer",
        expires_in=3600,
        refresh_token=("fake-refresh-token-eeeeeeeeeeeeeeeeeeeeeeeeeeee" if with_refresh else None),
    )


def test_write_secure_json_sets_owner_only_mode(login_mod, tmp_path):
    path = tmp_path / "auth-cache.json"
    login_mod.write_secure_json(path, {"ok": True, "note": "fake"})

    mode = path.stat().st_mode & 0o777
    assert mode == 0o600
    assert json.loads(path.read_text(encoding="utf-8")) == {"ok": True, "note": "fake"}


def test_write_secure_json_replaces_existing_atomically(login_mod, tmp_path):
    path = tmp_path / "auth-cache.json"
    path.write_text('{"stale": true}', encoding="utf-8")
    # Leave a world-readable mode; secure write must tighten it.
    path.chmod(0o644)

    login_mod.write_secure_json(path, {"stale": False, "value": "fake"})

    assert json.loads(path.read_text(encoding="utf-8")) == {"stale": False, "value": "fake"}
    assert path.stat().st_mode & 0o777 == 0o600
    # No leftover temp files from the atomic write.
    leftovers = list(tmp_path.glob(".auth-cache.json.*.tmp"))
    assert leftovers == []


def test_file_token_storage_round_trips_fake_auth(login_mod, tmp_path):
    path = tmp_path / ".robinhood_mcp_oauth_cache.json"
    storage = login_mod.FileTokenStorage(path)

    asyncio.run(storage.set_client_info(_fake_client_info(login_mod)))
    asyncio.run(storage.set_tokens(_fake_tokens(login_mod)))

    assert path.exists()
    assert path.stat().st_mode & 0o777 == 0o600
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert "client_info" in on_disk
    assert "tokens" in on_disk
    assert on_disk["tokens"]["access_token"].startswith("fake-access-token-")

    reloaded = login_mod.FileTokenStorage(path)
    tokens = asyncio.run(reloaded.get_tokens())
    client_info = asyncio.run(reloaded.get_client_info())
    assert tokens is not None
    assert tokens.access_token.startswith("fake-access-token-")
    assert client_info is not None
    assert client_info.client_id == "fake-client-id-for-tests"


def test_file_token_storage_ignores_corrupt_cache(login_mod, tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not-json", encoding="utf-8")
    storage = login_mod.FileTokenStorage(path)
    assert asyncio.run(storage.get_tokens()) is None
    assert asyncio.run(storage.get_client_info()) is None


def test_format_mcp_init_failure_excludes_body(login_mod):
    message = login_mod.format_mcp_init_failure(401)
    assert "401" in message
    assert "secret" not in message.lower()
    assert "{" not in message
    # Ensure the helper API cannot accidentally interpolate a body.
    assert message == "MCP initialize failed after OAuth (HTTP 401)"


def test_success_lines_omit_token_by_default(login_mod, tmp_path):
    token = "fake-access-token-ffffffffffffffffffffffffffffffff"
    lines = login_mod.success_lines(
        cache_path=tmp_path / "cache.json",
        expires_in=7200,
        has_refresh_token=True,
        print_token=False,
        access_token=token,
    )
    blob = "\n".join(lines)
    assert token not in blob
    assert "Bearer " not in blob
    assert "ROBINHOOD_MCP_AUTHORIZATION=" not in blob
    assert "--print-token" in blob


def test_success_lines_print_token_opt_in(login_mod, tmp_path):
    token = "fake-access-token-gggggggggggggggggggggggggggggggg"
    lines = login_mod.success_lines(
        cache_path=tmp_path / "cache.json",
        expires_in=None,
        has_refresh_token=False,
        print_token=True,
        access_token=token,
    )
    blob = "\n".join(lines)
    assert f"ROBINHOOD_MCP_AUTHORIZATION=Bearer {token}" in blob


def test_redirect_handler_omits_auth_url_by_default(login_mod):
    opened: list[str] = []
    logs: list[str] = []
    fake_url = "https://example.test/oauth/authorize?code_challenge=fake&state=fake-state"

    handler = login_mod.make_redirect_handler(
        print_auth_url=False,
        open_browser=lambda url: opened.append(url) or True,
        log=logs.append,
    )
    asyncio.run(handler(fake_url))

    assert opened == [fake_url]
    blob = "\n".join(logs)
    assert fake_url not in blob
    assert "--print-auth-url" in blob


def test_redirect_handler_prints_auth_url_when_requested(login_mod):
    logs: list[str] = []
    fake_url = "https://example.test/oauth/authorize?client_id=fake&state=fake-state-2"

    handler = login_mod.make_redirect_handler(
        print_auth_url=True,
        open_browser=lambda _url: True,
        log=logs.append,
    )
    asyncio.run(handler(fake_url))

    assert fake_url in "\n".join(logs)


def test_local_connection_ready_from_env_only(login_mod, tmp_path):
    status = login_mod.local_connection_ready(
        tmp_path / "missing-cache.json",
        {"ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake-env-token", "ROBINHOOD_ACCOUNT_NUMBER": "acct-fake"},
    )
    assert status["ready"] is True
    assert status["env_has_authorization"] is True
    assert status["cache_has_access_token"] is False
    assert status["account_configured"] is True
    assert "fake-env-token" not in json.dumps(status)


def test_local_connection_ready_from_cache_only(login_mod, tmp_path):
    path = tmp_path / "cache.json"
    login_mod.write_secure_json(
        path,
        {
            "tokens": {
                "access_token": "fake-access-token-hhhhhhhhhhhhhhhhhhhhhhhhhhhh",
                "token_type": "Bearer",
                "expires_in": 60,
            }
        },
    )
    status = login_mod.local_connection_ready(path, {})
    assert status["ready"] is True
    assert status["cache_has_access_token"] is True
    assert status["env_has_authorization"] is False
    assert "fake-access-token-" not in json.dumps(status)


def test_local_connection_ready_false_when_missing(login_mod, tmp_path):
    status = login_mod.local_connection_ready(tmp_path / "nope.json", {})
    assert status["ready"] is False
    assert status["cache_readable"] is False


def test_check_ready_cli_exit_codes(login_mod, tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent.json"
    monkeypatch.delenv("ROBINHOOD_MCP_AUTHORIZATION", raising=False)
    monkeypatch.delenv("ROBINHOOD_ACCOUNT_NUMBER", raising=False)

    assert login_mod.main(["--check-ready", "--cache-path", str(missing)]) == 2
    err_out = capsys.readouterr().out
    assert "not ready" in err_out
    assert "Bearer" not in err_out

    ready_cache = tmp_path / "ready.json"
    login_mod.write_secure_json(
        ready_cache,
        {"tokens": {"access_token": "fake-access-token-iiiiiiiiiiiiiiiiiiiiiiiiiiii", "token_type": "Bearer"}},
    )
    assert login_mod.main(["--check-ready", "--cache-path", str(ready_cache)]) == 0
    ok_out = capsys.readouterr().out
    assert "ready" in ok_out
    assert "fake-access-token-" not in ok_out


def test_parse_args_defaults_are_safe(login_mod):
    args = login_mod.parse_args([])
    assert args.print_token is False
    assert args.print_auth_url is False
    assert args.check_ready is False


def test_resolve_authorization_header_prefers_env(login_mod, tmp_path):
    cache = tmp_path / "cache.json"
    login_mod.write_secure_json(
        cache,
        {"tokens": {"access_token": "fake-cache-token-kkkkkkkkkkkkkkkkkkkkkkkkkk", "token_type": "Bearer"}},
    )
    header = login_mod.resolve_authorization_header(
        cache,
        {"ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake-env-token-llllllllllllllllllllllll"},
    )
    assert header == "Bearer fake-env-token-llllllllllllllllllllllll"


def test_resolve_authorization_header_from_cache_memory(login_mod, tmp_path):
    cache = tmp_path / "cache.json"
    login_mod.write_secure_json(
        cache,
        {"tokens": {"access_token": "fake-cache-token-mmmmmmmmmmmmmmmmmmmmmmmmmm", "token_type": "Bearer"}},
    )
    header = login_mod.resolve_authorization_header(cache, {})
    assert header == "Bearer fake-cache-token-mmmmmmmmmmmmmmmmmmmmmmmmmm"
    assert login_mod.resolve_authorization_header(tmp_path / "missing.json", {}) is None


def test_owner_only_mode_constant(login_mod):
    assert login_mod.CACHE_FILE_MODE == 0o600
    assert stat.filemode(0o600 | stat.S_IFREG).endswith("------")


def test_failure_hides_sdk_details(login_mod, capsys):
    login_mod._print_failure(RuntimeError("Bearer FAKE_SECRET"))
    result = capsys.readouterr()
    assert "RuntimeError" in result.err
    assert "FAKE_SECRET" not in result.out + result.err


@pytest.mark.parametrize("status", [200, 401, 307])
def test_local_refresh_only(login_mod, tmp_path, monkeypatch, capsys, status):
    cache = tmp_path / "oauth.json"
    storage = login_mod.FileTokenStorage(cache)
    info = _fake_client_info(login_mod).model_copy(update={
        "client_secret": None, "token_endpoint_auth_method": "none",
    })
    old = _fake_tokens(login_mod)
    asyncio.run(storage.set_client_info(info))
    asyncio.run(storage.set_tokens(old))
    previous = cache.read_bytes()

    async def post(self, url, *, data):
        assert not self.follow_redirects
        assert url == "https://api.robinhood.com/oauth2/token/"
        assert data["refresh_token"] == old.refresh_token
        assert data["grant_type"] == "refresh_token"
        return login_mod.httpx.Response(status, json={
            "access_token": "renewed-test-token", "token_type": "Bearer",
            "expires_in": 3600,
        })

    monkeypatch.setattr(login_mod.httpx.AsyncClient, "post", post)
    result = login_mod.main(["--cache-path", str(cache), "--refresh"])
    output = str(capsys.readouterr())
    assert old.refresh_token not in output and "renewed-test-token" not in output
    if status == 200:
        assert result == 0
        renewed = asyncio.run(login_mod.FileTokenStorage(cache).get_tokens())
        assert renewed.access_token == "renewed-test-token"
        assert renewed.refresh_token == old.refresh_token
        assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    else:
        assert result == 1
        assert cache.read_bytes() == previous
