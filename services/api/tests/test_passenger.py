import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.passenger import create_app

OP='a'*40
class PassengerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=str(Path(self.tmp.name)/'rides.sqlite3')
        self.pricing=Path(self.tmp.name)/'pricing.json'
        # Synthetic coordinates, not Nurlat production zone boundaries.
        self.pricing.write_text(json.dumps({'zones':[{'id':'test','price_rub':140,'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]]}]}))
        self.app=create_app(self.db,str(self.pricing),OP)
        self.client=TestClient(self.app)
        self.headers=self.session('+79990000001')
        self.ops={'Authorization':'Bearer '+OP}
        self.route={'origin':{'label':'A','latitude':.1,'longitude':.1},'destination':{'label':'B','latitude':.8,'longitude':.8}}
    def tearDown(self): self.tmp.cleanup()
    def session(self,phone):
        response=self.client.post('/v1/sessions',json={'phone':phone})
        self.assertEqual(response.status_code,201)
        return {'Authorization':'Bearer '+response.json()['token']}
    def order(self,key='request-test-1'):
        q=self.client.post('/v1/quotes',headers=self.headers,json=self.route)
        self.assertEqual(q.status_code,200,q.text)
        r=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':key},json={'quote_id':q.json()['id']})
        self.assertEqual(r.status_code,201,r.text)
        return r.json(),q.json()
    def update(self,ride,status,**kwargs):
        return self.client.post('/ops/rides/'+ride['id'],headers=self.ops,json={'version':ride['version'],'status':status,**kwargs})
    def test_route_preview_requires_session_and_does_not_create_order(self):
        result = {'eta_seconds': 180, 'geometry': [[.1,.1],[.15,.3],[.8,.8]]}
        with patch('app.passenger.road_route', return_value=result) as router:
            self.assertEqual(self.client.post('/v1/route-preview',json=self.route).status_code,401)
            router.assert_not_called()
            response=self.client.post('/v1/route-preview',headers=self.headers,json=self.route)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json(),result)
            self.assertEqual(response.headers['cache-control'],'no-store')
            router.assert_called_once_with(self.route['origin'], self.route['destination'])
        self.assertEqual(self.client.get('/v1/rides',headers=self.headers).json(),[])
    def test_route_preview_never_fabricates_route_when_provider_fails(self):
        with patch('app.passenger.road_route', return_value=None):
            response=self.client.post('/v1/route-preview',headers=self.headers,json=self.route)
            self.assertEqual(response.status_code,503)
            self.assertNotIn('geometry',response.json())
        invalid={**self.route,'origin':{**self.route['origin'],'latitude':91}}
        self.assertEqual(self.client.post('/v1/route-preview',headers=self.headers,json=invalid).status_code,422)
    def test_trip_options_are_priced_persisted_and_visible_to_dispatch(self):
        self.pricing.write_text(json.dumps({'zones':[{'id':'test','name':'Город','category':'city','priority':0,'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]],'prices':{'day':150,'evening':170,'night':190}}]}))
        base=self.client.post('/v1/quotes',headers=self.headers,json=self.route).json()['price_rub']
        options={'child':True,'pet':True,'baggage':True,'store_stop':True,'comment':'Ребёнок 5 лет, подъезд 2'}
        q=self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'options':options})
        self.assertEqual(q.status_code,200,q.text)
        self.assertEqual(q.json()['price_rub'],base+100)
        r=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'with-options'},json={'quote_id':q.json()['id']})
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(r.json()['options'],options)
        self.assertEqual(self.client.get('/v1/rides/current',headers=self.headers).json()['options'],options)
        self.assertEqual(self.client.get('/ops/rides',headers=self.ops).json()[0]['options'],options)
        invalid=self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'options':{'price_rub':1}})
        self.assertEqual(invalid.status_code,422)
        oversized=self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'options':{'comment':'x'*501}})
        self.assertEqual(oversized.status_code,422)

    def test_manual_destination_survives_tariff_zone_and_reaches_driver(self):
        self.pricing.write_text(json.dumps({'zones':[{'id':'test','name':'АЗС Ирбис','category':'district','priority':0,'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]],'prices':{'day':350,'evening':370,'night':390}}]}))
        label='АЗС Ирбис, у въезда · место уточнить'
        route={**self.route,'destination':{**self.route['destination'],'label':label,'tariff_zone_id':'test'}}
        q=self.client.post('/v1/quotes',headers=self.headers,json=route)
        self.assertEqual(q.status_code,200,q.text)
        ride=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'manual-house'},json={'quote_id':q.json()['id']})
        self.assertEqual(ride.status_code,201,ride.text)
        self.assertEqual(ride.json()['destination']['label'],label)
        self.assertEqual(self.client.get('/ops/rides',headers=self.ops).json()[0]['destination']['label'],label)
        destinations=self.client.get('/v1/destinations').json()['rows']
        self.assertTrue(any(x['label']=='АЗС Ирбис' for x in destinations))

    def test_price_must_be_configured(self):
        self.pricing.unlink()
        response=self.client.post('/v1/quotes',headers=self.headers,json=self.route)
        self.assertEqual(response.status_code,409)
        self.assertIn('зоны',response.json()['detail'])
        self.assertIsNone(self.client.get('/v1/rides/current',headers=self.headers).json())
    def test_real_orders_persist_and_creation_is_idempotent(self):
        r,q=self.order()
        self.assertEqual(r['status'],'searching')
        repeated=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'request-test-1'},json={'quote_id':q['id']})
        self.assertEqual(repeated.json()['id'],r['id'])
        other=TestClient(create_app(self.db,str(self.pricing),OP))
        restored=other.get('/v1/rides/current',headers=self.headers).json()
        self.assertEqual(restored['id'],r['id'])
        self.assertIsNone(restored['driver'])
        self.assertEqual(restored['route_geometry'],[])
        self.assertEqual(self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'another-request'},json={'quote_id':q['id']}).status_code,409)
    def test_ownership_and_no_passenger_driver_controls(self):
        r,q=self.order()
        stranger=self.session('+79990000001')  # same phone does not recover another person's token
        self.assertEqual(self.client.get('/v1/rides/'+r['id'],headers=stranger).status_code,404)
        self.assertEqual(self.client.post('/v1/rides/'+r['id']+'/cancel',headers=stranger).status_code,404)
        self.assertEqual(self.client.post('/ops/rides/'+r['id'],headers=self.headers,json={'version':1,'status':'assigned'}).status_code,403)
        self.assertEqual(self.client.post('/v1/rides/'+r['id']+'/demo-transition',json={'status':'completed'}).status_code,404)
        self.assertEqual(self.client.get('/v1/rides',headers=stranger).json(),[])
    def test_authorized_driver_lifecycle_and_ratings(self):
        r,_=self.order()
        self.assertEqual(self.update(r,'completed').status_code,409)
        self.assertEqual(self.update(r,'assigned').status_code,422)
        response=self.update(r,'assigned',driver={'name':'Driver','car':'Car','plate':'A001'},
            location={'latitude':.2,'longitude':.2,'measured_at':time.time()},route=[[.2,.2],[.1,.1]],eta_seconds=100)
        self.assertEqual(response.status_code,200,response.text)
        assigned=response.json()
        self.assertEqual(self.update(r,'arrived').status_code,409) # old version
        arrived=self.update(assigned,'arrived').json()
        self.assertEqual(arrived['route_geometry'],[])
        self.assertEqual(self.client.post('/v1/rides/'+r['id']+'/rating',headers=self.headers,json={'stars':5}).status_code,409)
        started=self.update(arrived,'in_progress',route=[[.1,.1],[.8,.8]],eta_seconds=300).json()
        rating=self.client.post('/v1/rides/'+r['id']+'/rating',headers=self.headers,json={'stars':5})
        self.assertEqual(rating.status_code,200)
        self.assertEqual(self.client.post('/v1/rides/'+r['id']+'/cancel',headers=self.headers).status_code,409)
        done=self.update(rating.json(),'completed').json()
        self.assertEqual(done['status'],'completed')
        self.assertEqual(done['rating'],5)
        self.assertIsNone(self.client.get('/v1/rides/current',headers=self.headers).json())
        self.assertEqual(len(self.client.get('/v1/rides',headers=self.headers).json()),1)
    def test_stale_gps_and_bad_payload_are_rejected(self):
        r,_=self.order()
        self.assertEqual(self.update(r,'assigned',driver={'name':'D','car':'C','plate':'P'},location={'latitude':.2,'longitude':.2,'measured_at':time.time()-1000}).status_code,422)
        self.assertEqual(self.client.post('/v1/rides/'+r['id']+'/rating',headers=self.headers,json={'stars':6}).status_code,422)
        self.assertEqual(self.client.get('/v1/rides').status_code,401)
    def test_cancellation_is_persistent_and_repeatable(self):
        r,_=self.order()
        url='/v1/rides/'+r['id']+'/cancel'
        a=self.client.post(url,headers=self.headers)
        b=self.client.post(url,headers=self.headers)
        self.assertEqual(a.json()['status'],'cancelled')
        self.assertEqual(a.json()['version'],b.json()['version'])
        self.assertIsNone(self.client.get('/v1/rides/current',headers=self.headers).json())
