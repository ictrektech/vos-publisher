import unittest
from unittest.mock import patch
import catalog


class CatalogTests(unittest.TestCase):
    def test_only_public_fields(self):
        asset = dict(name='a.tar', size=5, digest='sha256:abc', state='uploaded', url='private')
        release = dict(tag_name='v1.0.0', assets=[asset], draft=False, prerelease=False,
                       published_at='2026-01-01', body='private')
        row = catalog.record('com.ictrek.a', 'A', release, '1.0.0')
        self.assertNotIn('private', str(row))
        for key in ('draft', 'prerelease'):
            with self.assertRaises(ValueError):
                catalog.record('com.ictrek.a', 'A', dict(release, **{key: True}), '1.0.0')

    @patch('catalog.api')
    def test_no_commit_on_replay(self, api):
        api.side_effect = [{'object': {'sha': 'a'}}, {'tree': {'sha': 'b'}}, {'sha': 'b'}]
        catalog.publish({'com.ictrek.a': {}})
        self.assertEqual(api.call_count, 3)

    @patch('publisher.origin', return_value='https://store.invalid')
    @patch('publisher.auth', return_value={})
    @patch('publisher.call')
    def test_legacy_channel_never_accepted_for_delivery(self, call, auth, origin):
        import publisher
        call.return_value.json.return_value = dict(code=0, data=dict(id='app',
            releases=[dict(version='1.0.0', channel='rolling')]))
        call.return_value.content = b'verified'
        with self.assertRaises(publisher.PublishError):
            publisher.verify({}, 'app', '1.0.0', b'verified')
        self.assertEqual(publisher.verify({}, 'app', '1.0.0', b'verified', catalog_sync=True), 'rolling')
        with self.assertRaises(publisher.PublishError):
            publisher.verify({}, 'app', '1.0.0', b'other', catalog_sync=True)
