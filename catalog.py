"""Publish only verified release metadata on a separate, data-only branch."""
import json
import os
import re
import time
import requests

BASE = 'https://api.github.com/repos/ictrektech/vos-publisher/git'


def api(method, path, **fields):
    for delay in (1, 3, None):
        try:
            response = requests.request(method, BASE + path, json=fields or None,
                headers={'Authorization': 'Bearer ' + os.environ['CATALOG_TOKEN']},
                timeout=30, allow_redirects=False)
            if response.status_code < 500 or delay is None:
                response.raise_for_status()
                return response.json()
        except (requests.ConnectionError, requests.Timeout):
            if delay is None:
                raise
        time.sleep(delay)


def record(app, repo, release, actual):
    asset, = [a for a in release['assets'] if a['name'].endswith('.tar')]
    if (not re.fullmatch(r'com\.ictrek\.[a-z0-9.-]+', app) or release['draft']
            or release['prerelease'] or not release['published_at']
            or asset['state'] != 'uploaded' or asset['size'] <= 0):
        raise ValueError('Invalid catalog release')
    return dict(id=app, repository='ictrektech/' + repo, version=actual, channel='stable',
                tag_name=release['tag_name'], published_at=release['published_at'],
                assets=[{k: asset[k] for k in ('name', 'size', 'state', 'digest')}])


def publish(records):
    if not records:
        return
    head = api('GET', '/ref/heads/catalog')['object']['sha']
    tree = api('GET', '/commits/' + head)['tree']['sha']
    entries = [dict(path='versions/' + app + '.json', mode='100644', type='blob',
                    content=json.dumps(row, indent=2, sort_keys=True) + '\n')
               for app, row in records.items()]
    updated = api('POST', '/trees', base_tree=tree, tree=entries)['sha']
    if updated == tree:
        return
    commit = api('POST', '/commits', message='Refresh verified stable VOS versions',
                 tree=updated, parents=[head])['sha']
    api('PATCH', '/refs/heads/catalog', sha=commit, force=False)
    print('Published verified catalog', commit, len(entries))
