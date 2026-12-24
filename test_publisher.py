import datetime as dt
import json
import os
import unittest
from unittest.mock import patch, Mock
import publisher as p


def token(days):
    return dict(token='fixture', permissions=['asset:content:manage'], expires_at=(dt.datetime.now(p.UTC)+dt.timedelta(days=days)).isoformat())


class Rotation(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'WRITER':'fixture', 'STORE_PAT':json.dumps(token(45))})
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in ['probe','issue','save']:
            stub = patch.object(p, name)
            setattr(self, name, stub.start())
            self.addCleanup(stub.stop)
        self.issue.return_value = token(90)

    def test_reuse(self):
        p.credential()
        self.issue.assert_not_called()
        self.save.assert_not_called()

    def test_migrate_old_secret_even_if_reads_succeed(self):
        for permissions in (None, [], ['asset:repository:create']):
            old = token(45)
            if permissions is None:
                del old['permissions']
            else:
                old['permissions'] = permissions
            os.environ['STORE_PAT'] = json.dumps(old)
            p.credential()
        self.assertEqual(self.save.call_count, 3)

    def test_renewal(self):
        for days in [6, 0, -1, None]:
            os.environ['STORE_PAT'] = json.dumps(token(days)) if days is not None else ''
            self.assertEqual(p.credential(), self.issue.return_value)
        self.assertEqual(self.save.call_count, 4)

    def test_denied(self):
        self.probe.side_effect = [p.Denied(), None]
        p.credential()
        self.save.assert_called_once_with(self.issue.return_value)

    def test_outage(self):
        self.probe.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            p.credential()
        self.issue.assert_not_called()
        self.save.assert_not_called()

    def test_invalid_replacement(self):
        self.probe.side_effect = [p.Denied(), p.Denied()]
        with self.assertRaises(p.Denied):
            p.credential()
        self.save.assert_not_called()

    def test_write_failure(self):
        os.environ['STORE_PAT'] = ''
        self.save.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            p.credential()

    def test_release(self):
        with patch.object(p,'package',return_value=(b'package',b'inner','1.2.3')), patch.object(p,'call') as http:
            detail = {'id':p.CATALOG['V-Scheduler'], 'releases':[{'version':'1.2.3','channel':'stable'}]}
            result = dict(app_id=detail['id'],version='1.2.3',channel='stable',status='published')
            def reply(data):
                r=Mock()
                r.json.return_value={'code':0,'data':data}
                return r
            os.environ['VOS_APPSTORE_URL']='http://test.invalid'
            http.side_effect=[reply(result),reply(detail),Mock(content=b'inner')]
            p.run('publish','V-Scheduler','1.2.3')
            self.assertEqual(http.call_args_list[0].kwargs['data'],dict(channel='stable',force='false'))
            http.side_effect=[reply(result),reply(detail),Mock(content=b'wrong')]
            with self.assertRaises(RuntimeError):
                p.run('publish','V-Scheduler','1.2.3')

    def test_unknown_source(self):
        with self.assertRaises(KeyError):
            p.run('publish','unregistered','1.2.3')
        self.issue.assert_not_called()

class Issuance(unittest.TestCase):
    def test_only_content_management(self):
        env = dict(VOS_CONSOLE_USERNAME='test', VOS_CONSOLE_PASSWORD='fixture', GITHUB_RUN_ID='1')
        with patch.dict(os.environ, env), patch.object(p,'call') as http, patch.object(p,'data') as data:
            for permissions in ([], ['asset:content:manage']):
                item = dict(token(90), token='vct_fixture', permissions=permissions)
                data.side_effect = [{'token':'fixture'}, item]
                if permissions:
                    self.assertEqual(p.issue(), item)
                else:
                    with self.assertRaises(RuntimeError):
                        p.issue()
                self.assertEqual(http.call_args_list[-2].kwargs['json']['permissions'],
                                 ['asset:content:manage'])
                self.assertTrue(http.call_args.args[1].endswith('/auth/logout'))


