import io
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
        def put(url,**kw):
            if url not in saved:
                self.assertNotIn(url,saved)
                self.assertEqual(kw['headers']['If-None-Match'],'*')
                request=cards.requests.Request('PUT',url,data=kw['data']).prepare()
                self.assertNotIn('Transfer-Encoding',request.headers)
                saved[url]=kw['data'].read()
                self.assertEqual(int(request.headers['Content-Length']),len(saved[url]))
                if url.endswith('model.tar.gz'):
                    raise cards.requests.ConnectionError('lost upload response')
            else:
                self.fail('Repeated write')
            return type('Response',(),dict(status_code=201))
        def get(url,**kw):
            return type('Response',(),dict(content=saved.get(url),status_code=200 if url in saved else 404))
        repo=dict(name=cards.REPO,status='active',anonymous_read=True,business_type='raw',write_policy='raw',object_count=0)
        with patch.object(cards,'credential',return_value={'token':'fixture'}), patch.object(cards,'origin',return_value='http://example.invalid'), patch.object(cards,'call'), patch.object(cards.requests,'put',put), patch.object(cards.time,'sleep'), patch.object(cards,'data',return_value=repo), patch.object(cards.requests,'get',get):
            cards.publish(entry,objects)
            self.assertTrue(list(saved)[-1].endswith('/index.yml'))
            cards.publish(entry,objects)
            with self.assertRaises(PublishError):
                cards.publish(dict(entry,sha256='changed'),objects)

    def test_uncertain_write_rechecks_bytes(self):
        from unittest.mock import Mock
        repo=dict(name=cards.REPO,status='active',anonymous_read=True,business_type='raw',write_policy='raw',object_count=0)
        missing=Mock(status_code=404)
        stored=Mock(status_code=200,content=b'other')
        with patch.object(cards,'credential',return_value={'token':'fixture'}), patch.object(cards,'origin',return_value='http://example.invalid'), patch.object(cards,'call'), patch.object(cards,'data',return_value=repo), patch.object(cards.requests,'get',side_effect=[missing,missing,stored]), patch.object(cards.requests,'put',return_value=Mock(status_code=503)) as put, patch.object(cards.time,'sleep'):
            with self.assertRaisesRegex(PublishError, 'Remote content changed'):
                cards.publish({'id':'demo','version':'1'}, {'demo':b'new'})
            put.assert_called_once()

    def test_traversal(self):
        with self.assertRaises(PublishError):
            cards.unpack(archive({'scripts/../out':b'x'},'w:gz'))
