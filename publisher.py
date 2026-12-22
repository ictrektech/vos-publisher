"""Trusted release metadata only. Never execute code from source repositories."""
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit

import requests
import yaml

CONSOLE = 'https://console.ictrek.com/api'
APPS = '/api/v1/repositories/apps-prod/appstore/apps'
CATALOG = {'V-Scheduler': 'com.ictrek.v-scheduler'}
RENEW = dt.timedelta(days=7)
UTC = dt.timezone.utc


class Denied(Exception):
    pass


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def origin():
    url = os.environ['VOS_APPSTORE_URL'].rstrip('/')
    u = urlsplit(url)
    require(u.scheme in ('http', 'https') and u.hostname and not u.username
            and not u.password and not u.path and not u.query and not u.fragment,
            'Invalid store origin')
    return url


def call(method, url, **kwargs):
    r = requests.request(method, url, allow_redirects=False, timeout=(10, 300), **kwargs)
    if r.status_code == 401:
        raise Denied()
    require(200 <= r.status_code < 300, f'HTTP {r.status_code}')
    return r


def data(r):
    j = r.json()
    require(j['code'] == 0, 'API rejected request, code %d' % int(j['code']))
    return j['data']


def expiry(item):
    return dt.datetime.fromisoformat(item['expires_at'].replace('Z', '+00:00'))


def issue():
    jwt = data(call('POST', CONSOLE + '/auth/login', json={
        'username': os.environ['VOS_CONSOLE_USERNAME'],
        'password': os.environ['VOS_CONSOLE_PASSWORD']}))['token']
    headers = {'Authorization': 'Bearer ' + jwt}
    try:
        item = data(call('POST', CONSOLE + '/tokens', headers=headers, json={
            'name': 'vos-publisher-' + os.environ['GITHUB_RUN_ID'], 'permissions': []}))
        require(item['token'].startswith('vct_') and expiry(item) > dt.datetime.now(UTC) + RENEW,
                'Check Console PAT lifetime policy')
        return {k: item[k] for k in ('token', 'expires_at')}
    finally:
        call('POST', CONSOLE + '/auth/logout', headers=headers)


def auth(item):
    return {'Authorization': 'Bearer ' + item['token']}


def probe(item):
    # Management reads require authentication. Do not infer auth from public downloads.
    detail = data(call('GET', origin() + APPS + '/com.ictrek.v-scheduler',
                       headers=auth(item)))
    require(detail['id'] == CATALOG['V-Scheduler'], 'Unexpected store response')


def save(item):
    # A single encrypted value keeps expiry and credential consistent across runs.
    subprocess.run(['gh', 'secret', 'set', 'STORE_PAT', '--env', 'vos-appstore',
                    '--repo', 'ictrektech/vos-publisher'],
                   env={'PATH': os.environ['PATH'], 'GH_TOKEN': os.environ['WRITER']},
                   input=json.dumps(item).encode(), check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def credential():
    current = json.loads(os.environ.get('STORE_PAT') or 'null')
    if current and expiry(current) > dt.datetime.now(UTC) + RENEW:
        try:
            probe(current)
            print('Using stored PAT')
            return current
        except Denied:
            print('Stored PAT rejected')
    require(os.environ.get('WRITER'), 'No environment secret writer')
    candidate = issue()
    probe(candidate)
    save(candidate)
    print('Saved verified PAT, expires', expiry(candidate).date())
    return candidate


def regular(tar, name, limit):
    hits = [f for f in tar if f.name.removeprefix('./') == name]
    require(len(hits) == 1 and hits[0].isfile() and 0 < hits[0].size <= limit,
            'Invalid archive entry')
    return tar.extractfile(hits[0]).read()


def package(repo, version):
    app = CATALOG[repo]
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?', version),
            'Invalid version')
    base = 'https://api.github.com/repos/ictrektech/' + repo + '/releases'
    headers = {}
    if os.getenv('SOURCE_READER'):
        headers['Authorization'] = 'Bearer ' + os.environ['SOURCE_READER']
    rel = call('GET', base + '/tags/v' + version, headers=headers).json()
    require(rel['tag_name'] == 'v' + version and not rel['draft'] and not rel['prerelease'],
            'Expected a published stable release')
    asset, = [x for x in rel['assets'] if x['name'].endswith('.tar')]
    require(0 < asset['size'] <= 64 * 1024 * 1024, 'Unexpected pull package size')
    r = requests.get(base + '/assets/' + str(int(asset['id'])), timeout=120,
                     headers={**headers, 'Accept': 'application/octet-stream'})
    body = r.content
    require(r.status_code == 200 and len(body) == asset['size']
            and 'sha256:' + hashlib.sha256(body).hexdigest() == asset['digest'],
            'GitHub digest mismatch')
    with tarfile.open(fileobj=io.BytesIO(body), mode='r:') as tar:
        require(len(tar.getmembers()) == 1, 'Unexpected outer archive')
        inner = regular(tar, 'app.tar.gz', len(body))
    with tarfile.open(fileobj=io.BytesIO(inner), mode='r:gz') as tar:
        manifest = yaml.safe_load(regular(tar, 'manifest.yml', 1024 * 1024))
    require(manifest['id'] == app and str(manifest['version']) == version, 'Wrong package')
    print('Verified GitHub asset', repo, version, asset['digest'])
    return body, inner


def verify(item, app, version, inner):
    detail = data(call('GET', origin() + APPS + '/' + app + '/' + version, headers=auth(item)))
    require(detail['id'] == app and any(x['version'] == version and x['channel'] == 'stable'
            for x in detail['releases']), 'Stable release missing')
    download = call('GET', origin() + f'/repository/apps-prod/apps/{app}/{version}/app.tar.gz')
    require(download.content == inner, 'Downloaded package mismatch')
    print('Verified stable release and downloaded bytes', app, version)


def run(mode, repo, version):
    if mode == 'renew':
        credential()
        return
    require(mode in ('check', 'verify', 'publish'), 'Unknown operation')
    body, inner = package(repo, version)
    if mode == 'check':
        return
    item = credential()
    app = CATALOG[repo]
    if mode == 'publish':
        result = data(call('POST', origin() + APPS, headers=auth(item),
                           files={'package': ('package.tar', body, 'application/octet-stream')},
                           data={'channel': 'stable', 'force': 'false'}))
        require((result['app_id'], result['version'], result['channel'], result['status'])
                == (app, version, 'stable', 'published'), 'Unexpected upload response')
    verify(item, app, version, inner)


if __name__ == '__main__':
    try:
        run(os.environ['MODE'], os.environ.get('SOURCE', ''), os.environ.get('VERSION', ''))
    except Exception as exc:
        # Do not print URLs, headers, API response bodies or credential-bearing exceptions.
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Publisher stopped: ' + type(exc).__name__)
