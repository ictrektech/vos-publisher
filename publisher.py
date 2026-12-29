"""Trusted release metadata only. Never execute code from source repositories."""
import catalog
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from urllib.parse import urlsplit

from pathlib import Path
import requests
import yaml

from notify import Denied, PublishError, report, reason

CONSOLE = 'https://console.ictrek.com/api'
APPS = '/api/v1/repositories/apps-prod/appstore/apps'
CATALOG = json.loads(Path(__file__).with_name('sources.json').read_text())
PUBLISH_PERMISSION = 'asset:content:manage'
RENEW = dt.timedelta(days=7)
UTC = dt.timezone.utc
STORE_BACKOFF = (10, 20, 40, 80, 160, 240)


def require(ok, message):
    if not ok:
        raise PublishError(message)


def origin():
    url = os.environ['VOS_APPSTORE_URL'].rstrip('/')
    u = urlsplit(url)
    require(u.scheme in ('http', 'https') and u.hostname and not u.username
            and not u.password and not u.path and not u.query and not u.fragment,
            'Invalid store origin')
    return url


def call(method, url, **kwargs):
    # Only replay store reads. An uncertain upload must go through deliver's lookup.
    store = os.environ.get('VOS_APPSTORE_URL', '').rstrip('/')
    delays = STORE_BACKOFF if method == 'GET' and store and url.startswith(store + '/') else ()
    for delay in (*delays, None):
        r = requests.request(method, url, allow_redirects=False, timeout=(10, 300), **kwargs)
        if r.status_code not in (502, 503, 504) or delay is None:
            break
        print(f'Store GET HTTP {r.status_code}. Retrying in {delay}s.', flush=True)
        time.sleep(delay)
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
            'name': 'vos-publisher-' + os.environ['GITHUB_RUN_ID'], 'permissions': [PUBLISH_PERMISSION]}))
        require(item.get('permissions') == [PUBLISH_PERMISSION],
                'Console did not grant the requested asset content permission')
        require(item['token'].startswith('vct_') and expiry(item) > dt.datetime.now(UTC) + RENEW,
                'Check Console PAT lifetime policy')
        return {k: item[k] for k in ('token', 'expires_at', 'permissions')}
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
    if (current and current.get('permissions') == [PUBLISH_PERMISSION]
            and expiry(current) > dt.datetime.now(UTC) + RENEW):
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


def github():
    key = os.environ.get('SOURCE_READER')
    return {'Authorization': 'Bearer ' + key} if key else {}


def asset_bytes(repo, asset, limit):
    require(0 < asset['size'] <= limit, 'Unexpected release asset size')
    path = f'https://api.github.com/repos/ictrektech/{repo}/releases/assets/'
    r = requests.get(path + str(int(asset['id'])), timeout=120,
                     headers={**github(), 'Accept': 'application/octet-stream'})
    body = r.content
    require(r.status_code == 200 and len(body) == asset['size']
            and 'sha256:' + hashlib.sha256(body).hexdigest() == asset['digest'],
            'GitHub digest mismatch')
    return body


def package(repo, version, expected=None):
    app = CATALOG[repo]
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?', version),
            'Invalid version')
    base = 'https://api.github.com/repos/ictrektech/' + repo + '/releases'
    rel = call('GET', base + '/tags/v' + version, headers=github()).json()
    require(rel['tag_name'] == 'v' + version and not rel['draft'] and not rel['prerelease'],
            'Expected a published stable release')
    asset, = [x for x in rel['assets'] if x['name'].endswith('.tar')]
    if expected is not None:
        require(asset['digest'] == expected, 'Source package changed after request')
    body = asset_bytes(repo, asset, 64 * 1024 * 1024)
    with tarfile.open(fileobj=io.BytesIO(body), mode='r:') as tar:
        require(len(tar.getmembers()) == 1, 'Unexpected outer archive')
        inner = regular(tar, 'app.tar.gz', len(body))
    with tarfile.open(fileobj=io.BytesIO(inner), mode='r:gz') as tar:
        manifest = yaml.safe_load(regular(tar, 'manifest.yml', 1024 * 1024))
    actual = str(manifest['version'])
    require(manifest['id'] == app and valid_version(repo, version, actual, asset['name']), 'Wrong package')
    print('Verified GitHub asset', repo, version, asset['digest'])
    return body, inner, actual


