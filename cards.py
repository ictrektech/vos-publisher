"""Publish reviewed candidates or trusted offline uploads without executing its contents."""
import hashlib
import io
import json
import os
from pathlib import PurePosixPath
import re
import tarfile
import time

import requests
import yaml

from notify import PublishError, label, reason
from publisher import asset_bytes, auth, call, credential, data, github, origin, require

REPO = 'model-card-prod'
SOURCE = 'modelinfer-cards'
LIMIT = 64 << 20


def digest(b):
    return hashlib.sha256(b).hexdigest()


def unpack(blob, outer=False):
    files = {}
    size = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:' if outer else 'r:gz') as t:
        for item in t:
            path = PurePosixPath(item.name)
            require(item.isfile() and not path.is_absolute() and '..' not in path.parts
                    and str(path) == item.name and item.name not in files, 'Invalid member')
            size += item.size
            require(size <= LIMIT and len(files) < 4096, 'Oversized card')
            if outer:
                require(item.name in ('model.tar.gz', 'assets/README.txt'), 'Unexpected outer member')
            else:
                require(item.name in ('manifest.yaml','README.md') or path.parts[0] in ('configs','scripts'),
                        'Unexpected card member')
            files[item.name] = t.extractfile(item).read()
    return files


def inspect_card(offline, filename, expected, *, uploaded=False):
    require(digest(offline) == expected, 'Review digest does not match')
    package = unpack(offline, True)['model.tar.gz']
    files = unpack(package)
    manifest = files['manifest.yaml']
    require(len(manifest) <= 1 << 20, 'Oversized manifest')
    m = yaml.safe_load(manifest)
    key, ver = m['id'], m['version']
    require(re.fullmatch(r'com\.ictrek\.[a-zA-Z0-9._-]+', key) and
            re.fullmatch(r'\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?', ver) and
            (filename == f'model_{key}_{ver}.tar' or (uploaded and filename == f'model_{key}.tar')), 'Invalid release identity')
    require(m['name'] and m['model'] and m['lifecycle'], 'Incomplete manifest')
    for script in m['lifecycle'].values():
        name = script.removeprefix('./')
        require(name.startswith('scripts/') and name in files, 'Missing script')
    entry = {k:m[k] for k in ('name','description','id','version','category','tags','model','images') if k in m}
    require(isinstance(entry['model'], str) and isinstance(entry.get('images', []), list)
            and all(isinstance(entry.get(k, []), list) and
                    all(isinstance(v, str) for v in entry.get(k, [])) for k in ('category', 'tags')),
            'Invalid catalog field types')
    json.dumps(entry, allow_nan=False)
    entry.update(manifest=f'meta/{key}/{ver}/manifest.yaml', package=f'models/{key}/{ver}/model.tar.gz',
                 sha256=digest(package))
    entry['size-bytes'] = len(package)
    return entry, {entry['manifest']:manifest, entry['package']:package, 'offline/'+filename:offline}


def store(headers):
    base = origin() + '/repository/' + REPO + '/'
    if headers is None:
        headers = auth(credential())
    repo = data(call('GET', origin()+'/api/v1/repositories/'+REPO, headers=headers))
    require(repo['name']==REPO and repo['status']=='active' and repo['anonymous_read'] and
            repo['business_type']==repo['write_policy']=='raw', 'Expected active public raw repository')

    def read(path):
        r = requests.get(base+path, timeout=60, allow_redirects=False)
        if r.status_code == 404:
            return None
        require(r.status_code == 200, 'Public download failed')
        return r.content

    def write(path, content, new, prior=None):
        h = dict(headers)
        if new:
            h['If-None-Match'] = '*'
        expected = None if new else prior
        for delay in (0, 5, 15):
            if delay:
                time.sleep(delay)
                stored = read(path)
                if stored == content:
                    return
                require(stored == expected, 'Remote content changed during retry')
            # BytesIO preserves Content-Length and gives each socket write its
            # own timeout. Each retry starts at byte zero.
            print('Uploading', path, len(content), 'bytes', flush=True)
            try:
                r = requests.put(base+path, headers=h, data=io.BytesIO(content), allow_redirects=False,
                                 timeout=(90, 90))
            except (requests.Timeout, requests.ConnectionError):
                # The server may already have committed the object. Read before retrying.
                print('Card PUT interrupted', path, flush=True)
                continue
            if 200 <= r.status_code < 300:
                require(read(path)==content, 'Readback mismatch')
                return
            try:
                code = r.json()['error']['code']
            except (ValueError, KeyError, TypeError):
                code = None
            print('Card PUT', path, r.status_code, 'code', code if isinstance(code, int) else 'unknown', flush=True)
            require(r.status_code in (502, 503, 504), 'Card upload rejected')
        require(read(path)==content, 'Card upload not confirmed')

    return repo, read, write


