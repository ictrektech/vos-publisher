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
    seen = set()
    size = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:' if outer else 'r:gz') as t:
        for item in t:
            path = PurePosixPath(item.name)
            require(path.parts and not path.is_absolute() and '..' not in path.parts
                    and str(path) == item.name and item.name not in seen, 'Invalid member')
            seen.add(item.name)
            size += item.size
            require(size <= LIMIT and len(seen) <= 4096, 'Oversized card')
            if item.isdir():
                allowed = (item.name in ('assets', 'assets/amd64', 'assets/arm64') if outer
                           else path.parts[0] in ('configs','scripts'))
                require(allowed and item.size == 0, 'Unexpected card directory')
                continue
            require(item.isfile(), 'Invalid member')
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


class VersionConflict(PublishError):
    """An existing immutable release has different files."""


def reconcile_existing(existing, entry, files, read):
    # Tar timestamps, explicit directories and compression can differ between
    # the shell packager and the review workflow. Keep the published bytes.
    package = entry['package']
    stored = read(package)
    require(stored and digest(stored)==existing['sha256'], 'Published package checksum mismatch')
    if unpack(stored) != unpack(files[package]):
        raise VersionConflict('Published version differs; bump the card version')
    entry.update(sha256=digest(stored))
    entry['size-bytes'] = len(stored)
    files[package] = stored
    offline = canonical(entry)
    original = read(offline)
    if original is not None:
        require(unpack(original, True)['model.tar.gz']==stored, 'Inconsistent published offline package')
        files[offline] = original


def publish(entry, files, *, headers=None, source=None, raw=None):
    repo, read, write = store(headers)
    prior = read('index.yml')
    if prior is None:
        require(repo['object_count']==0 or os.environ.get('ALLOW_INITIAL_INDEX')=='true',
                'Missing index in nonempty repository; check previous upload')
    index = yaml.safe_load(prior) if prior is not None else dict(apiVersion='vos.ictrek.com/v1alpha1',kind='ModelIndex',models=[])
    require(index['kind']=='ModelIndex' and isinstance(index['models'],list),'Invalid catalog')
    matches = [m for m in index['models'] if (m['id'],m['version'])==(entry['id'],entry['version'])]
    if source and len(matches)==1:
        reconcile_existing(matches[0],entry,files,read)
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
        if raw:
            meta = data(call('GET', origin()+'/api/v1/repositories/'+REPO+'/objects/meta',
                             headers=headers, params={'key':raw['key']}))
            require(meta.get('sha256') == raw['sha256'], 'Offline upload changed during publication')
        if not matches:
            index['models'].append(entry)
            hold = index.get('x-offline-hold', {}).pop(entry['package'], None)
            if hold and raw and hold.get('github'):
                entry['x-github-offline'] = hold['github']
            if not index.get('x-offline-hold'):
                index.pop('x-offline-hold', None)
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


def canonical(entry):
    return f"offline/model_{entry['id']}_{entry['version']}.tar"


def reconcile_missing(headers, missing, stale, first, *, raw=False):
    if not missing and not stale:
        return
    try:
        delist(headers, missing, stale, first, raw=raw)
    except Exception as exc:
        for m in missing:
            record('REMOVE_FAILURE_FILE', ' · '.join(identity(m))+' · '+reason(exc))
        raise


def delist(headers, missing, stale, first, *, raw):
    print('Checking missing sources again after 30 seconds:', len(missing), flush=True)
    time.sleep(30)
    repo, read, write = store(headers)
    prior = read('index.yml')
    index = yaml.safe_load(prior)
    require(index['kind']=='ModelIndex' and isinstance(index['models'], list), 'Invalid catalog')
    second = raw_tree(headers) if raw else github_tree()
    if second != first:
        print('Offline tree changed, canceling removals')
        return
    if raw:
        # A stale directory response alone must never withdraw a live package.
        for m in missing:
            for key in (canonical(m), f"offline/model_{m['id']}.tar"):
                if key not in second:
                    r = requests.head(origin()+'/repository/'+REPO+'/'+key,
                                      timeout=30, allow_redirects=False)
                    require(r.status_code==404, 'Missing package not confirmed by direct lookup')
    remove = [m for m in index['models'] if m in missing]
    require(len(remove)==len(missing), 'Catalog changed before delisting')
    index['models'] = [m for m in index['models'] if m not in remove]
    # Store the other source in the same write so it cannot undo a removal.
    holds = index.setdefault('x-offline-hold', {})
    for package in stale:
        holds.pop(package, None)
    for m in remove:
        if not raw:
            holds[m['package']] = {'raw':canonical(m)}
        elif m.get('x-github-offline'):
            holds[m['package']] = {'github':m['x-github-offline']}
    if not holds:
        del index['x-offline-hold']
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
    blocked = {k:v['github'] for k,v in index.get('x-offline-hold',{}).items() if 'github' in v}
    stale = [k for k,v in blocked.items() if v['path'] not in tree]
    seen = set()
    failed = pending = conflicts = 0
    for path, item in tree.items():
        try:
            if dict(path=path,sha=item['sha']) in blocked.values():
                continue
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
        except VersionConflict as exc:
            # This identity is present. It must neither replace nor withdraw
            # the published version, nor block unrelated removals.
            conflicts += 1
            print('::warning::'+path+' '+reason(exc))
            record('FAILURE_FILE', f'{path} · 同版本内容冲突，请升级卡片版本')
        except Exception as exc:
            failed += 1
            print('Failed', path, reason(exc), flush=True)
            if not dry_run:
                record('FAILURE_FILE', f'{path} · 校验或发布：{reason(exc)}')
    missing = [m for m in managed if identity(m) not in seen]
    print('GitHub offline packages:',len(tree),'pending:',pending,'failed:',failed,'conflicts:',conflicts,'missing:',len(missing))
    if not dry_run and not failed:
        reconcile_missing(headers, missing, stale, tree)
    require(not failed, 'One or more offline cards failed')


