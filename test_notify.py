import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import notify
import publisher


class Notifications(unittest.TestCase):
    def test_scan_keeps_failed_release_and_store_code(self):
        rel = dict(tag_name='v2.1.0', published_at='2026-12-24T00:00:00Z', draft=False, assets=[dict(name='app.tar', created_at='2026-12-24T00:00:00Z'), dict(name='vos-publish.json',
                   created_at=publisher.dt.datetime.now(publisher.UTC).isoformat())])
        replies = [Mock(), Mock(), Mock()]
        for response, result in zip(replies, [[rel], {'code': 20407}, {'code': 20807}]):
            response.json.return_value = result
        with patch.dict(os.environ, {'VOS_APPSTORE_URL':'https://example.org'}), \
             patch.object(publisher, 'CATALOG', {'demo':'demo.id'}), \
             patch.object(publisher, 'credential', return_value={'token':'fixture'}), \
             patch.object(publisher, 'requested', return_value=('2.1.0','digest')), \
             patch.object(publisher, 'package', return_value=(b'',b'','2.1.0')), \
             patch.object(publisher, 'call', side_effect=replies), \
             patch.object(publisher, 'report') as report:
            with self.assertRaises(notify.PublishError):
                publisher.run('scan','','')
            app, version, stage, error = report.call_args.args
            self.assertEqual((app, version, stage), ('demo','2.1.0','上传 stable 安装包'))
            self.assertIn('20807', notify.reason(error))
            self.assertIn('asset:content:manage', notify.reason(error))

    def test_no_raw_errors_or_invalid_tags(self):
        self.assertNotIn('private', notify.reason(ValueError('private')))
        self.assertEqual(notify.label('bad\nlink'), '未确定')

    @patch('notify.requests.post')
    def test_simulated_alert(self, post):
        env = dict(MODE='alert-test', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1',
                   ALERT_APP_ID='fixture', ALERT_APP_SECRET='secret', ALERT_RECEIVER='me@example.org')
        response = post.return_value
        response.status_code = 200
        response.json.side_effect = [{'code':0,'tenant_access_token':'fixture'},
                                     {'code':0,'data':{'message_id':'ok'}}]
        notify.send(env)
        args = post.call_args.kwargs
        self.assertEqual(args['params']['receive_id_type'], 'email')
        text = json.loads(args['json']['content'])['text']
        for expected in ['测试','20807','ViviHarness','0.0.0-test','runs/123']:
            self.assertIn(expected, text)
        self.assertNotIn('secret', text)

    def test_global_failure(self):
        with patch.object(Path,'exists',return_value=False):
            msg = notify.message(dict(MODE='scan', FAILURE_FILE='unused', FAILED_STEP='应用发现',
                                      GITHUB_RUN_ID='123', SOURCE='V-Scheduler'))
            self.assertEqual(msg, '')
            self.assertNotIn('V-Scheduler', msg)

    @patch('notify.requests.post')
    def test_group_and_idle_scan(self, post):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder) / 'verified'
            env = dict(MODE='scan', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1',
                       ALERT_APP_ID='fixture', ALERT_APP_SECRET='fixture', ALERT_RECEIVER='oc_group',
                       SUCCESS_FILE=str(summary), FAILURE_FILE=str(Path(folder) / 'errors'), PUBLISH_RESULT='success')
            notify.send(env)
            post.assert_not_called()
            summary.write_text('demo · 1.2.3')
            post.return_value.status_code = 200
            post.return_value.json.side_effect = [{'code':0,'tenant_access_token':'fixture'},
                                                   {'code':0,'data':{'message_id':'ok'}}]
            notify.send(env)
            self.assertEqual(post.call_args.kwargs['params']['receive_id_type'], 'chat_id')
            self.assertIn('上架成功', post.call_args.kwargs['json']['content'])
            Path(env['FAILURE_FILE']).write_text('other · 20807')
            env['PUBLISH_RESULT'] = 'failure'
            message = notify.message(env)
            self.assertIn('20807', message)
            self.assertIn('demo · 1.2.3', message)

    def test_new_request_for_historical_build_is_silent(self):
        rel = dict(published_at='2026-12-24T00:00:00Z', assets=[
            dict(name='app.tar', created_at='2026-12-20T01:00:00Z'),
            dict(name='vos-publish.json', created_at='2026-12-24T01:00:00Z')])
        self.assertFalse(publisher.new_build(rel))
        rel['assets'][0]['created_at'] = '2026-12-24T00:00:00Z'
        self.assertTrue(publisher.new_build(rel))

    @patch('notify.requests.post')
    def test_card_results_and_repeated_failure(self, post):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            ok, bad = Path(folder)/'ok', Path(folder)/'bad'
            env = dict(MODE='cards', SUCCESS_FILE=str(ok), FAILURE_FILE=str(bad),
                       GITHUB_RUN_ID='456', GITHUB_RUN_ATTEMPT='1', ALERT_RECEIVER='oc_group',
                       ALERT_APP_ID='fixture', ALERT_APP_SECRET='fixture')
            notify.send(env)
            post.assert_not_called()
            bad.write_text('offline/model_com.ictrek.demo.tar · 下载和校验离线包：Invalid member')
            self.assertIn('模型卡片上架失败', notify.message(env))
            ok.write_text('com.ictrek.good · 1.0.1')
            mixed = notify.message(env)
            for item in ('com.ictrek.demo','Invalid member','com.ictrek.good','runs/456'):
                self.assertIn(item, mixed)
            env['REPEATED_FAILURE']='true'
            post.return_value.status_code=200
            post.return_value.json.side_effect=[{'code':0,'tenant_access_token':'fixture'},
                                                 {'code':0,'data':{'message_id':'ok'}}]
            notify.send(env)
            text=json.loads(post.call_args.kwargs['json']['content'])['text']
            self.assertIn('模型卡片上架成功',text)
            self.assertNotIn('Invalid member',text)
            ok.unlink()
            self.assertEqual(notify.message(env),'')

    def test_card_removal_messages(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            ok,bad=Path(folder)/'removed',Path(folder)/'failed'
            env=dict(MODE='cards',FAILURE_FILE=str(Path(folder)/'unused'),GITHUB_RUN_ID='456',
                     REMOVED_FILE=str(ok), REMOVE_FAILURE_FILE=str(bad))
            ok.write_text('demo · 1.0.0')
            bad.write_text('other · 2.0.0 · HTTP 503')
            msg=notify.message(env)
            for value in ('模型卡片下架成功','模型卡片下架失败','demo','HTTP 503','runs/456'):
                self.assertIn(value,msg)
            self.assertNotIn('上架',msg)
