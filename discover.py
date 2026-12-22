"""Read the trusted VAI main tree, never execute submodule code."""
import configparser
import os
import re
from pathlib import Path
import yaml
from publisher import CATALOG, call, github, require


def fetch(repo, path):
    return call('GET', f'https://api.github.com/repos/ictrektech/{repo}/'+path, headers=github()).json()


def modules():
    import base64
    sha = fetch('vai', 'commits/main')['sha']
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(base64.b64decode(fetch('vai', 'contents/.gitmodules?ref='+sha)['content']).decode())
    tree = fetch('vai', 'git/trees/'+sha)['tree']
    apps, = [e['sha'] for e in tree if e['path']=='apps']
    pins = {e['path']:e['sha'] for e in fetch('vai','git/trees/'+apps)['tree'] if e['mode']=='160000'}
    repos = {}
    for section in cfg.values():
        path = section.get('path','').removeprefix('apps/')
        if section.get('path') != 'apps/'+path or path not in pins:
            continue
        match = re.fullmatch(r'(?:git@github.com:|https://github.com/)ictrektech/([a-zA-Z0-9_.-]+?)(?:\.git)?', section['url'])
        if match:
            repos[match[1]] = pins[path]
    require(CATALOG.keys() <= repos.keys(), 'Missing registered VAI module')
    import json
    Path('pins.json').write_text(json.dumps(repos))
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        print('repositories='+','.join(sorted(repos)), file=out)


def extend(CATALOG):
    import base64
    import json
    for repo, pin in json.loads(Path('pins.json').read_text()).items():
        if repo in CATALOG:
            continue
        tree = fetch(repo, 'git/trees/'+pin)['tree']
        if not any(e['path']=='ictrek.app' and e['type']=='tree' for e in tree):
            continue
        blob = fetch(repo,'contents/ictrek.app/src/manifest.yml?ref='+pin)
        app = yaml.safe_load(base64.b64decode(blob['content']))['id']
        require(re.fullmatch(r'com\.ictrek\.[a-z0-9][a-z0-9.-]*',app) and app not in CATALOG.values()
                and app!='com.ictrek.v-agent','Invalid or duplicate application ID')
        CATALOG[repo] = app
    print('VAI sources:',len(CATALOG))


if __name__ == '__main__':
    modules()