class Requests(unittest.TestCase):
    def setUp(self):
        self.rel=dict(draft=False,prerelease=False,tag_name='v1.2.3',
                      assets=[dict(name='vos-publish.json',uploader={'login':'github-actions[bot]'}),
                              dict(name='pkg.tar',digest='sha256:digest')])

    def test_draft_and_no_request(self):
        self.assertIsNone(p.requested('V-Scheduler',dict(self.rel, draft=True)))
        self.assertIsNone(p.requested('V-Scheduler',dict(self.rel, assets=[])))

    def test_request_matches_package(self):
        ticket=dict(repository='ictrektech/V-Scheduler',tag='v1.2.3',
                    digest='sha256:digest',app_id='com.ictrek.v-scheduler')
        with patch.object(p,'asset_bytes',return_value=json.dumps(ticket)):
            self.assertEqual(p.requested('V-Scheduler',self.rel),('1.2.3','sha256:digest'))
            self.rel['assets'][1]['digest']='changed'
            with self.assertRaises(RuntimeError):
                p.requested('V-Scheduler',self.rel)

    def test_other_uploader(self):
        self.rel['assets'][0]['uploader']['login']='other'
        with self.assertRaises(RuntimeError):
            p.requested('V-Scheduler',self.rel)

    def test_suffix(self):
        actual = '2.9.7-20261203.11.0bb19fb36'
        name = 'ai-album_'+actual+'.tar'
        self.assertTrue(p.valid_version('immich','2.9.7',actual,name))
        self.assertFalse(p.valid_version('immich','2.9.8',actual,name))
        self.assertFalse(p.valid_version('immich','2.9.7',actual,'other.tar'))
        self.assertFalse(p.valid_version('pgv','2.9.7',actual,name))

    def test_retire_requires_explicit_manual_confirmation(self):
        for repo in ('V-Scheduler','v-octop'):
            with self.assertRaises(RuntimeError):
                p.run('retire',repo,'1.2.3')


class Delivery(unittest.TestCase):
    def setUp(self):
        for name in ('origin','call','requested','package','credential','verify','upload','auth','record_success','new_build','github'):
            stub = patch.object(p, name)
            setattr(self, name, stub.start())
            self.addCleanup(stub.stop)
        wait = patch.object(p.time, 'sleep')
        wait.start()
        self.addCleanup(wait.stop)
        self.origin.return_value = 'https://store.invalid'
        self.requested.return_value = ('1.2.3','digest')
        self.package.return_value = (b'outer',b'inner','1.2.3')
        self.credential.return_value = 'fixture'

    def deliver(self, *codes):
        responses = [dict(tag_name='v1.2.3')] + [dict(code=c) for c in codes]
        self.call.side_effect = [Mock(json=Mock(return_value=r)) for r in responses]
        p.run('deliver','ViviCode','1.2.3')

    def test_existing_still_downloads(self):
        self.deliver(0)
        self.upload.assert_not_called()
        self.record_success.assert_not_called()
        self.verify.assert_called_once_with('fixture','com.ictrek.zcode','1.2.3',b'inner')

    def test_missing(self):
        self.deliver(20407)
        self.package.assert_called_once_with('ViviCode','1.2.3','digest')
        self.upload.assert_called_once_with('fixture','com.ictrek.zcode','1.2.3',b'outer')
        self.verify.assert_called_once()

    def test_uncertain_write(self):
        self.upload.side_effect = p.PublishError('HTTP 503')
        self.deliver(20407,0)
        self.upload.assert_called_once()
        self.verify.assert_called_once()

    def test_retry_only_after_missing(self):
        self.upload.side_effect = [p.PublishError('HTTP 503'),None]
        self.deliver(20407,20407)
        self.assertEqual(self.upload.call_count,2)
        self.verify.assert_called_once()

    def test_denied(self):
        with self.assertRaises(p.PublishError):
            self.deliver(20807)
        self.upload.assert_not_called()

    def test_untrusted_marker(self):
        self.requested.return_value = None
        with self.assertRaises(p.PublishError):
            self.deliver(20407)
        self.credential.assert_not_called()

    def test_mismatch(self):
        self.verify.side_effect = p.PublishError('Downloaded package mismatch')
        with self.assertRaises(p.PublishError):
            self.deliver(20407)
        self.record_success.assert_not_called()
