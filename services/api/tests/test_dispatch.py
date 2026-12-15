import unittest,sqlite3,json,time,math,hashlib
from pathlib import Path
from unittest.mock import patch
import test_fleet as f
from app.dispatch import region_at

class DispatchTests(unittest.TestCase):
    setUp=f.FleetTests.setUp
    tearDown=f.FleetTests.tearDown
    def enable(self):
        cfg={'enabled':True,'strict_regions':True,'radii_km':[2,3,4],'offer_seconds':20,'regions':[
          {'id':'center','name':'Центр','ring':[[50.7,54.425],[50.95,54.425],[50.95,54.6],[50.7,54.6],[50.7,54.425]]},
          {'id':'rail','name':'ЖД','ring':[[50.7,54.3],[50.95,54.3],[50.95,54.425],[50.7,54.425],[50.7,54.3]]}]}
        r=self.client.put('/admin-api/dispatch',headers=self.admin,json={'revision':0,'config':cfg});self.assertEqual(r.status_code,200,r.text);return cfg
    def driver(self,distance,south=False):
        d=self.client.post('/ops/drivers',headers=self.ops,json={'name':str(distance),'car':'Lada','plate':'A001','phone':'+79990000002'}).json()
        with sqlite3.connect(self.path/'db.sqlite') as c:
            c.execute('INSERT INTO driver_details(driver_id,experience_since) VALUES(?,2015)',(d['id'],));c.execute('UPDATE drivers SET photo_exempt=1 WHERE id=?',(d['id'],))
        c.close();h={'Authorization':'Bearer '+d['token']}
        gps={'latitude':54.424 if south else 54.43,'longitude':50.8+distance/(111195*math.cos(math.radians(54.43))),'measured_at':time.time(),'accuracy':5}
        self.assertEqual(self.client.post('/driver/v1/location',headers=h,json=gps).status_code,200)
        self.assertEqual(self.client.post('/driver/v1/availability',headers=h,json={'online':True}).status_code,200);return h
    def ride(self,uid='ride'):
        token=self.client.post('/v1/sessions',json={'phone':'+79990000001'}).json()['token']
        with sqlite3.connect(self.path/'db.sqlite') as c:
            owner=c.execute('SELECT id FROM sessions WHERE token_hash=?',(hashlib.sha256(token.encode()).hexdigest(),)).fetchone()[0]
            route={'origin':{'label':'A','latitude':54.43,'longitude':50.8},'destination':{'label':'B','latitude':54.44,'longitude':50.82}}
            c.execute("INSERT INTO rides(id,owner,request_key,route,price,status,version,created,updated) VALUES(?,?,?,?,?,'searching',1,?,?)",(uid,owner,uid,json.dumps(route),150,time.time(),time.time()))
        c.close();return uid
    def state(self,h):return self.client.get('/driver/v1/state',headers=h).json()
    def test_nearest_then_expanding_without_crossing_rail(self):
        self.enable();drivers=[self.driver(m) for m in [500,800,2500,3500,5000]];wrong=self.driver(0,True);rid=self.ride()
        self.assertEqual(self.state(wrong)['offers'],[])
        for i,h in enumerate(drivers):
            offers=self.state(h)['offers'];self.assertEqual(len(offers),1);self.assertEqual(offers[0]['search_radius_km'],[2,2,3,4,0][i])
            if i<4:self.assertEqual(self.state(drivers[i+1])['offers'],[])
            self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/decline',headers=h,json={}).status_code,200)
            self.assertEqual(self.state(h)['offers'],[])
        self.assertEqual(self.state(wrong)['offers'],[])
    def test_expired_offer_and_idempotent_accept(self):
        self.enable();a=self.driver(500);b=self.driver(800);rid=self.ride();self.state(a)
        with patch('app.dispatch.time.time',return_value=time.time()+21):
            self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/accept',headers=a,json={}).status_code,409)
            self.assertEqual(len(self.state(b)['offers']),1)
            for _ in range(2):self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/accept',headers=b,json={}).status_code,200)
        self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/accept',headers=a,json={}).status_code,409)
    def test_one_driver_one_offer_and_stale_gps_excluded(self):
        self.enable();a=self.driver(500);b=self.driver(800);self.ride('first');self.ride('second')
        aa=self.state(a)['offers'];bb=self.state(b)['offers'];self.assertEqual(len(aa),1);self.assertEqual(len(bb),1);self.assertNotEqual(aa[0]['id'],bb[0]['id'])
        with patch('app.dispatch.time.time',return_value=time.time()+60):self.assertEqual(self.state(a)['offers'],[]);self.assertEqual(self.state(b)['offers'],[])
    def test_all_declined_repeats_round_and_keeps_ride_searching(self):
        self.enable();a=self.driver(500);b=self.driver(800);wrong=self.driver(0,True);rid=self.ride()
        first=self.state(a)['offers'][0]
        self.client.post('/driver/v1/rides/'+rid+'/decline',headers=a,json={})
        self.assertEqual(len(self.state(b)['offers']),1)
        self.client.post('/driver/v1/rides/'+rid+'/decline',headers=b,json={})
        self.assertEqual(self.state(a)['offers'],[])
        with sqlite3.connect(self.path/'db.sqlite') as c:
            self.assertEqual(c.execute('SELECT status FROM rides WHERE id=?',(rid,)).fetchone()[0],'searching')
        with patch('app.dispatch.time.time',return_value=time.time()+31):
            again=self.state(a)['offers'];self.assertEqual(len(again),1)
            self.assertNotEqual(again[0]['offer_id'],first['offer_id'])
            self.assertEqual(again[0]['id'],rid)
            self.assertEqual(self.state(wrong)['offers'],[])
            self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/accept',headers=a,json={}).status_code,200)
            self.assertEqual(self.state(b)['offers'],[])
    def test_expired_full_round_reoffers_without_duplicate(self):
        self.enable();a=self.driver(500);rid=self.ride();first=self.state(a)['offers'][0]
        with patch('app.dispatch.time.time',return_value=time.time()+21):self.assertEqual(self.state(a)['offers'],[])
        with patch('app.dispatch.time.time',return_value=time.time()+31):
            offer=self.state(a)['offers'][0];self.assertNotEqual(offer['offer_id'],first['offer_id'])
            self.assertEqual(self.state(a)['offers'][0]['offer_id'],offer['offer_id'])
    def test_cancelled_ride_never_restarts_round(self):
        self.enable();a=self.driver(500);rid=self.ride();self.state(a)
        self.client.post('/driver/v1/rides/'+rid+'/decline',headers=a,json={})
        with sqlite3.connect(self.path/'db.sqlite') as c:c.execute("UPDATE rides SET status='cancelled' WHERE id=?",(rid,))
        with patch('app.dispatch.time.time',return_value=time.time()+31):self.assertEqual(self.state(a)['offers'],[])
    def test_nurlat_sides_and_admin_validation(self):
        cfg=json.loads((Path(__file__).parents[1]/'app/dispatch_nurlat.json').read_text())
        for lat,lon,expected in [(54.43,50.805,'center'),(54.419,50.805,'railway'),(54.438,50.84,'railway'),(54.438,50.82,'center')]:self.assertEqual(region_at(cfg,{'latitude':lat,'longitude':lon}),expected)
        cfg=self.enable();self.assertEqual(self.client.put('/admin-api/dispatch',headers=self.admin,json={'revision':0,'config':cfg}).status_code,409)
        cfg['regions'][1]['ring']=cfg['regions'][0]['ring'];self.assertEqual(self.client.put('/admin-api/dispatch',headers=self.admin,json={'revision':1,'config':cfg}).status_code,422)
        self.assertEqual(self.client.put('/admin-api/dispatch',json={'revision':1,'config':cfg}).status_code,403)