def valid_version(repo, version, actual, filename):
    return actual == version or (repo in ('immich','map-tiles')
        and re.fullmatch(re.escape(version)+r'-[0-9]{8}[.][0-9]+[.][a-f0-9]{7,40}', actual)
        and filename.endswith(('_'+actual+'.tar','_'+actual+'_pull.tar')))


def verify(item, app, version, inner, *, catalog_sync=False):
    detail = data(call('GET', origin() + APPS + '/' + app + '/' + version, headers=auth(item)))
    require(detail['id'] == app, 'Unexpected store app ID')
    matches = [x for x in detail['releases'] if x['version'] == version]
    channel = 'stable'
    if catalog_sync and {x['channel'] for x in matches} == {'rolling'}:
        channel = 'rolling'
    if not any(x['channel'] == channel for x in matches):
        channels = {x.get('channel') for x in matches}
        print('Exact version records', app, len(matches), 'of', len(detail['releases']),
              'channels', sorted(c for c in channels if isinstance(c, str)
                                 and re.fullmatch(r'[a-zA-Z0-9._-]{1,32}', c)))
        require(False, 'Stable release missing')
    download = call('GET', origin() + f'/repository/apps-prod/apps/{app}/{version}/app.tar.gz')
    require(download.content == inner, 'Downloaded package mismatch')
    print('Verified', channel, 'release and downloaded bytes', app, version)
    return channel


def requested(repo, rel):
    markers = [a for a in rel['assets'] if a['name']=='vos-publish.json']
    if not markers or rel['draft'] or rel['prerelease']:
        return None
    marker, = markers
    require(marker['uploader']['login']=='github-actions[bot]', 'Untrusted request')
    package_asset, = [a for a in rel['assets'] if a['name'].endswith('.tar')]
    tag = rel['tag_name']
    require(re.fullmatch(r'v[0-9]+[.][0-9]+[.][0-9]+(?:-[a-zA-Z0-9.-]+)?', tag),
            'Invalid request version')
    ticket = json.loads(asset_bytes(repo, marker, 4096))
    require(ticket == dict(repository='ictrektech/'+repo, tag=tag, app_id=CATALOG[repo],
                           digest=package_asset['digest']), 'Invalid source request')
    return tag[1:], ticket['digest']


def new_build(rel):
    # A newly attached request on an old release is not a new build.
    cutoff = '2026-12-23T14:29:04Z'
    return (str(rel.get('published_at') or '') > cutoff and
            any(a['name'].endswith('.tar') and a.get('created_at', '') > cutoff
                for a in rel['assets']))


def pending(repo, item, context):
    context.update(version='', stage='读取 GitHub Release', notify=False)
    path = f'https://api.github.com/repos/ictrektech/{repo}/releases?per_page=30'
    releases = call('GET', path, headers=github()).json()
    for rel in sorted(releases, key=lambda x:x['published_at'] or ''):
        if rel['draft'] or not any(a['name']=='vos-publish.json' for a in rel['assets']):
            continue
        stamp = max(a['created_at'] for a in rel['assets'] if a['name']=='vos-publish.json')
        if dt.datetime.fromisoformat(stamp.replace('Z','+00:00')) < dt.datetime.now(UTC)-dt.timedelta(days=2):
            continue
        context.update(notify=new_build(rel), version=rel['tag_name'].removeprefix('v'), stage='校验上架请求')
        match = requested(repo, rel)
        if not match:
            continue
        version, digest = match
        tag_version = version
        if repo in ('immich','map-tiles'):
            version = package(repo, version, digest)[2]
        context.update(version=version, stage="查询商店版本")
        url = origin()+APPS+'/'+CATALOG[repo]+'/'+version
        reply = call('GET',url,headers=auth(item)).json()
        if reply['code'] == 20407:
            run('publish',repo,tag_version,item,digest,context)
        else:
            require(reply['code']==0, 'API rejected request, code %d' % int(reply['code']))
            require(reply['data']['id']==CATALOG[repo] and
                    any(x['version']==version and x['channel']=='stable'
                        for x in reply['data']['releases']), 'Unexpected release state')
            print('Already stable', repo, version)


