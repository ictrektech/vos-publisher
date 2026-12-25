import io
import json
import os
import tarfile
import unittest
from unittest.mock import patch

import cards
from notify import PublishError


def archive(entries,mode):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode=mode) as t:
        for name,b in entries.items():
            info=tarfile.TarInfo(name)
            info.size=len(b)
            t.addfile(info,io.BytesIO(b))
    return out.getvalue()


class Cards(unittest.TestCase):
    def test_approval_and_readback(self):
        files={'manifest.yaml':b'id: com.ictrek.demo\nversion: 1.0.0\nname: Demo\nmodel: Demo\nlifecycle: {start: scripts/start.sh}', 'scripts/start.sh':b'exit 1'}
        blob=archive({'model.tar.gz':archive(files,'w:gz')},'w')
        filename='model_com.ictrek.demo_1.0.0.tar'
        with self.assertRaises(PublishError):
            cards.inspect_card(blob,filename,'0'*64)
        entry,objects=cards.inspect_card(blob,filename,cards.digest(blob))
        saved={}
        def call(method,url,**kw):
            if method=='PUT':
                self.assertNotIn(url,saved)
                self.assertEqual(kw['headers']['If-None-Match'],'*')
                saved[url]=kw['data']
        def get(url,**kw):
            return type('Response',(),dict(content=saved.get(url),status_code=200 if url in saved else 404))
        repo=dict(name=cards.REPO,status='active',anonymous_read=True,business_type='raw',write_policy='raw',object_count=0)
        with patch.dict(os.environ,STORE_PAT=json.dumps({'token':'fixture'})), patch.object(cards,'origin',return_value='http://example.invalid'), patch.object(cards,'call',call), patch.object(cards,'data',return_value=repo), patch.object(cards.requests,'get',get):
            cards.publish(entry,objects)
            self.assertTrue(list(saved)[-1].endswith('/index.yml'))
            cards.publish(entry,objects)
            with self.assertRaises(PublishError):
                cards.publish(dict(entry,sha256='changed'),objects)

    def test_traversal(self):
        with self.assertRaises(PublishError):
            cards.unpack(archive({'scripts/../out':b'x'},'w:gz'))
