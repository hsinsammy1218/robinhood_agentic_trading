import base64
import json
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet, InvalidToken

from research.penny import renew99 as r


@pytest.fixture
def grant(tmp_path,monkeypatch):
    key = Fernet.generate_key()
    seed = Fernet(key).encrypt(json.dumps(dict(client="fake-client",refresh="fixture-old")).encode()).decode()
    monkeypatch.setattr(r,"STORE",tmp_path)
    monkeypatch.setenv("PENNY99_GRANT_KEY",key.decode())
    monkeypatch.setattr(r.time,"time",lambda:1000)
    payload = base64.urlsafe_b64encode(b'{"exp":200000}').decode()
    result = dict(token_type="Bearer", access_token=f"test.{payload}.test", refresh_token="fixture-new")
    response = Mock(status_code=200)
    response.json.return_value = result
    post = Mock(return_value=response)
    monkeypatch.setattr(r.httpx,"post",post)
    return tmp_path,key,seed,post


def test_persistence_rotation_and_readonly(grant,monkeypatch):
    root,key,seed,post=grant
    assert r.renew(root,key,seed)
    path=root/"grant.enc"
    initial=path.read_bytes()
    assert b"fixture" not in initial and path.stat().st_mode & 0o777 == 0o600
    assert r.authorization().startswith("Bearer test.")
    assert not r.renew(root,key,"")
    assert post.call_count==1 and path.read_bytes()==initial
    monkeypatch.setattr(r.time,"time",lambda:150000)
    assert r.renew(root,key,seed)
    assert post.call_args.kwargs["data"]["refresh_token"]=="fixture-new"
    assert post.call_args.args[0]==r.TOKEN_URL
    assert not post.call_args.kwargs["follow_redirects"]


@pytest.mark.parametrize("mode",["timeout","denied","crash"])
def test_no_replay(grant,mode,monkeypatch):
    root,key,seed,post=grant
    if mode=="timeout":
        post.side_effect=TimeoutError
    elif mode=="denied":
        post.return_value.status_code=400
    else:
        original=r.save
        def interrupt(path,cipher,data):
            if not data.get("pending"):
                raise OSError
            original(path,cipher,data)
        monkeypatch.setattr(r,"save",interrupt)
    with pytest.raises((RuntimeError,OSError)):
        r.renew(root,key,seed)
    with pytest.raises(RuntimeError):
        r.renew(root,key,seed)
    with pytest.raises(RuntimeError):
        r.authorization()
    assert post.call_count==1


def test_corrupted_cache_never_falls_back(grant):
    root,key,seed,post=grant
    (root/"grant.enc").write_bytes(b"bad")
    with pytest.raises(InvalidToken):
        r.renew(root,key,seed)
    post.assert_not_called()
