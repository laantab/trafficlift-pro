"""Owner Studio TikTok Login Kit and creator-reviewed inbox uploads."""
import os
import secrets
import time
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from backend import publishing_store as store
from backend.photo_video_api import storage, video_guard

router = APIRouter(prefix='/api/v1/tiktok')
API = 'https://open.tiktokapis.com/v2'
CALLBACK = 'https://trafficlift-pro.onrender.com/api/v1/tiktok/callback'
SCOPES = {'video.upload', 'user.info.basic'}


def call(method, url, **kwargs):
    try:
        response = requests.request(method, url, timeout=60, allow_redirects=False, **kwargs)
        response.raise_for_status()
        return response
    except requests.RequestException:
        raise HTTPException(502, 'TikTok could not confirm this request. Check the account before retrying.') from None


def credentials():
    key = os.getenv('TIKTOK_CLIENT_KEY', '').strip()
    secret = os.getenv('TIKTOK_CLIENT_SECRET', '').strip()
    if not key or not secret:
        raise HTTPException(503, 'TikTok setup is pending. Configure the sandbox client key and secret on the server.')
    return key, secret


@router.get('/connect')
def connect(request: Request):
    video_guard(request)
    key, _ = credentials()
    state = secrets.token_urlsafe(32)
    query = urlencode(dict(client_key=key, scope=','.join(sorted(SCOPES)), state=state,
                           response_type='code', redirect_uri=CALLBACK))
    result = RedirectResponse('https://www.tiktok.com/v2/auth/authorize/?' + query)
    result.set_cookie('tiktok_state', state, max_age=600, secure=True, httponly=True,
                      samesite='lax', path='/api/v1/tiktok/callback')
    return result


@router.get('/callback')
def callback(request: Request, state: str = '', code: str = ''):
    cookie = request.cookies.get('tiktok_state')
    if not cookie or not secrets.compare_digest(cookie, state) or not code:
        raise HTTPException(400, 'Connection expired or cancelled. Open Connect TikTok again.')
    key, secret = credentials()
    grant = call('POST', API + '/oauth/token/', data=dict(client_key=key, client_secret=secret,
                 grant_type='authorization_code', code=code, redirect_uri=CALLBACK)).json()
    if not grant.get('access_token'):
        if grant.get('error') == 'invalid_client':
            reference = str(grant.get('log_id', ''))
            detail = 'TikTok rejected the sandbox app credentials.'
            if reference.isascii() and reference.isalnum() and len(reference) <= 80:
                detail += ' TikTok support reference: ' + reference
            raise HTTPException(409, detail)
        raise HTTPException(409, 'TikTok did not issue an access token. Start a fresh TikTok connection.')
    granted = set((grant.get('scope') or '').replace(',', ' ').split())
    missing = SCOPES - granted
    if missing:
        raise HTTPException(409, 'TikTok did not grant: ' + ', '.join(sorted(missing)))
    headers = {'Authorization': 'Bearer ' + grant['access_token']}
    profile = call('GET', API + '/user/info/', headers=headers,
                   params={'fields': 'open_id,display_name'}).json().get('data', {}).get('user', {})
    if not profile.get('open_id') or profile['open_id'] != grant.get('open_id'):
        raise HTTPException(409, 'TikTok could not identify this account.')
    store.put('tiktok', 'connection', saved(grant, profile))
    result = PlainTextResponse('TikTok connected. Return to the TrafficLift tab and click Check TikTok account.')
    result.delete_cookie('tiktok_state', path='/api/v1/tiktok/callback')
    return result


def saved(grant, profile):
    now = time.time()
    return dict(token=grant['access_token'], profile=profile,
                expires=now + int(grant.get('expires_in') or 0),
                refresh=grant.get('refresh_token', ''),
                refresh_expires=now + int(grant.get('refresh_expires_in') or 0))


def refreshed(grant):
    """Renew the day-long access token with the year-long refresh token."""
    if not grant.get('refresh') or grant.get('refresh_expires', 0) <= time.time():
        return None
    key, secret = credentials()
    try:
        fresh = requests.post(API + '/oauth/token/', timeout=60, allow_redirects=False, data=dict(
            client_key=key, client_secret=secret, grant_type='refresh_token',
            refresh_token=grant['refresh'])).json()
    except (requests.RequestException, ValueError):
        return None
    if not fresh.get('access_token'):
        return None
    renewed = saved(fresh, grant['profile'])
    store.put('tiktok', 'connection', renewed)
    return renewed


def connected():
    grant = store.get('tiktok', 'connection')
    if grant and grant['expires'] <= time.time() + 300:
        grant = refreshed(grant)
    if not grant:
        raise HTTPException(409, 'Click Connect TikTok to authorize the account.')
    return grant


@router.get('/account')
def account(request: Request):
    video_guard(request)
    return connected()['profile']


@router.post('/draft/{identifier}')
def draft(identifier: str, request: Request, account: str):
    video_guard(request)
    if request.headers.get('origin', '').rstrip('/') != str(request.base_url).rstrip('/'):
        raise HTTPException(403, 'Open this video in TrafficLift.')
    grant = connected()
    if account != grant['profile']['open_id']:
        raise HTTPException(409, 'The TikTok account changed. Check the account again.')
    media = store.get('media', identifier)
    if not media or not media['product']['id'].startswith('owner-'):
        raise HTTPException(404, 'Load the video again.')
    path = storage() / 'publishing' / 'media' / (media['media_hash'] + '.mp4')
    size = path.stat().st_size
    chunk = min(size, 10 * 1024 * 1024)
    count = size // chunk
    key = account + ':' + media['media_hash']
    pending = {'message': 'Upload already started. Check the TikTok inbox before any retry.'}
    with store.database() as db:
        added = db.execute('INSERT OR IGNORE INTO records VALUES(?,?,?)',
                           ('tiktok-draft', key, store.seal(pending))).rowcount
    if not added:
        return store.get('tiktok-draft', key)
    headers = {'Authorization': 'Bearer ' + grant['token']}
    result = call('POST', API + '/post/publish/inbox/video/init/', headers=headers,
                  json={'source_info': dict(source='FILE_UPLOAD', video_size=size,
                        chunk_size=chunk, total_chunk_count=count)}).json()
    if result.get('error', {}).get('code') != 'ok':
        store.pop('tiktok-draft', key)
        raise HTTPException(409, 'TikTok declined to start the draft upload. Check the account permissions.')
    data = result['data']
    pending['publish_id'] = data['publish_id']
    store.put('tiktok-draft', key, pending)
    with path.open('rb') as stream:
        for index in range(count):
            start = stream.tell()
            payload = stream.read(size - start if index == count - 1 else chunk)
            call('PUT', data['upload_url'], headers={'Content-Type': 'video/mp4',
                 'Content-Range': f'bytes {start}-{stream.tell()-1}/{size}'}, data=payload)
    pending['message'] = 'Video transferred. Open the TikTok inbox to review the upload.'
    store.put('tiktok-draft', key, pending)
    return pending
