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
        sha=cards.hashlib.sha1(f'blob {len(blob)}\0'.encode()+blob).hexdigest()
        item=dict(path=key,mode='100644',type='blob',sha=sha,size=len(blob))
        repo=dict(name=cards.REPO,status='active',anonymous_read=True,business_type='raw',write_policy='raw')
        base='https://example.invalid/repository/'+cards.REPO+'/'
        legacy=dict(id='com.ictrek.demo',version='0.9.0')
        saved={base+'index.yml':cards.yaml.safe_dump(dict(kind='ModelIndex',models=[legacy])).encode()}
        writes=[]
        tree=[item]
        def api(method,url,**kw):
            if '/trees/' in url:
                return Mock(json=lambda:dict(truncated=False,tree=tree))
            if '/blobs/' in url:
                return Mock(content=blob)
            if url.endswith('index.yml'):
                return Mock(content=saved[url])
            return repo
        def get(url,**kw):
            return Mock(status_code=200 if url in saved else 404,content=saved.get(url))
        def put(url,**kw):
            writes.append(url[len(base):])
            saved[url]=kw['data'].read()
            return Mock(status_code=201)
        with patch.object(cards,'origin',return_value='https://example.invalid'), patch.object(cards,'call',api), patch.object(cards,'data',lambda x:x), patch.object(cards.requests,'get',get), patch.object(cards.requests,'put',put), patch.object(cards.time,'sleep') as sleep, patch.object(cards,'record') as recorder:
            cards.scan({},True)
            recorder.assert_not_called()
            self.assertEqual(writes,[])
            cards.scan({},False)
            self.assertEqual(writes,['meta/com.ictrek.demo/1.0.0/manifest.yaml','models/com.ictrek.demo/1.0.0/model.tar.gz',key,'index.yml'])
            self.assertEqual(saved[base+writes[0]],manifest)
            self.assertEqual(saved[base+writes[1]],package)
            cards.scan({},False)
            tree.clear()
            cards.scan({},True)
            sleep.assert_not_called()
            sleep.side_effect=lambda delay:tree.append(item)
            cards.scan({},False)
            sleep.assert_called_once_with(30)
            self.assertEqual(len(writes),4)
            tree.clear()
            sleep.side_effect=None
            with patch.object(cards,'github_tree',side_effect=[{},cards.PublishError('Incomplete GitHub tree')]):
                with self.assertRaises(PublishError):
                    cards.scan({},False)
            self.assertEqual(len(writes),4)
            cards.scan({},False)
            self.assertEqual(cards.yaml.safe_load(saved[base+'index.yml'])['models'],[legacy])
            self.assertEqual(writes[4:],['index.yml'])
            tree.append(item)
            cards.scan({},False)
            self.assertEqual(writes[5:],['index.yml'])
            self.assertEqual([c.args[0] for c in recorder.call_args_list],
                             ['SUCCESS_FILE','REMOVE_FAILURE_FILE','REMOVED_FILE','SUCCESS_FILE'])
            tree[0]=dict(item,sha='0'*40)
            with self.assertRaises(PublishError):
                cards.scan({},False)
            self.assertEqual(len(writes),6)

    def test_reject_partial_tree(self):
        with patch.object(cards,'call') as call:
            call.return_value.json.return_value=dict(truncated=True,tree=[])
            with self.assertRaises(PublishError):
                cards.github_tree()
