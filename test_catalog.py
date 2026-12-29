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
