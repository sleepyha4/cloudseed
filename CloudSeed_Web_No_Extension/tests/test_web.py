import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.work_patch = patch.object(app, 'WORK', Path(cls.temp.name))
        cls.work_patch.start()
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.work_patch.stop()
        cls.temp.cleanup()

    def request(self, path, method='GET', body=None, cookie='', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        h = {'Cookie': cookie} if cookie else {}
        h.update(headers or {})
        if body is not None:
            body = json.dumps(body).encode('utf-8')
            h['Content-Type'] = 'application/json'
        conn.request(method, path, body, h)
        r = conn.getresponse()
        data = r.read()
        headers = dict(r.getheaders())
        result = r.status, data, headers
        conn.close()
        return result

    def test_no_extension_website_and_health(self):
        status, body, headers = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'No installation required', body)
        self.assertNotIn(b'Chrome Web Store', body)
        self.assertNotIn(b'Load unpacked', body)
        self.assertIn('cloudseed_session=', headers['Set-Cookie'])
        status, body, _ = self.request('/api/health')
        self.assertTrue(json.loads(body)['ok'])

    def test_invalid_urls_no_ssrf(self):
        status, _, headers = self.request('/')
        cookie = headers['Set-Cookie'].split(';')[0]
        status, body, _ = self.request('/api/jobs', 'POST', {'urls':['https://example.org/a.mp3']}, cookie)
        self.assertEqual(status, 400)
        self.assertIn(b'valid SoundCloud', body)

    def test_full_job_lifecycle_and_session_isolation(self):
        _, _, headers = self.request('/')
        cookie = headers['Set-Cookie'].split(';')[0]
        def fake_download(url, workdir, update=None):
            time.sleep(0.08)
            file = workdir / 'Demo Artist - Demo.mp3'
            file.write_bytes(b'ID3' + bytes(256))
            if update: update('downloading', 0.5, 'Processing')
            return file, file.name, 'Demo Artist', 'Demo', 'Source: mp3, reported 128 kbps'
        with patch.object(app, 'run_download', fake_download):
            status, body, _ = self.request('/api/jobs', 'POST', {'urls':['https://soundcloud.com/demo/demo']}, cookie)
            self.assertEqual(status, 202)
            job_id = json.loads(body)['jobs'][0]['id']
            for i in range(80):
                time.sleep(0.03)
                status, body, _ = self.request('/api/jobs', cookie=cookie)
                job = next(j for j in json.loads(body)['jobs'] if j['id'] == job_id)
                if job['status'] == 'ready':
                    break
            self.assertEqual(job['status'], 'ready')
            self.assertEqual(job['source_quality'], 'Source: mp3, reported 128 kbps')
            status, content, headers = self.request('/api/download/' + job_id, cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual(content[:3], b'ID3')
            self.assertEqual(len(content), 259)
            status, _, _ = self.request('/api/download/' + job_id)
            self.assertEqual(status, 404)
            status, body, _ = self.request('/api/clear', 'POST', {}, cookie)
            self.assertEqual(status, 200)
            status, body, _ = self.request('/api/download/' + job_id, cookie=cookie)
            self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main()
