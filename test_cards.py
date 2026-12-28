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

    def test_offline_scan_and_retry(self):
        from unittest.mock import Mock
        manifest=b'id: com.ictrek.demo\nversion: 1.0.0\nname: Demo\nmodel: Demo\nlifecycle: {start: scripts/start.sh}'
        package=archive({'manifest.yaml':manifest,'scripts/start.sh':b'exit 1'},'w:gz')
        blob=archive({'model.tar.gz':package},'w')
        key='offline/model_com.ictrek.demo_1.0.0.tar'
        obj=dict(key=key,kind='file',size_bytes=len(blob),sha256=cards.digest(blob))
        repo=dict(name=cards.REPO,status='active',anonymous_read=True,business_type='raw',write_policy='raw')
        base='https://example.invalid/repository/'+cards.REPO+'/'
        saved={base+key:blob,base+'index.yml':b'kind: ModelIndex\nmodels: []'}
        writes=[]
        def api(method,url,**kw):
            if url.endswith('/objects'):
                page=kw['params']['page_num']
                return dict(page_num=page,pages=2,data=[obj] if page==2 else [dict(obj,key='offline/sub/x.tar')])
            if url.endswith('/objects/meta'):
                return obj
            if url.endswith('index.yml'):
                return Mock(content=saved[url])
            return repo
        def get(url,**kw):
            r=cards.requests.Response()
            r.status_code=200 if url in saved else 404
            r.raw=io.BytesIO(saved.get(url,b''))
            return r
        def put(url,**kw):
            writes.append(url[len(base):])
            saved[url]=kw['data'].read()
            return Mock(status_code=201)
        with patch.object(cards,'origin',return_value='https://example.invalid'), patch.object(cards,'call',api), patch.object(cards,'data',lambda x:x), patch.object(cards.requests,'get',get), patch.object(cards.requests,'put',put):
            recorder = self.enterContext(patch.object(cards,'record'))
            cards.scan({},True)
            recorder.assert_not_called()
            self.assertEqual(writes,[])
            cards.scan({},False)
            self.assertEqual(writes,['meta/com.ictrek.demo/1.0.0/manifest.yaml','models/com.ictrek.demo/1.0.0/model.tar.gz','index.yml'])
            self.assertEqual(saved[base+writes[0]],manifest)
            self.assertEqual(saved[base+writes[1]],package)
            self.assertEqual(cards.yaml.safe_load(saved[base+'index.yml'])['models'][0]['sha256'],cards.digest(package))
            del saved[base+key]
            cards.scan({},False)
            obj['key']='offline/model_com.ictrek.demo.tar'
            saved[base+obj['key']]=blob
            cards.scan({},False)
            obj['sha256']='0'*64
            with self.assertRaises(PublishError):
                cards.scan({},False)
            self.assertEqual(len(writes),3)
            self.assertEqual([c.args[0] for c in recorder.call_args_list], ['SUCCESS_FILE','FAILURE_FILE'])
            self.assertIn('com.ictrek.demo · 1.0.0',recorder.call_args_list[0].args[1])
            self.assertIn('digest',recorder.call_args_list[1].args[1])
