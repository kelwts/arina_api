import io,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from fastapi.testclient import TestClient
from app.passenger import create_app
from app.admin import password_hash
from app.fleet import SLOTS

class FleetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'EDU_ADMIN_PASSWORD_HASH':password_hash('password'),'EDU_ADMIN_ORIGIN':'https://testserver','EDU_ADMIN_SECURE_COOKIE':'1'});self.env.start()
        self.client=TestClient(create_app(str(self.path/'db.sqlite'),str(self.path/'pricing.json'),'op'*32),base_url='https://testserver')
        admin=self.client.post('/admin-api/login',headers={'Origin':'https://testserver'},json={'password':'password'}).json()
        self.admin={'Origin':'https://testserver','X-CSRF-Token':admin['csrf']}
        self.ops={'Authorization':'Bearer '+'op'*32}
        self.drivers=[]
        for name in ['Первый','Второй']:
            d=self.client.post('/ops/drivers',headers=self.ops,json={'name':name,'phone':'+79990000002','car':'Priora','plate':'A123BC116'}).json();self.drivers.append(d)
        self.h={'Authorization':'Bearer '+self.drivers[0]['token']};self.client.post('/driver/v1/profile',headers=self.h,json={'experience_since':2016});self.other={'Authorization':'Bearer '+self.drivers[1]['token']}
        token=self.client.post('/v1/sessions',json={'phone':'+79990000001','name':'Проверка'}).json()['token'];self.passenger={'Authorization':'Bearer '+token}
    def tearDown(self):self.client.close();self.env.stop();self.tmp.cleanup()
    def image(self,n=0):
        out=io.BytesIO();im=Image.new('RGB',(640,480),[(30,80,160),(100,170,20),(200,50,80),(10,190,160)][n]);exif=Image.Exif();exif[270]='private metadata';im.save(out,format='JPEG',exif=exif);return out.getvalue()
    def start(self):return self.client.post('/driver/v1/photo-checks',headers=self.h).json()
    def complete(self):
        c=self.start()
        for i,slot in enumerate(SLOTS):
            r=self.client.put(f"/driver/v1/photo-checks/{c['id']}/photos/{slot}",headers=self.h,content=self.image(i));self.assertEqual(r.status_code,200,r.text)
        return self.client.post(f"/driver/v1/photo-checks/{c['id']}/submit",headers=self.h).json()
    def test_all_views_required_and_duplicate_photos_rejected(self):
        c=self.start();uid=c['id']
        self.assertEqual(self.client.post(f'/driver/v1/photo-checks/{uid}/submit',headers=self.h).status_code,422)
        self.assertEqual(self.client.put(f'/driver/v1/photo-checks/{uid}/photos/front',headers=self.h,content=self.image()).status_code,200)
        self.assertEqual(self.client.put(f'/driver/v1/photo-checks/{uid}/photos/right',headers=self.h,content=self.image()).status_code,422)
        for i,slot in enumerate(SLOTS[1:],1):self.client.put(f'/driver/v1/photo-checks/{uid}/photos/{slot}',headers=self.h,content=self.image(i))
        r=self.client.post(f'/driver/v1/photo-checks/{uid}/submit',headers=self.h);self.assertEqual(r.json()['status'],'pending')
        self.assertEqual(self.client.put(f'/driver/v1/photo-checks/{uid}/photos/front',headers=self.h,content=self.image()).status_code,409)
    def test_photo_access_private_and_metadata_removed(self):
        c=self.complete();url=f"/driver/v1/photo-checks/{c['id']}/photos/front"
        self.assertEqual(self.client.get(url,headers=self.other).status_code,404)
        self.assertEqual(self.client.get(url,headers=self.passenger).status_code,401)
        photo=self.client.get(url,headers=self.h);self.assertEqual(photo.status_code,200);self.assertIn('no-store',photo.headers['cache-control'])
        with Image.open(io.BytesIO(photo.content)) as im:self.assertFalse(im.getexif())
        self.assertEqual(self.client.get(f"/admin-api/photo-checks/{c['id']}/photos/front").status_code,200)
        self.client.cookies.clear();self.assertEqual(self.client.get(f"/admin-api/photo-checks/{c['id']}/photos/front").status_code,401)
    def test_review_requires_admin_csrf_and_current_version(self):
        c=self.complete();url=f"/admin-api/photo-checks/{c['id']}/review"
        data={'version':c['version'],'decision':'approved','comment':''}
        self.assertEqual(self.client.post(url,json=data).status_code,403)
        self.assertEqual(self.client.post(url,headers=self.admin,json={**data,'version':1}).status_code,409)
        self.assertEqual(self.client.post(url,headers=self.admin,json={**data,'decision':'rejected'}).status_code,422)
        result=self.client.post(url,headers=self.admin,json=data);self.assertEqual(result.json()['status'],'approved')
        self.assertEqual(self.client.post(url,headers=self.admin,json=data).status_code,409)
        self.assertEqual(self.client.get('/driver/v1/photo-check',headers=self.h).json()['status'],'approved')
        fresh=self.start();self.assertNotEqual(fresh['id'],c['id']);self.assertEqual(fresh['photos'],[])
    def test_assign_from_admin_visible_to_driver(self):
        uid=self.drivers[0]['id']
        result=self.client.post(f'/admin-api/drivers/{uid}/photo-check',headers=self.admin,json={'note':'Откройте багажник и уберите вещи'}).json()
        self.assertEqual(result['requested'],1)
        state=self.client.get('/driver/v1/state',headers=self.h).json()
        self.assertEqual(state['photo_check']['id'],result['id']);self.assertIn('багажник',state['photo_check']['note'])
        self.assertEqual(state['profile']['id'],uid)
        self.complete()
        self.assertEqual(self.client.post(f'/admin-api/drivers/{uid}/photo-check',headers=self.admin,json={}).status_code,409)
    def test_invalid_uploads_and_oversize_rejected(self):
        c=self.start();url=f"/driver/v1/photo-checks/{c['id']}/photos/"
        self.assertEqual(self.client.put(url+'front',headers=self.h,content=b'<script>alert(1)</script>').status_code,422)
        self.assertEqual(self.client.put(url+'front',headers=self.h,content=b'a'*500001).status_code,413)
        self.assertEqual(self.client.put(url+'unknown',headers=self.h,content=self.image()).status_code,422)
        self.assertEqual(self.start()['id'],c['id'])
    def test_notice_audience_publish_edit_hide_without_app_update(self):
        data={'title':'Обновите приложение','text':'Новая версия уже на сайте','audience':'driver','active':True}
        r=self.client.post('/admin-api/notices',headers=self.admin,json=data);self.assertEqual(r.status_code,200);notice=r.json()
        self.assertEqual(self.client.get('/driver/v1/state',headers=self.h).json()['notice']['text'],data['text'])
        self.assertIsNone(self.client.get('/v1/notice',headers=self.passenger).json())
        changed=self.client.put('/admin-api/notices/'+notice['id'],headers=self.admin,json={**data,'audience':'all','text':'Новый текст','version':notice['version']}).json()
        self.assertEqual(self.client.get('/v1/notice',headers=self.passenger).json()['text'],'Новый текст')
        self.assertEqual(self.client.put('/admin-api/notices/'+notice['id'],headers=self.admin,json={**data,'version':notice['version']}).status_code,409)
        self.client.put('/admin-api/notices/'+notice['id'],headers=self.admin,json={**data,'audience':'all','active':False,'version':changed['version']})
        self.assertIsNone(self.client.get('/v1/notice',headers=self.passenger).json())
        self.assertEqual(self.client.post('/admin-api/notices',json=data).status_code,403)

    def test_admin_issues_private_key_and_rotation_invalidates_previous(self):
        payload={'name':'  Новый водитель  ','plate':' а123вс116 ','car':'Priora','phone':''}
        self.assertEqual(self.client.post('/admin-api/drivers',json=payload).status_code,403)
        self.assertEqual(self.client.post('/admin-api/drivers',headers=self.admin,json={**payload,'name':'   '}).status_code,422)
        self.assertEqual(self.client.post('/admin-api/drivers',headers=self.admin,json={**payload,'phone':'123'}).status_code,422)
        r=self.client.post('/admin-api/drivers',headers=self.admin,json=payload)
        self.assertEqual(r.status_code,201,r.text);self.assertEqual(r.headers['cache-control'],'no-store')
        d=r.json();self.assertEqual(d['profile']['name'],'Новый водитель');self.assertEqual(d['profile']['plate'],'А123ВС116')
        h={'Authorization':'Bearer '+d['token']}
        state=self.client.get('/driver/v1/state',headers=h).json()
        self.assertFalse(state['can_accept_orders']);self.assertEqual(state['photo_check']['status'],'draft');self.assertEqual(state['photo_check']['requested'],1)
        rows=self.client.get('/admin-api/drivers').json();self.assertFalse(any('token' in row for row in rows))
        new=self.client.post('/admin-api/drivers/'+d['id']+'/key',headers=self.admin,json={'revision':1})
        self.assertEqual(new.status_code,200,new.text);self.assertNotEqual(new.json()['token'],d['token']);self.assertEqual(new.headers['cache-control'],'no-store')
        self.assertEqual(self.client.get('/driver/v1/state',headers=h).status_code,401)
        self.assertEqual(self.client.get('/driver/v1/state',headers={'Authorization':'Bearer '+new.json()['token']}).status_code,200)
        self.assertEqual(self.client.post('/admin-api/drivers/'+d['id']+'/key',headers=self.admin,json={'revision':1}).status_code,409)
        import sqlite3,hashlib
        with sqlite3.connect(self.path/'db.sqlite') as c:
            stored=c.execute('SELECT token_hash FROM drivers WHERE id=?',(d['id'],)).fetchone()[0]
        c.close()
        self.assertEqual(stored,hashlib.sha256(new.json()['token'].encode()).hexdigest())
        self.client.cookies.clear()
        self.assertEqual(self.client.post('/admin-api/drivers/'+d['id']+'/key',headers=self.admin,json={'revision':2}).status_code,401)

    def test_latest_approved_inspection_required_for_new_orders_only(self):
        import time
        self.path.joinpath('pricing.json').write_text(json.dumps({'zones':[{'id':'city','price_rub':140,'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]]}]}))
        route={'origin':{'label':'А','latitude':.1,'longitude':.1},'destination':{'label':'Б','latitude':.8,'longitude':.8}}
        quote=self.client.post('/v1/quotes',headers=self.passenger,json=route).json()
        r=self.client.post('/v1/rides',headers={**self.passenger,'Idempotency-Key':'inspection-test'},json={'quote_id':quote['id']}).json()
        url='/driver/v1/rides/'+r['id']
        self.client.post('/driver/v1/location',headers=self.h,json={'latitude':.2,'longitude':.2,'accuracy':10,'measured_at':time.time()})
        self.client.post('/driver/v1/availability',headers=self.h,json={'online':True})
        self.assertEqual(self.client.get('/driver/v1/state',headers=self.h).json()['offers'],[])
        self.assertEqual(self.client.post(url+'/accept',headers=self.h,json={}).status_code,403)
        with patch('app.drivers.road_times',side_effect=lambda locations,destination:[90]*len(locations)):
            self.assertEqual(self.client.post('/v1/availability',headers=self.passenger,json=route['origin']).json()['available_drivers'],0)
        check=self.complete()
        self.assertEqual(self.client.post(url+'/accept',headers=self.h,json={}).status_code,403)
        self.client.post('/admin-api/photo-checks/'+check['id']+'/review',headers=self.admin,json={'version':check['version'],'decision':'approved'})
        state=self.client.get('/driver/v1/state',headers=self.h).json()
        self.assertTrue(state['can_accept_orders']);self.assertEqual(len(state['offers']),1)
        self.assertEqual(self.client.post(url+'/accept',headers=self.h,json={}).status_code,200)
        self.client.post('/admin-api/drivers/'+self.drivers[0]['id']+'/photo-check',headers=self.admin,json={})
        self.assertFalse(self.client.get('/driver/v1/state',headers=self.h).json()['can_accept_orders'])
        for action in ['arrive','start','complete']:
            self.assertEqual(self.client.post(url+'/'+action,headers=self.h,json={}).status_code,200)
        quote=self.client.post('/v1/quotes',headers=self.passenger,json=route).json()
        r=self.client.post('/v1/rides',headers={**self.passenger,'Idempotency-Key':'inspection-test-2'},json={'quote_id':quote['id']}).json()
        self.assertEqual(self.client.post('/driver/v1/rides/'+r['id']+'/accept',headers=self.h,json={}).status_code,403)

    def _deletion_ride(self,status,rid,linked=True):
        import sqlite3,time
        with sqlite3.connect(self.path/'db.sqlite') as c:
            c.execute('INSERT INTO rides(id,owner,request_key,route,price,status,version,updated,created) VALUES(?,?,?,?,?,?,1,?,?)',(rid,'test-owner-'+rid,rid,'{}',180,status,time.time(),time.time()))
            if linked:c.execute('INSERT INTO driver_rides VALUES(?,?)',(rid,self.drivers[0]['id']))

    def test_delete_driver_revokes_access_preserves_history_and_withdraws_offer(self):
        import sqlite3,time
        uid=self.drivers[0]['id'];url='/admin-api/drivers/'+uid
        self._deletion_ride('completed','past')
        self._deletion_ride('searching','offer',False)
        with sqlite3.connect(self.path/'db.sqlite') as c:
            c.execute('UPDATE drivers SET online=1 WHERE id=?',(uid,))
            c.execute("INSERT INTO dispatch_offers(ride_id,driver_id,status,created,expires,distance_m,radius_km) VALUES(?,?,'active',?,?,100,2)",('offer',uid,time.time(),time.time()+30))
        r=self.client.post(url+'/delete',headers=self.admin,json={'revision':1});self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn(uid,[r['id'] for r in self.client.get('/admin-api/drivers').json()])
        self.assertEqual(self.client.get('/driver/v1/state',headers=self.h).status_code,401)
        self.assertEqual(self.client.post(url+'/key',headers=self.admin,json={'revision':2}).status_code,404)
        self.assertEqual(self.client.post(url+'/photo-exemption',headers=self.admin,json={'enabled':True,'revision':1}).status_code,404)
        self.assertEqual(self.client.post(url+'/delete',headers=self.admin,json={'revision':1}).status_code,200)
        with sqlite3.connect(self.path/'db.sqlite') as c:
            self.assertEqual(c.execute('SELECT online FROM drivers WHERE id=?',(uid,)).fetchone()[0],0)
            self.assertIsNotNone(c.execute('SELECT deleted_at FROM drivers WHERE id=?',(uid,)).fetchone()[0])
            self.assertEqual(c.execute("SELECT status FROM dispatch_offers WHERE ride_id='offer'").fetchone()[0],'withdrawn')
            self.assertEqual(c.execute("SELECT r.status FROM rides r JOIN driver_rides d ON d.ride_id=r.id WHERE d.driver_id=? AND r.id='past'",(uid,)).fetchone()[0],'completed')

    def test_delete_driver_rejects_active_ride_stale_card_and_missing_csrf(self):
        uid=self.drivers[0]['id'];url='/admin-api/drivers/'+uid+'/delete'
        self.assertEqual(self.client.post(url,headers={'Origin':'https://testserver'},json={'revision':1}).status_code,403)
        self.assertEqual(self.client.post(url,headers=self.admin,json={'revision':2}).status_code,409)
        self._deletion_ride('assigned','active')
        self.assertEqual(self.client.post(url,headers=self.admin,json={'revision':1}).status_code,409)
        self.assertEqual(self.client.post('/driver/v1/login',json={'token':self.drivers[0]['token']}).status_code,200)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(url,headers=self.admin,json={'revision':1}).status_code,401)

    def test_admin_offline_preserves_trip_and_revokes_pending_offers(self):
        import sqlite3,time
        uid=self.drivers[0]['id'];url='/admin-api/drivers/'+uid+'/offline'
        self._deletion_ride('assigned','active')
        self._deletion_ride('searching','offer',False)
        with sqlite3.connect(self.path/'db.sqlite') as c:
            c.execute('UPDATE drivers SET online=1 WHERE id=?',(uid,))
            c.execute("INSERT INTO dispatch_offers(ride_id,driver_id,status,created,expires,distance_m,radius_km) VALUES(?,?,'active',?,?,100,2)",('offer',uid,time.time(),time.time()+30))
        self.assertEqual(self.client.post(url,json={'revision':1}).status_code,403)
        self.assertEqual(self.client.post(url,headers=self.admin,json={'revision':2}).status_code,409)
        for _ in range(2):
            r=self.client.post(url,headers=self.admin,json={'revision':1});self.assertEqual(r.status_code,200,r.text)
        with sqlite3.connect(self.path/'db.sqlite') as c:
            self.assertEqual(c.execute('SELECT online FROM drivers WHERE id=?',(uid,)).fetchone()[0],0)
            self.assertEqual(c.execute("SELECT status FROM dispatch_offers WHERE ride_id='offer'").fetchone()[0],'withdrawn')
            self.assertEqual(c.execute("SELECT status FROM rides WHERE id='active'").fetchone()[0],'assigned')
        self.assertEqual(self.client.post('/driver/v1/login',json={'token':self.drivers[0]['token']}).status_code,200)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(url,headers=self.admin,json={'revision':1}).status_code,401)

    def test_admin_supports_canonical_and_legacy_https_origins(self):
        with patch.dict(os.environ,{'EDU_ADMIN_ORIGIN':'https://admin.podslux.ru:8443'}):
            with TestClient(create_app(str(self.path/'origins.sqlite'),str(self.path/'origins.json'),'op'*32),base_url='https://admin.podslux.ru') as c:
                for origin in ['https://admin.podslux.ru','https://admin.podslux.ru:8443']:
                    self.assertEqual(c.post('/admin-api/login',headers={'Origin':origin},json={'password':'password'}).status_code,200)
                for origin in ['https://evil.example','http://admin.podslux.ru']:
                    self.assertEqual(c.post('/admin-api/login',headers={'Origin':origin},json={'password':'password'}).status_code,403)