def publish(entry, files, *, headers=None, source=None):
    repo, read, write = store(headers)
    prior = read('index.yml')
    if prior is None:
        require(repo['object_count']==0 or os.environ.get('ALLOW_INITIAL_INDEX')=='true',
                'Missing index in nonempty repository; check previous upload')
    index = yaml.safe_load(prior) if prior is not None else dict(apiVersion='vos.ictrek.com/v1alpha1',kind='ModelIndex',models=[])
    require(index['kind']=='ModelIndex' and isinstance(index['models'],list),'Invalid catalog')
    matches = [m for m in index['models'] if (m['id'],m['version'])==(entry['id'],entry['version'])]
    require(not matches or (len(matches)==1 and
            {k:v for k,v in matches[0].items() if k != 'x-github-offline'} == entry),
            'Version already published with different content')
    for path, content in files.items():
        stored = read(path)
        if stored is None:
            write(path,content,True)
        else:
            require(stored==content, 'Immutable file conflict')
    if not matches or (source and matches[0].get('x-github-offline') != source):
        if source:
            require(github_tree().get(source['path'], {}).get('sha') == source['sha'],
                    'Source changed during publication')
        if not matches:
            index['models'].append(entry)
        if source:
            (matches or [entry])[0]['x-github-offline'] = source
        require(read('index.yml')==prior,'Catalog changed during upload')
        write('index.yml',yaml.safe_dump(index,allow_unicode=True,sort_keys=False).encode(),prior is None,prior)
    print('Verified public files and index',entry['id'],entry['version'])
    if not matches:
        record('SUCCESS_FILE', f"{entry['id']} · {entry['version']} · 已验证下载和索引")


def record(target, line):
    if os.getenv(target):
        with open(os.environ[target], 'a', encoding='utf-8') as out:
            out.write(line + '\n')


GIT = f'https://api.github.com/repos/ictrektech/{SOURCE}/git'


def github_tree():
    tree = call('GET', GIT+'/trees/main?recursive=1', headers={**github(), 'Cache-Control':'no-cache'}).json()
    require(tree['truncated'] is False, 'Incomplete GitHub tree')
    result = {}
    for item in tree['tree']:
        path = item['path']
        if not path.startswith('offline/') or not path.endswith('.tar'):
            continue
        require(item['mode'] in ('100644', '100755') and item['type']=='blob'
                and re.fullmatch(r'offline/model_com[.]ictrek[.][a-zA-Z0-9._-]+[.]tar', path)
                and re.fullmatch('[a-f0-9]{40}', item['sha']), 'Invalid offline tar path or type')
        result[path] = item
    return result


def download_card(item):
    require(0 < item['size'] <= LIMIT, 'Invalid offline package size')
    blob = call('GET', GIT+'/blobs/'+item['sha'],
                headers={**github(), 'Accept':'application/vnd.github.raw+json'}).content
    require(len(blob)==item['size'] and
            hashlib.sha1(f'blob {len(blob)}\0'.encode()+blob).hexdigest()==item['sha'],
            'GitHub blob mismatch')
    filename = item['path'].split('/')[1]
    entry, files = inspect_card(blob, filename, digest(blob), uploaded=True)
    files[f"offline/model_{entry['id']}_{entry['version']}.tar"] = files.pop(item['path'])
    return entry, files


