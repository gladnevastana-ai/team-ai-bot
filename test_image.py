import base64, io, os, unittest
from unittest.mock import patch
import httpx
from PIL import Image
import tbm_image as m

class ImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'CLOUDFLARE_API_TOKEN':'dummy','CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_IMAGE_DAILY_ATTEMPTS':'8'});self.env.start();self.addCleanup(self.env.stop)
        m._counts.clear();m._day=None
        b=io.BytesIO();Image.new('RGB',(800,600)).save(b,'PNG');self.data=b.getvalue()
    def response(self):return httpx.Response(200,json={'result':{'image':base64.b64encode(self.data).decode()}})
    async def test_generate_fallback(self):
        seen=[]
        def handler(r):
            seen.append(str(r.url));self.assertIn(b'warehouse',r.content)
            return httpx.Response(503) if len(seen)==1 else self.response()
        _,model=await m.render_image('warehouse',transport=httpx.MockTransport(handler));self.assertEqual(model,'flux-2-klein-4b');self.assertEqual(len(seen),2)
    async def test_edit_never_drops_reference(self):
        seen=[]
        def handler(r):
            seen.append(str(r.url));self.assertIn(b'input_image_0',r.content);return httpx.Response(503)
        with self.assertRaises(ValueError):await m.render_image('change color',self.data,httpx.MockTransport(handler))
        self.assertEqual(len(seen),2);self.assertFalse(any('schnell' in x for x in seen))
    async def test_quota_stops(self):
        seen=[]
        def handler(r):seen.append(r);return httpx.Response(429)
        with self.assertRaises(ValueError):await m.render_image('warehouse',transport=httpx.MockTransport(handler))
        self.assertEqual(len(seen),1)
    async def test_local_limit(self):
        with patch.dict(os.environ,{'TBM_IMAGE_DAILY_ATTEMPTS':'1'}):
            await m.render_image('warehouse',transport=httpx.MockTransport(lambda r:self.response()))
            with self.assertRaises(ValueError):await m.render_image('warehouse',transport=httpx.MockTransport(lambda r:self.response()))
    def test_reference(self):
        with Image.open(io.BytesIO(m.prepare_reference(self.data))) as im:self.assertEqual(im.size,(512,384))
    def test_invalid(self):
        with self.assertRaises(OSError):m.prepare_reference(b'bad')
if __name__=='__main__':unittest.main(verbosity=2)
