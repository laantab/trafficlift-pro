"""Owner Studio posts a video the owner already has (MP4 or posting kit zip). No network."""
import asyncio
import io
import json
import time
import zipfile

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from backend import campaign_api
from backend import publishing_api as api
from backend import publishing_store as store

CHANNEL, TIPS = 'UC' + 'a' * 22, 'UC' + 'b' * 22
TECHNICAL = {'width': 1080, 'height': 1920, 'duration': 22.4, 'audio_codec': 'aac', 'video_codec': 'h264'}
LINK = 'https://www.amazon.com/dp/B0HT84WN6B'
SHORTS = 'TITLE\nWhen the Group Chat Turns on Your Kid\n\nDESCRIPTION\nOne question to try.\n\nFrom the book.\n#Shorts\n'


class Upload:
    def __init__(self, body, kind):
        self.body, self.headers = body, {'content-type': kind}

    async def stream(self):
        yield self.body


def kit(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('TRAFFICLIFT_VIDEO_DIR', str(tmp_path))
    monkeypatch.setenv('TRAFFICLIFT_PUBLISHING_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(api, 'guard', lambda request, mutation=False: None)
    monkeypatch.setattr(api, 'inspect_media', lambda path: TECHNICAL)
    for slot, channel in (('owner', CHANNEL), ('tips', TIPS)):
        store.put('youtube', slot, {'grant_id': 'g-' + slot, 'access_token': 'a', 'refresh_token': 'r',
                  'expires_at': time.time() + 3600, 'channel_id': channel,
                  'channels': [{'id': channel, 'title': slot}]})
    with campaign_api.database() as db:
        db.execute('INSERT INTO products VALUES(?,?)', ('book', json.dumps(
            {'name': 'Parenting in a Digital Age', 'destination': LINK, 'feature': 'A book', 'prompt': '', 'affiliate': False})))


def load(body, kind='application/zip', product='book'):
    return asyncio.run(api.import_own_video(Upload(body, kind), product))


def test_posting_kit_is_loaded_reviewed_and_queued_once(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    loaded = load(kit({'Video.mp4': b'kit video', 'YouTube-Shorts.txt': SHORTS, 'Cover.png': b'x'}))
    assert loaded['title'] == 'When the Group Chat Turns on Your Kid'
    assert loaded['description'].startswith('One question to try.') and loaded['description'].endswith('/go/parenting-in-a-digital-age-video')
    assert store.jobs() == []                                   # loading never posts
    assert json.loads(api.own_video_status(loaded['id'], None).body) == {}
    choice = dict(title=loaded['title'], description=loaded['description'], visibility='public',
                  made_for_kids=False, synthetic_media=False, confirm=True)
    with pytest.raises(HTTPException):                          # the product link must stay in the description
        api.publish_own_video(loaded['id'], api.OwnShort(**{**choice, 'description': 'No link here.'}), None)
    first = api.publish_own_video(loaded['id'], api.OwnShort(**choice), None)
    again = api.publish_own_video(loaded['id'], api.OwnShort(**choice), None)
    assert first['state'] == 'queued' and again['id'] == first['id'] and len(store.jobs()) == 1
    snapshot = first['snapshot']
    assert snapshot['channel_id'] == CHANNEL and snapshot['source'] == 'owner-upload' and 'grant_id' not in snapshot
    assert (tmp_path / 'publishing' / 'media' / (snapshot['media_hash'] + '.mp4')).read_bytes() == b'kit video'
    assert json.loads(api.own_video_status(loaded['id'], None).body)['id'] == first['id']
    assert not list((tmp_path / 'publishing' / 'media').glob('*.part'))


def test_plain_mp4_can_go_to_the_tips_channel(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    loaded = load(b'plain video', 'video/mp4')
    assert loaded['title'] == 'Parenting in a Digital Age' and '/go/parenting-in-a-digital-age-video' in loaded['description']   # the counted link
    job = api.publish_own_video(loaded['id'], api.OwnShort(slot='tips', title='A title', description=loaded['description'],
                                visibility='unlisted', made_for_kids=False, synthetic_media=True, confirm=True), None)
    assert job['snapshot']['channel_id'] == TIPS and job['snapshot']['visibility'] == 'unlisted'


def test_bad_uploads_are_refused(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    for body, kind, product in ((kit({'a.mp4': b'1', 'b.mp4': b'2'}), 'application/zip', 'book'),
                                (kit({'notes.txt': b'1'}), 'application/zip', 'book'),
                                (b'not a zip', 'application/zip', 'book'),
                                (b'video', 'image/png', 'book'),
                                (b'video', 'video/mp4', 'missing')):
        with pytest.raises(HTTPException):
            load(body, kind, product)
    monkeypatch.setattr(api, 'MAX_MEDIA', 4)
    with pytest.raises(HTTPException):
        load(kit({'a.mp4': b'far too large'}))
    assert store.jobs() == [] and not list((tmp_path / 'publishing' / 'media').glob('*'))
    with pytest.raises(HTTPException):
        api.publish_own_video('0' * 64, api.OwnShort(title='t', description=LINK, visibility='public',
                              made_for_kids=False, synthetic_media=False, confirm=True), None)