def offline_objects(headers):
    page = 1
    keys = set()
    total = None
    while True:
        listing = data(call('GET', origin()+'/api/v1/repositories/'+REPO+'/objects',
                            headers=headers, params={'prefix':'offline/', 'page_num':page, 'page_size':100}))
        require(listing['page_num'] == page, 'Wrong listing page')
        if total is None:
            total = listing['total']
        require(total == listing['total'], 'Listing changed during pagination')
        for obj in listing['data']:
            require(obj['key'] not in keys, 'Duplicate object in listing')
            keys.add(obj['key'])
            if obj['kind'] == 'file' and re.fullmatch(r'offline/model_com[.]ictrek[.][a-zA-Z0-9._-]+[.]tar', obj['key']):
                yield obj
        if page >= listing['pages']:
            require(len(keys)==total, 'Incomplete object listing')
            return
        page += 1


def raw_tree(headers):
    return {obj['key']:obj for obj in offline_objects(headers)}


def raw_scan(headers, dry_run):
    base = origin()+'/repository/'+REPO+'/'
    index = yaml.safe_load(call('GET', base+'index.yml').content)
    require(index['kind']=='ModelIndex' and isinstance(index['models'], list), 'Invalid catalog')
    known = {canonical(m):m for m in index['models']}
    blocked = {k:v['raw'] for k,v in index.get('x-offline-hold',{}).items() if 'raw' in v}
    tree = raw_tree(headers)
    stale = [k for k,v in blocked.items() if v not in tree]
    seen = set(tree)
    total = pending = failed = 0
    for obj in tree.values():
        key = obj['key']
        total += 1
        if key in known or key in blocked.values():
            continue
        stage = '下载和校验离线包'
        try:
            require(0 < obj['size_bytes'] <= LIMIT and obj.get('sha256'), 'Invalid size or missing SHA-256')
            with requests.get(base+key, stream=True, timeout=60, allow_redirects=False) as response:
                require(response.status_code == 200, 'Offline download failed')
                blob = response.raw.read(obj['size_bytes']+1)
            require(len(blob) == obj['size_bytes'], 'Offline size mismatch')
            entry, files = inspect_card(blob, key.split('/')[1], obj['sha256'], uploaded=True)
            stage = '校验版本并更新模型广场'
            del files[key]
            name = canonical(entry)
            seen.add(name)
            if entry['package'] in blocked:
                continue
            if name in known:
                require({k:v for k,v in known[name].items() if k != 'x-github-offline'} == entry, 'Version already published with different content')
                continue
            pending += 1
            print('Pending', key, obj['sha256'], flush=True)
            if not dry_run:
                publish(entry, files, headers=headers, raw=obj)
                known[name] = entry
        except Exception as exc:
            failed += 1
            print('Failed', key, reason(exc), flush=True)
            if not dry_run:
                record('FAILURE_FILE', f'{key} · {stage}：{reason(exc)}')
    missing = [m for m in index['models'] if canonical(m) not in seen]
    print('Offline packages:', total, 'pending:', pending, 'failed:', failed, 'missing:', len(missing))
    if not dry_run and not failed:
        reconcile_missing(headers, missing, stale, tree, raw=True)
    require(not failed, 'One or more offline cards failed')


def main():
    if os.environ['MODE'] in ('raw-preview','raw-scan'):
        raw_scan(auth(json.loads(os.environ['STORE_PAT'])), os.environ['MODE']=='raw-preview')
        return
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