def identity(entry):
    return entry['id'], entry['version']


def delist(headers, missing, first):
    print('Checking missing sources again after 30 seconds:', len(missing), flush=True)
    time.sleep(30)
    repo, read, write = store(headers)
    prior = read('index.yml')
    index = yaml.safe_load(prior)
    require(index['kind']=='ModelIndex' and isinstance(index['models'], list), 'Invalid catalog')
    # Any concurrent change to the offline tree cancels this decision. The next
    # push runs a fresh reconciliation against the latest main branch.
    if github_tree() != first:
        print('Offline tree changed, canceling removals')
        return
    remove = [m for m in index['models'] if m in missing]
    require(len(remove)==len(missing), 'Catalog changed before delisting')
    index['models'] = [m for m in index['models'] if m not in remove]
    require(read('index.yml')==prior, 'Catalog changed during delisting')
    write('index.yml',yaml.safe_dump(index, allow_unicode=True, sort_keys=False).encode(),False,prior)
    for entry in remove:
        record('REMOVED_FILE', ' · '.join(identity(entry)))
        print('Verified delisting', *identity(entry))


def scan(headers, dry_run):
    tree = github_tree()
    index = yaml.safe_load(call('GET', origin()+'/repository/'+REPO+'/index.yml').content)
    require(index['kind']=='ModelIndex' and isinstance(index['models'], list), 'Invalid catalog')
    managed = [m for m in index['models'] if 'x-github-offline' in m]
    known = {(m['x-github-offline']['path'], m['x-github-offline']['sha']):m for m in managed}
    seen = set()
    failed = pending = 0
    for path, item in tree.items():
        try:
            previous = known.get((path,item['sha']))
            if previous:
                seen.add(identity(previous))
                continue
            entry, files = download_card(item)
            require(identity(entry) not in seen, 'Duplicate model version')
            seen.add(identity(entry))
            pending += 1
            print('Pending', path, flush=True)
            if not dry_run:
                publish(entry, files, headers=headers, source=dict(path=path,sha=item['sha']))
        except Exception as exc:
            failed += 1
            print('Failed', path, reason(exc), flush=True)
            if not dry_run:
                record('FAILURE_FILE', f'{path} · 校验或发布：{reason(exc)}')
    missing = [m for m in managed if identity(m) not in seen]
    print('GitHub offline packages:',len(tree),'pending:',pending,'failed:',failed,'missing:',len(missing))
    if missing and not dry_run:
        try:
            require(not failed, 'Incomplete scan, delisting skipped')
            delist(headers, missing, tree)
        except Exception as exc:
            for m in missing:
                record('REMOVE_FAILURE_FILE', ' · '.join(identity(m))+' · '+reason(exc))
            raise
    require(not failed, 'One or more offline cards failed')


def main():
    if os.environ['MODE'] in ('preview', 'scan'):
        scan(auth(json.loads(os.environ['STORE_PAT'])), os.environ['MODE']=='preview')
        return
    commit, filename, sha = (os.environ[k] for k in ('COMMIT','FILENAME','DIGEST'))
    require(re.fullmatch('[a-f0-9]{40}',commit) and re.fullmatch('[a-f0-9]{64}',sha),'Invalid commit or digest')
    release = call('GET',f'https://api.github.com/repos/ictrektech/{SOURCE}/releases/tags/review-{commit}',headers=github()).json()
    require(release['prerelease'] and not release['draft'] and release['target_commitish']==commit,'Wrong candidate')
    asset, = [a for a in release['assets'] if a['name']==filename]
    entry, files = inspect_card(asset_bytes(SOURCE,asset,LIMIT),filename,sha)
    print('Verified private candidate',entry['id'],entry['version'],sha)
    if os.environ['MODE']=='publish':
        publish(entry,files)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        if os.environ['MODE'] == 'publish':
            record('FAILURE_FILE', f"{label(os.environ['FILENAME'])} · 校验并发布审核包：{reason(exc)}")
        raise SystemExit(reason(exc)) from None