class ExemptionTests(unittest.TestCase):
    setUp=f.FleetTests.setUp
    tearDown=f.FleetTests.tearDown
    def test_admin_only_reversible_override_does_not_forge_approval(self):
        url='/admin-api/drivers/'+self.drivers[0]['id']+'/photo-exemption'
        self.assertEqual(self.client.post(url,json={'enabled':True,'revision':1}).status_code,403)
        self.assertFalse(self.client.get('/driver/v1/state',headers=self.h).json()['can_accept_orders'])
        r=self.client.post(url,headers=self.admin,json={'enabled':True,'revision':1});self.assertEqual(r.status_code,200,r.text)
        s=self.client.get('/driver/v1/state',headers=self.h).json();self.assertTrue(s['can_accept_orders']);self.assertTrue(s['photo_exempt']);self.assertIsNone(s['photo_check'])
        self.assertEqual(self.client.post(url,headers=self.admin,json={'enabled':False,'revision':1}).status_code,409)
        self.assertEqual(self.client.post(url,headers=self.admin,json={'enabled':False,'revision':2}).status_code,200)
        self.assertFalse(self.client.get('/driver/v1/state',headers=self.h).json()['can_accept_orders'])
    def test_legacy_extra_photos_do_not_block_front_only_submission(self):
        check=self.client.post('/driver/v1/photo-checks',headers=self.h,json={'kind':'car'}).json();self.assertEqual(check['required_slots'],['front'])
        for n,slot in enumerate(['front','right']):
            self.assertEqual(self.client.put('/driver/v1/photo-checks/'+check['id']+'/photos/'+slot,headers=self.h,content=f.FleetTests.image(self,n)).status_code,200)
        r=self.client.post('/driver/v1/photo-checks/'+check['id']+'/submit',headers=self.h);self.assertEqual(r.status_code,200,r.text);self.assertEqual(len(r.json()['photos']),2)