def update_catalog(repo, tag, actual, digest):
    if not os.environ.get('CATALOG_TOKEN'):
        return
    latest = call('GET', f'https://api.github.com/repos/ictrektech/{repo}/releases/latest',
                  headers=github()).json()
    if latest['tag_name'] != 'v' + tag:
        print('Historical verification, leaving catalog unchanged', repo, tag)
        return
    app = CATALOG[repo]
    row = catalog.record(app, repo, latest, actual)
    require(row['assets'][0]['digest'] == digest, 'Latest package changed during verification')
    catalog.publish({app: row})


def deliver(repo, version, context):
    """Handle one bot request. Never infer absence from a failed lookup."""
    require(repo in CATALOG, 'Unregistered source')
    require(re.fullmatch(r'[0-9]+[.][0-9]+[.][0-9]+(?:-[a-zA-Z0-9.-]+)?', version),
            'Invalid version')
    context.update(stage='校验上架请求', version=version)
    rel = call('GET', f'https://api.github.com/repos/ictrektech/{repo}/releases/tags/v{version}',
               headers=github()).json()
    require(rel['tag_name']=='v'+version, 'Wrong release tag')
    context.update(notify=new_build(rel))
    ticket = requested(repo, rel)
    require(ticket and ticket[0]==version, 'Missing publication request')
    context.update(stage='校验 GitHub 安装包')
    body, inner, actual = package(repo, version, ticket[1])
    app = CATALOG[repo]
    context.update(version=actual, stage='校验商店发布凭证')
    item = credential()
    attempted = False
    for attempt in range(4):
        context.update(stage='查询商店版本')
        reply = call('GET', origin()+APPS+'/'+app+'/'+actual, headers=auth(item)).json()
        if reply['code'] == 0:
            break
        require(reply['code']==20407, 'API rejected request, code %d' % int(reply['code']))
        require(attempt < 3, 'Upload not confirmed after retries')
        context.update(stage='上传 stable 安装包')
        attempted = True
        try:
            upload(item, app, actual, body)
            break
        except (requests.Timeout, requests.ConnectionError, PublishError) as exc:
            if isinstance(exc, PublishError) and str(exc) not in ('HTTP 502','HTTP 503','HTTP 504'):
                raise
            print('Transient upload failure. Checking the exact store version before retry.')
            time.sleep(STORE_BACKOFF[attempt])
    context.update(stage='核对 stable 记录和回下载内容')
    verify(item, app, actual, inner)
    context.update(stage='更新公开版本目录')
    update_catalog(repo, version, actual, ticket[1])
    if attempted and context.get('notify'):
        record_success(repo, actual)


def upload(item, app, version, body):
    result = data(call('POST', origin() + APPS, headers=auth(item),
                       files={'package': ('package.tar', body, 'application/octet-stream')},
                       data={'channel': 'stable', 'force': 'false'}))
    require((result['app_id'], result['version'], result['channel'], result['status'])
            == (app, version, 'stable', 'published'), 'Unexpected upload response')


def record_success(repo, version):
    if os.getenv('SUCCESS_FILE'):
        with open(os.environ['SUCCESS_FILE'], 'a', encoding='utf-8') as output:
            output.write(f'{repo} · {version} · stable 回下载验证通过\n')


