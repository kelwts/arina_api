import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.admin import password_hash
from app.passenger import create_app


class PrivateReleasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        private=self.root/'private';(private/'apps').mkdir(parents=True);(private/'downloads').mkdir()
        (private/'assets').mkdir();(private/'assets/icon.svg').write_text('<svg/>')
        (private/'apps/index.html').write_text('<h1>Закрытые выпуски</h1>')
        (private/'apps/style.css').write_text("url('../assets/Roboto-Regular.ttf')")
        (private/'apps/app.js').write_text('"use strict";')
        name='arina-passenger-1.0.1-build17.apk';data=b'PK\x03\x04test-private-artifact'
        (private/'downloads'/name).write_bytes(data);self.name=name;self.data=data
        catalog={'audience':'admin','releases':[{'role':'passenger','filename':name,'build':17}]}
        (private/'apps/releases.json').write_text(json.dumps(catalog))
        self.env=patch.dict(os.environ,EDU_PRIVATE_RELEASE_DIR=str(private),EDU_ADMIN_PASSWORD_HASH=password_hash('private-test-password'),EDU_ADMIN_ORIGIN='https://testserver',EDU_ADMIN_SECURE_COOKIE='1')
        self.env.start();self.app=create_app(str(self.root/'db.sqlite3'),str(self.root/'absent.json'),'op'*32)
        self.client=TestClient(self.app,base_url='https://testserver')

    def tearDown(self):
        self.env.stop();self.tmp.cleanup()

    def login(self):
        return self.client.post('/admin-api/login',headers={'Origin':'https://testserver'},json={'password':'private-test-password'}).json()

    def test_anonymous_and_passenger_cannot_read_private_files(self):
        r=self.client.get('/admin/apps/',follow_redirects=False)
        self.assertEqual(r.status_code,303);self.assertIn('/admin/pricing.html?',r.headers['location'])
        for path in ['/admin/apps/releases.json','/admin/apps/style.css','/admin/apps/assets/icon.svg','/admin-api/apks/'+self.name]:
            r=self.client.get(path);self.assertEqual(r.status_code,401,path);self.assertNotIn(self.data,r.content)
        passenger=self.client.post('/v1/sessions',json={'phone':'+79990000000','name':'Пассажир'}).json()
        self.assertEqual(self.client.get('/admin-api/apks/'+self.name,headers={'Authorization':'Bearer '+passenger['token']}).status_code,401)

    def test_admin_download_range_no_cache_and_unknown_files(self):
        self.login()
        self.assertEqual(self.client.get('/admin/apps/').status_code,200)
        self.assertIn('/admin/apps/assets/',self.client.get('/admin/apps/style.css').text)
        r=self.client.get('/admin-api/apks/'+self.name)
        self.assertEqual(r.content,self.data);self.assertEqual(r.status_code,200)
        self.assertIn('no-store',r.headers['cache-control']);self.assertIn('attachment',r.headers['content-disposition'])
        partial=self.client.get('/admin-api/apks/arina-latest.apk',headers={'Range':'bytes=0-3'})
        self.assertEqual(partial.status_code,206);self.assertEqual(partial.content,self.data[:4])
        self.assertEqual(self.client.get('/admin-api/apks/not-in-catalog.apk').status_code,404)
        self.assertEqual(self.client.get('/admin/apps/assets/private.env').status_code,404)
        self.assertEqual(self.client.get('/admin-api/apks/%2e%2e%2fdb.sqlite3').status_code,404)

    def test_logout_revokes_download_immediately(self):
        session=self.login()
        self.assertEqual(self.client.get('/admin-api/apks/'+self.name).status_code,200)
        r=self.client.post('/admin-api/logout',headers={'Origin':'https://testserver','X-CSRF-Token':session['csrf']})
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.client.get('/admin-api/apks/'+self.name).status_code,401)

