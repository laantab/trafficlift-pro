import time
from unittest import mock

from backend import tiktok_drafts as t


class Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def test_expired_token_is_refreshed(monkeypatch):
    stored = {}
    monkeypatch.setenv('TIKTOK_CLIENT_KEY', 'k')
    monkeypatch.setenv('TIKTOK_CLIENT_SECRET', 's')
    old = dict(token='old', profile={'open_id': 'u'}, expires=time.time() - 10,
               refresh='r1', refresh_expires=time.time() + 1000)
    monkeypatch.setattr(t.store, 'get', lambda kind, key: old)
    monkeypatch.setattr(t.store, 'put', lambda kind, key, value: stored.update(value))
    with mock.patch.object(t.requests, 'post', return_value=Resp(dict(
            access_token='new', expires_in=86400, refresh_token='r2', refresh_expires_in=31536000))) as post:
        grant = t.connected()
    assert grant['token'] == 'new' and grant['refresh'] == 'r2'
    assert post.call_args.kwargs['data']['grant_type'] == 'refresh_token'
    assert stored['token'] == 'new'


def test_no_refresh_token_asks_to_connect(monkeypatch):
    old = dict(token='old', profile={'open_id': 'u'}, expires=time.time() - 10)
    monkeypatch.setattr(t.store, 'get', lambda kind, key: old)
    try:
        t.connected()
    except t.HTTPException as error:
        assert error.status_code == 409
    else:
        raise AssertionError('expected 409')
