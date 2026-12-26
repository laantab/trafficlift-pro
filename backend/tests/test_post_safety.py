import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend import post_safety as safety, campaign_api, buffer_publisher as buffer, pinterest_queue as pins


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setenv('TRAFFICLIFT_VIDEO_DIR', str(tmp_path))
    p = tmp_path / 'approved.mp4'
    p.write_bytes(b'approved exact media')
    return p


def test_parallel_workers_send_once(media):
    sent = []
    def worker(n):
        try:
            safety.send('tiktok', 'account', media, str(n), lambda: sent.append(n))
            return True
        except safety.DuplicatePost:
            return False
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(worker, range(30)))
    assert sum(results) == len(sent) == 1


def test_timeout_and_restart_never_authorize_retry(media):
    def lost():
        raise TimeoutError('response lost after provider accepted')
    with pytest.raises(TimeoutError):
        safety.send('facebook', 'account', media, 'campaign:1', lost)
    calls = []
    with pytest.raises(safety.DuplicatePost):
        safety.send('facebook', 'account', media, 'growth:2', lambda: calls.append(1))
    assert not calls
    with safety.database() as db:
        assert db.execute('SELECT state FROM claims').fetchone()[0] == 'unconfirmed'


def test_cross_platform_and_different_media_allowed(media):
    calls = []
    for platform, account in [('youtube','a'), ('facebook','a'), ('youtube','b')]:
        safety.send(platform, account, media, 'job', lambda: calls.append(1))
    other = media.with_name('new.mp4')
    other.write_bytes(b'another video')
    safety.send('youtube', 'a', other, 'new', lambda: calls.append(1))
    assert len(calls) == 4


def test_same_bytes_under_new_filename_blocked(media):
    copy = media.with_name('renamed.mp4')
    copy.write_bytes(media.read_bytes())
    safety.send('instagram', 'a', media, 'one', lambda: None)
    with pytest.raises(safety.DuplicatePost):
        safety.send('instagram', 'a', copy, 'two', lambda: pytest.fail('duplicate sent'))


def test_old_history_and_missing_active_ledger_fail_closed(media):
    with pytest.raises(safety.DuplicatePost):
        safety.send('facebook', 'a', media, 'new', lambda: pytest.fail('legacy duplicate'),
                    [(media, 'legacy')])
    safety.send('youtube', 'a', media, 'one', lambda: None)
    ledger = safety.storage() / 'post-safety' / 'claims.sqlite3'
    ledger.unlink()
    with pytest.raises(safety.DuplicatePost, match='missing'):
        safety.send('youtube', 'a', media, 'two', lambda: pytest.fail('ledger reset'))


def test_direct_and_buffer_pinterest_share_claim(media, monkeypatch):
    folder = campaign_api.root() / 'direct'
    folder.mkdir()
    (folder / 'video.mp4').write_bytes(media.read_bytes())
    monkeypatch.setattr(pins, '_publish_once', lambda row: None)
    pins.publish({'campaign':'direct', 'board':'111'})
    monkeypatch.setattr(buffer, '_publish_once', lambda row, uploaded: pytest.fail('cross-route duplicate'))
    with pytest.raises(safety.DuplicatePost):
        buffer.publish({'service':'pinterest','channel':'buffer-channel','source':'growth',
                        'identifier':'different-id','video_path':str(media)}, {})


def test_legacy_buffer_pin_blocks_direct_path(media):
    with buffer.database() as db:
        db.execute("INSERT INTO posts(source,identifier,channel,service,state,video_path) "
                   "VALUES('growth','old','pin','pinterest','published',?)", (str(media),))
    with pytest.raises(safety.DuplicatePost):
        safety.send('pinterest','owner',media,'pinterest:new',lambda: pytest.fail('legacy cross-route duplicate'))


def test_legacy_direct_pin_blocks_same_operation(media, monkeypatch):
    folder = campaign_api.root() / 'legacy'
    folder.mkdir()
    (folder / 'video.mp4').write_bytes(media.read_bytes())
    with pins.database() as db:
        db.execute("INSERT INTO pins(campaign, board, state, pin) "
                   "VALUES('legacy', 'old-board', 'published', '999')")

    monkeypatch.setattr(pins, '_publish_once', lambda row: pytest.fail('legacy duplicate sent'))
    with pytest.raises(safety.DuplicatePost):
        pins.publish({'campaign': 'legacy', 'board': 'old-board'})


def test_status_is_owner_only_and_does_not_claim_public(media, monkeypatch):
    monkeypatch.setenv('TRAFFICLIFT_HOSTED_VIDEO','1')
    secret = 'owner-test-secret-' + 'x' * 40
    monkeypatch.setenv('TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN',secret)
    app = FastAPI()
    app.include_router(safety.router)
    client = TestClient(app)
    assert client.get('/api/v1/post-safety').status_code == 401
    safety.send('tiktok','a',media,'one',lambda: None)
    response = client.get('/api/v1/post-safety',headers={'x-trafficlift-video-token':secret})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.json()['claims'][0]['state'] == 'submitted'
