"""Single-writer OAuth rotation for the penny worker. No order tools."""
import base64
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet
import httpx

from robinhood_agentic.local_ops import OFFICIAL_MCP_URL

STORE = Path("/var/data/penny99-live")
TOKEN_URL = "https://api.robinhood.com/oauth2/token/"


def expiry(token):
    return int(json.loads(base64.urlsafe_b64decode(token.split(".")[1]+"==="))["exp"])


def save(path, cipher, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(cipher.encrypt(json.dumps(data).encode()))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def load(path, cipher):
    return json.loads(cipher.decrypt(path.read_bytes()))


def renew(root, key, seed):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cipher = Fernet(key)
    path = root/"grant.enc"
    with (root/"grant.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            grant = load(path, cipher)
            if grant.get("pending"):
                raise RuntimeError("Uncertain renewal")
            if expiry(grant["access"]) > time.time()+86400:
                return False
        else:
            grant = json.loads(cipher.decrypt(seed.encode()))
        # Do not repeat an exchange whose outcome is unknown, even on restart.
        save(path, cipher, dict(grant, pending=True))
        response = httpx.post(TOKEN_URL, data={
            "grant_type":"refresh_token", "refresh_token":grant["refresh"],
            "client_id":grant["client"], "resource":OFFICIAL_MCP_URL,
        }, follow_redirects=False, trust_env=False, timeout=20)
        if response.status_code != 200:
            raise RuntimeError("Renewal rejected")
        result = response.json()
        if result["token_type"].lower() != "bearer":
            raise RuntimeError("Unexpected credential type")
        updated = dict(client=grant["client"], access=result["access_token"],
                       refresh=result.get("refresh_token", grant["refresh"]))
        if not updated["refresh"] or expiry(updated["access"]) <= time.time()+3600:
            raise RuntimeError("Invalid renewal")
        save(path, cipher, updated)
        if load(path, cipher) != updated:
            raise RuntimeError("Persistence failed")
        return True


def authorization():
    key = os.environ.get("PENNY99_GRANT_KEY")
    if not key:
        return os.environ["PENNY99_AUTHORIZATION"]
    grant = load(STORE/"grant.enc", Fernet(key))
    if grant.get("pending") or expiry(grant["access"]) <= time.time()+120:
        raise RuntimeError("Grant unavailable")
    return "Bearer " + grant["access"]


if __name__ == "__main__":
    os.umask(0o077)
    try:
        from .auto99 import SERVICE
        if os.getenv("RENDER_SERVICE_ID") != SERVICE:
            raise RuntimeError("Wrong worker")
        if renew(STORE, os.environ["PENNY99_GRANT_KEY"], os.getenv("PENNY99_GRANT_SEED","")):
            print("[penny99] OAuth renewed and encrypted storage verified", flush=True)
    except Exception as exc:
        raise SystemExit("[penny99] renewal stopped: " + type(exc).__name__) from None
