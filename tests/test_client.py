import base64
import json
import time

from vinted import client, config


def _jwt(**claims):
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'none'})}.{b64(claims)}.sig"


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    config.update_env({"VINTED_ACCESS_TOKEN_WEB": _jwt(sub=7, exp=int(time.time()) - 60),
                       "VINTED_REFRESH_TOKEN_WEB": "r1"})
    return client.VintedClient()


def test_refresh_uses_the_token_another_process_rotated(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    # another process refreshed after this client started; its access token has expired by now too
    config.update_env({"VINTED_ACCESS_TOKEN_WEB": _jwt(sub=7, exp=int(time.time()) - 30),
                       "VINTED_REFRESH_TOKEN_WEB": "r2"})
    sent = []

    def post(url, **kw):
        sent.append(c._cookie("refresh_token_web"))
        c._set_cookie("refresh_token_web", "r3")  # Vinted rotates it
        return _Resp(200, {"access_token": _jwt(sub=7, exp=int(time.time()) + 7200)})

    monkeypatch.setattr(c.session, "post", post)
    assert c.refresh() and sent == ["r2"]  # never the rotated r1: replaying it revokes the session
    assert config.load_env()["VINTED_REFRESH_TOKEN_WEB"] == "r3"


def test_rejected_refresh_token_logs_out_everywhere(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(c.session, "post", lambda url, **kw: _Resp(401))
    assert client.VintedClient().logged_in
    assert not c.refresh()
    assert not config.load_env()["VINTED_REFRESH_TOKEN_WEB"]
    assert not client.VintedClient().logged_in  # the studio now offers a new login


def test_renewed_session_is_saved_even_while_another_process_reads_env(tmp_path, monkeypatch):
    real, calls = config.os.replace, []

    def busy_twice(src, dst):  # Windows: .env can't be replaced while the studio has it open
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(32, "the file is being used by another process")
        real(src, dst)

    monkeypatch.setattr(config.os, "replace", busy_twice)
    config.update_env({"VINTED_REFRESH_TOKEN_WEB": "r2"}, path=tmp_path / ".env")
    assert config.load_env(tmp_path / ".env")["VINTED_REFRESH_TOKEN_WEB"] == "r2" and len(calls) == 3


def test_vinted_says_in_plain_words_why_it_refused():
    import pytest

    r = _Resp(400, {"code": 99, "message": "Det finns några fel", "message_code": "validation_error",
                    "errors": [{"field": "size", "value": "Fyll i storlek för att fortsätta"}], "payload": {}})
    with pytest.raises(client.VintedError) as e:
        client.VintedClient._json(None, r, "update_live_item")
    assert str(e.value) == "update_live_item -> 400: Fyll i storlek för att fortsätta (size)"