def run(mode, repo, version, item=None, expected=None, context=None):
    if context is None:
        context = {}
    if mode == 'deliver':
        return deliver(repo, version, context)
    if mode == 'scan':
        context.update(stage="校验商店发布凭证")
        item = credential()
        failed = []
        for name in CATALOG:
            try:
                pending(name, item, context)
            except Exception as exc:
                if context.get('notify'):
                    report(name, context['version'], context['stage'], exc)
                else:
                    print('Scan failed', name, context['stage'], reason(exc))
                failed.append(name)
        require(not failed, 'Check failed sources: '+','.join(failed))
        return
    if mode in ('store-audit', 'catalog-sync'):
        records = {}
        item = credential()
        failed = []
        for name in CATALOG:
            try:
                rel = call('GET',f'https://api.github.com/repos/ictrektech/{name}/releases/latest',
                           headers=github()).json()
                tag = rel['tag_name'][1:]
                print('Checking latest', name, tag, flush=True)
                asset, = [a for a in rel['assets'] if a['name'].endswith('.tar')]
                _, inner, actual = package(name, tag, asset['digest'])
                channel = verify(item, CATALOG[name], actual, inner, catalog_sync=mode == 'catalog-sync')
                row = catalog.record(CATALOG[name], name, rel, actual)
                row['channel'] = channel
                records[CATALOG[name]] = row
            except Exception as exc:
                print('Store check failed', name, reason(exc), flush=True)
                failed.append(name)
        if os.environ.get('CATALOG_TOKEN'):
            catalog.publish(records)
        require(not failed, 'Unverified releases: '+','.join(failed))
        return
    if mode == 'audit':
        failed = []
        for name in CATALOG:
            try:
                rel = call('GET',f'https://api.github.com/repos/ictrektech/{name}/releases/latest',
                           headers=github()).json()
                package(name,rel['tag_name'][1:])
            except Exception as exc:
                print('Asset check failed', name, type(exc).__name__)
                failed.append(name)
        require(not failed, 'Check failed assets: '+','.join(failed))
        return
    if mode == 'renew':
        credential()
        return
    require(mode in ('check', 'verify', 'publish', 'retire'), 'Unknown operation')
    if mode == 'retire':
        require(repo == 'v-octop' and os.environ.get('CONFIRM_RETIRE') == 'com.ictrek.v-agent'
                and os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch',
                'Manual confirmation and v-octop acceptance required')
    context.update(stage='校验 GitHub 安装包', version=version)
    tag = version
    body, inner, version = package(repo, version, expected)
    if mode == 'check':
        return
    context.update(stage='校验商店发布凭证', version=version)
    item = item or credential()
    app = CATALOG[repo]
    if mode == 'publish':
        context.update(stage='上传 stable 安装包')
        upload(item, app, version, body)
    context.update(stage='核对 stable 记录和回下载内容')
    verify(item, app, version, inner)
    if mode in ('verify', 'publish'):
        update_catalog(repo, tag, version, 'sha256:' + hashlib.sha256(body).hexdigest())
    if mode == 'publish' and context.get('notify'):
        record_success(repo, version)
    if mode == 'retire':
        legacy = origin() + APPS + '/com.ictrek.v-agent'
        require(call('DELETE', legacy+'?all=true', headers=auth(item)).json()['code'] in (0,20407),
                'Legacy retirement failed')
        require(call('GET', legacy, headers=auth(item)).json()['code']==20407,
                'Legacy entry still present')


if __name__ == '__main__':
    mode = os.environ['MODE']
    repo = os.environ.get('SOURCE', '')
    version = os.environ.get('VERSION', '')
    context = dict(stage='读取 VAI 应用清单')
    try:
        if os.environ.get('DISCOVER') == 'true':
            from discover import extend
            extend(CATALOG)
        run(mode, repo, version, context=context)
    except Exception as exc:
        if mode == 'deliver' and context.get('notify'):
            report(repo, context['version'], context['stage'], exc)
        sys.exit(reason(exc))
