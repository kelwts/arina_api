import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient
from app.admin import password_hash
from app.passenger import create_app
from app.pricing import Config,calculate,seed,time_band,validate_config

def ring(x,y,w=.15):return [[x,y],[x+w,y],[x+w,y+w],[x,y+w],[x,y]]
def zone(cfg,name,x,y,**extra):
    z=next(t.copy() for t in cfg['catalog'] if t['name']==name)
    z['ring']=ring(x,y);z.update(extra);cfg['zones'].append(z);return z

class PricingTests(unittest.TestCase):
    def setUp(self):
        self.cfg=seed();self.city=zone(self.cfg,'Нурлат — город',0,0,ring=ring(0,0,10))
        self.sugar=zone(self.cfg,'Сахарный',1,1)
        self.rail=zone(self.cfg,'ЖД',2,1)
        self.afghan=zone(self.cfg,'Афганский',3,1)
        self.tarn=zone(self.cfg,'Тарн-варн',4,1)
        self.village=zone(self.cfg,'Мамыково Степное',20,20)
    def quote(self,a,b,band='day',**kw):return calculate(self.cfg,a,b,band,**kw)
    def test_exact_time_boundaries_moscow(self):
        for hour,expected in [(0,'night'),(4,'night'),(5,'day'),(19,'day'),(20,'evening'),(23,'evening')]:
            self.assertEqual(time_band(datetime(2026,10,11,hour,tzinfo=ZoneInfo('Europe/Moscow'))),expected)
        self.assertEqual(time_band(datetime(2026,10,11,17,tzinfo=ZoneInfo('UTC'))),'evening')
    def test_city_district_and_internal_prices(self):
        self.assertEqual([self.quote((.1,.1),(.2,.2),b)['price_rub'] for b in ['day','evening','night']],[150,170,190])
        self.assertEqual([self.quote((1.01,1.01),(1.02,1.02),b)['price_rub'] for b in ['day','evening','night']],[180,200,200])
        self.assertEqual(self.quote((1.01,1.01),(.1,.1))['price_rub'],200)
        self.assertEqual(self.quote((1.01,1.01),(2.01,1.01))['price_rub'],200)
    def test_special_pairs_and_reversal(self):
        for a,b,values in [((3.01,1.01),(1.01,1.01),[220,240,260]),((4.01,1.01),(1.01,1.01),[220,240,260]),((4.01,1.01),(.1,.1),[190,210,230])]:
            for band,price in zip(['day','evening','night'],values):
                self.assertEqual(self.quote(a,b,band)['price_rub'],price)
                self.assertEqual(self.quote(b,a,band)['price_rub'],price)
    def test_villages_roundtrip_prepayment_and_overlay(self):
        self.assertEqual([self.quote((.1,.1),(20.01,20.01),b)['price_rub'] for b in ['day','evening','night']],[450,550,650])
        result=self.quote((.1,.1),(20.01,20.01),roundtrip=True)
        self.assertEqual(result['price_rub'],900);self.assertTrue(result['prepayment'])
        zone(self.cfg,'Промзона Афганский: рынок пиломатериалов — Карат',3,1)
        self.assertEqual(self.quote((3.01,1.01),(3.02,1.02))['price_rub'],220)
        self.assertEqual(self.quote((3.01,1.01),(1.01,1.01))['price_rub'],240)
    def test_pair_override_and_km_without_fake_distance(self):
        self.cfg['route_prices']=[{'origin':self.sugar['id'],'destination':self.afghan['id'],'prices':{'day':333,'evening':444,'night':555}}]
        self.assertEqual(self.quote((1.01,1.01),(3.01,1.01))['price_rub'],333)
        distance=zone(self.cfg,'Аксумла',30,30,category='distance')
        with self.assertRaises(ValueError):self.quote((.1,.1),(30.01,30.01))
        self.assertEqual(self.quote((.1,.1),(30.01,30.01),'night',distance_km=10.1)['price_rub'],404)
    def test_invalid_geometry_and_unknown_routes_blocked(self):
        validate_config(Config.model_validate(self.cfg))
        with self.assertRaises(ValueError):self.quote((90,80),(90.1,80))
        self.cfg['zones'][1]['ring']=[[1,1],[2,2],[1,2],[2,1],[1,1]]
        with self.assertRaises(ValueError):validate_config(Config.model_validate(self.cfg))

class AdminTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'EDU_ADMIN_PASSWORD_HASH':password_hash('test-admin-password'),'EDU_ADMIN_ORIGIN':'https://testserver','EDU_ADMIN_SECURE_COOKIE':'1'})
        self.env.start()
        self.app=create_app(str(self.path/'db.sqlite3'),str(self.path/'absent.json'),'op'*32)
        self.client=TestClient(self.app,base_url='https://testserver')
        response=self.client.post('/admin-api/login',headers={'Origin':'https://testserver'},json={'password':'test-admin-password'})
        self.assertEqual(response.status_code,200,response.text)
        self.headers={'Origin':'https://testserver','X-CSRF-Token':response.json()['csrf']}
    def tearDown(self):self.env.stop();self.tmp.cleanup()
    def test_auth_cookie_csrf_and_login_throttle(self):
        response=self.client.get('/admin-api/session');self.assertEqual(response.status_code,200)
        outsider=TestClient(self.app,base_url='https://testserver')
        self.assertEqual(outsider.get('/admin-api/pricing').status_code,401)
        self.assertEqual(self.client.post('/admin-api/pricing/publish',json={'revision':0}).status_code,403)
        self.assertEqual(self.client.post('/admin-api/pricing/publish',headers={**self.headers,'Origin':'https://evil.example'},json={'revision':0}).status_code,403)
        for _ in range(10):self.assertEqual(outsider.post('/admin-api/login',headers={'Origin':'https://testserver'},json={'password':'wrong'}).status_code,401)
        self.assertEqual(outsider.post('/admin-api/login',headers={'Origin':'https://testserver'},json={'password':'wrong'}).status_code,429)
    def test_new_intercity_city_is_draft_only_until_published(self):
        state=self.client.get('/admin-api/pricing').json();cfg=state['config']
        cfg['intercity_cities']=[{'id':'custom-test','name':'Тестовый город','latitude':55.5,'longitude':48.5}]
        cfg['zones']=[{'id':'intercity-custom-test','name':'Тестовый город · Центр','category':'village','priority':800,'prices':None,'ring':ring(48.4,55.4), 'intercity_city_id':'custom-test','intercity_point_name':'Центр'}]
        saved=self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':state['revision'],'config':cfg})
        self.assertEqual(saved.status_code,200,saved.text)
        # This fixture has no pricing file; provide an empty published baseline.
        (self.path/'absent.json').write_text(json.dumps({'zones':[]}))
        self.assertNotIn('custom-test',[c['id'] for c in self.client.get('/v1/intercity').json()['rows']])
        published=self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':saved.json()['revision']})
        self.assertEqual(published.status_code,200,published.text)
        self.assertIn('custom-test',[c['id'] for c in self.client.get('/v1/intercity').json()['rows']])
        self.assertEqual(self.client.get('/admin-api/pricing').json()['config']['intercity_cities'][0]['name'],'Тестовый город')
        stale=self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':state['revision'],'config':cfg})
        self.assertEqual(stale.status_code,409)

    def test_save_publish_atomic_quote_and_revision_conflict(self):
        current=self.client.get('/admin-api/pricing').json();self.assertEqual(len(current['config']['catalog']),78)
        cfg=current['config'];zone(cfg,'Нурлат — город',0,0)
        save=self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':0,'config':cfg})
        self.assertEqual(save.status_code,200,save.text)
        self.assertFalse(self.client.get('/health').json()['pricing_configured'])
        self.assertEqual(self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':0,'config':cfg}).status_code,409)
        publish=self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':1})
        self.assertEqual(publish.status_code,200,publish.text)
        self.assertEqual(self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':1}).status_code,200)
        self.assertTrue(self.client.get('/health').json()['pricing_configured'])
        session=self.client.post('/v1/sessions',json={'phone':'+79990000001'}).json()
        route={'origin':{'latitude':.01,'longitude':.01,'label':'A'},'destination':{'latitude':.02,'longitude':.02,'label':'B'}}
        quote=self.client.post('/v1/quotes',headers={'Authorization':'Bearer '+session['token']},json=route)
        self.assertEqual(quote.status_code,200,quote.text);self.assertIn(quote.json()['price_rub'],[150,170,190])
        cfg['zones'][0]['prices']['day']=999
        self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':1,'config':cfg})
        self.assertEqual(self.client.get('/admin-api/pricing/history').json()[0]['revision'],1)
        restored=self.client.post('/admin-api/pricing/restore',headers=self.headers,json={'revision':2,'source_revision':1})
        self.assertEqual(restored.status_code,200);self.assertEqual(restored.json()['config']['zones'][0]['prices']['day'],150)
    def test_new_publication_updates_same_passenger_without_new_login(self):
        cfg=self.client.get('/admin-api/pricing').json()['config']
        z=zone(cfg,'Нурлат — город',0,0)
        z['prices']={'day':140,'evening':140,'night':140}
        self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':0,'config':cfg})
        self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':1})
        token=self.client.post('/v1/sessions',json={'phone':'+79990000001','name':'Анна'}).json()['token']
        auth={'Authorization':'Bearer '+token}
        route={'origin':{'latitude':.01,'longitude':.01,'label':'A'},'destination':{'latitude':.02,'longitude':.02,'label':'B'}}
        first=self.client.post('/v1/quotes',headers=auth,json=route).json()
        self.assertEqual(first['price_rub'],140)
        ride=self.client.post('/v1/rides',headers={**auth,'Idempotency-Key':'publication-test'},json={'quote_id':first['id']}).json()
        z['prices']={'day':180,'evening':180,'night':180}
        self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':1,'config':cfg})
        self.assertEqual(self.client.post('/v1/quotes',headers=auth,json=route).json()['price_rub'],140)
        self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':2})
        self.assertEqual(self.client.post('/v1/quotes',headers=auth,json=route).json()['price_rub'],180)
        self.assertEqual(self.client.get('/v1/rides/'+ride['id'],headers=auth).json()['price_rub'],140)

    def test_check_uses_saved_draft_and_no_unpublished_price(self):
        cfg=self.client.get('/admin-api/pricing').json()['config']
        zone(cfg,'Нурлат — город',0,0);zone(cfg,'Мамыково Степное',20,20)
        self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':0,'config':cfg})
        payload={'origin':{'latitude':.01,'longitude':.01},'destination':{'latitude':20.01,'longitude':20.01},'band':'night','roundtrip':True}
        checked=self.client.post('/admin-api/pricing/check',headers=self.headers,json=payload)
        self.assertEqual(checked.status_code,200,checked.text);self.assertEqual(checked.json()['price_rub'],1300)
        self.assertTrue(checked.json()['prepayment'])
        self.assertFalse(self.client.get('/health').json()['pricing_configured'])
    def test_local_settlement_search_distinguishes_mamykovo(self):
        response=self.client.get('/admin-api/places',params={'q':'Мамыково Степное'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertGreaterEqual(len(response.json()),3)
        self.assertTrue(all(p['source']=='GeoNames' for p in response.json()))
        self.assertTrue(any('Нурлатский район' in p['label'] for p in response.json()))
        self.assertTrue(any('Кошкинский район' in p['label'] for p in response.json()))

    def test_polygon_and_empty_publication_rejected(self):
        self.assertEqual(self.client.post('/admin-api/pricing/publish',headers=self.headers,json={'revision':0}).status_code,422)
        cfg=self.client.get('/admin-api/pricing').json()['config'];zone(cfg,'Нурлат — город',0,0,ring=[[0,0],[1,1],[0,1],[1,0],[0,0]])
        self.assertEqual(self.client.put('/admin-api/pricing/draft',headers=self.headers,json={'revision':0,'config':cfg}).status_code,422)

if __name__=='__main__':unittest.main()
