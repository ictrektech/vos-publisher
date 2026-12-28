"""Send sanitized publisher diagnostics to one configured Feishu recipient."""
import json
import os
from pathlib import Path
import re
import sys
import uuid

import requests


class PublishError(RuntimeError):
    """Only fixed diagnostic text and numeric status codes may be used."""


class Denied(Exception):
    pass


CODES = {
    '20407': '商店没有该应用或版本',
    '20801': '访问令牌无效',
    '20802': '账号缺少当前操作所需权限，请检查 Console 角色',
    '20806': '令牌校验服务不可用',
    '20807': 'PAT 授权范围不足，发布需要 asset:content:manage',
    '20808': 'Console 权限服务不可用',
}


def reason(exc):
    if isinstance(exc, PublishError):
        code = re.fullmatch(r'API rejected request, code (\d+)', str(exc))
        if code and code[1] in CODES:
            return f'{code[1]} — {CODES[code[1]]}'
        return str(exc)
    if isinstance(exc, Denied):
        return 'HTTP 401，认证失败'
    if isinstance(exc, requests.Timeout):
        return '网络请求超时'
    if isinstance(exc, requests.ConnectionError):
        return '无法连接到服务'
    return type(exc).__name__  # Never forward raw exceptions, URLs or responses.


def label(value):
    return value if re.fullmatch(r'[a-zA-Z0-9._-]{1,100}', value or '') else '未确定'


def report(app, version, stage, exc):
    line = f'{label(app)} · {label(version)}\n{stage}：{reason(exc)}'
    print(line)
    if os.getenv('FAILURE_FILE'):
        with open(os.environ['FAILURE_FILE'], 'a', encoding='utf-8') as output:
            output.write(line + '\n')


def result_file(env, name):
    path = Path(env.get(name, ''))
    return path.read_text().strip() if path.is_file() else ''


def message(env):
    test = env['MODE'] == 'alert-test'
    if test:
        detail = 'ViviHarness · 0.0.0-test\n模拟上传失败：' + reason(PublishError('API rejected request, code 20807'))
        title = '【测试】VOS 上架失败告警（未执行发布）'
    else:
        path = Path(env['FAILURE_FILE'])
        detail = path.read_text().strip() if path.exists() else ''
        if env.get('REPEATED_FAILURE') == 'true':
            detail = ''
        success = Path(env.get('SUCCESS_FILE', ''))
        published = success.read_text().strip() if success.is_file() else ''
        if env['MODE'] == 'cards':
            sections = []
            for title, body in [('上架失败', detail), ('上架成功', published),
                                ('下架失败', '' if env.get('REPEATED_FAILURE') == 'true' else result_file(env, 'REMOVE_FAILURE_FILE')),
                                ('下架成功', result_file(env, 'REMOVED_FILE'))]:
                if body:
                    sections.append(f'【模型卡片{title}】\n{body}')
            if not sections:
                return ''
            sections.append('https://github.com/ictrektech/vos-publisher/actions/runs/'+env['GITHUB_RUN_ID'])
            return '\n'.join(sections)
        if not detail:
            if not published:
                return ''
            return ('【VOS 上架成功】\n' + published + '\nhttps://github.com/ictrektech/vos-publisher/actions/runs/'
                    + env['GITHUB_RUN_ID'])
        if published:
            detail += '\n【已成功上架】\n' + published
        title = '【VOS 上架失败】'
    link = 'https://github.com/ictrektech/vos-publisher/actions/runs/' + env['GITHUB_RUN_ID']
    return f'{title}\n{detail}\n{link}'


def send(env):
    def post(path, **kwargs):
        response = requests.post('https://open.feishu.cn/open-apis/' + path,
                                 timeout=(5, 15), allow_redirects=False, **kwargs)
        result = response.json()
        if response.status_code != 200 or result.get('code') != 0:
            raise PublishError(f"Feishu HTTP {response.status_code}, code {int(result.get('code', -1))}")
        return result

    text = message(env) if env['MODE'] != 'alert-check' else ''
    if not text and env['MODE'] != 'alert-check':
        print('No new publications')
        return
    token = post('auth/v3/tenant_access_token/internal', json={
        'app_id': env['ALERT_APP_ID'].strip(), 'app_secret': env['ALERT_APP_SECRET'].strip()})['tenant_access_token']
    if env['MODE'] == 'alert-check':
        response = requests.get('https://open.feishu.cn/open-apis/application/v6/scopes',
                                headers={'Authorization': 'Bearer ' + token},
                                timeout=(5, 15), allow_redirects=False)
        scopes = response.json()['data']['scopes']
        granted = {s['scope_name'] for s in scopes if s['grant_status'] == 1 and s['scope_type'] == 'tenant'}
        print('Bot messaging permission:', bool(granted & {'im:message:send_as_bot', 'im:message'}))
        print('Contact ID lookup permission:', 'contact:user.id:readonly' in granted)
        return
    receiver = env['ALERT_RECEIVER'].strip()
    if not receiver:
        raise PublishError('Configure ALERT_RECEIVER before testing')
    result = post('im/v1/messages', headers={'Authorization': 'Bearer ' + token},
                  params={'receive_id_type': 'chat_id' if receiver.startswith('oc_') else ('email' if '@' in receiver else 'open_id')},
                  json={'receive_id': receiver, 'msg_type': 'text',
                        'content': json.dumps({'text': text}, ensure_ascii=False),
                        'uuid': str(uuid.uuid5(uuid.NAMESPACE_URL, env['GITHUB_RUN_ID'] + '-' + env['GITHUB_RUN_ATTEMPT']))})
    if not result['data']['message_id']:
        raise PublishError('Missing Feishu message receipt')
    print('Feishu accepted the notification')


if __name__ == '__main__':
    try:
        send(os.environ)
    except Exception as exc:
        sys.exit(reason(exc))
