import json,tempfile,unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app.passenger import create_app
from app.pricing import Config,calculate,validate_config

class IntercityTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.pricing=self.root/'prices.json'
  self.config={'zones':[
   {'id':'city','name':'Нурлат','category':'city','priority':1,'prices':{'day':140,'evening':160,'night':180},'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]]},
   {'id':'intercity-Q900','name':'Казань · межгород','category':'village','priority':800,'prices':{'day':4000,'evening':4500,'night':5000},'ring':[[49,55],[50,55],[50,56],[49,56],[49,55]]},
   {'id':'rkb','name':'Казань · РКБ','category':'village','priority':900,'prices':{'day':4200,'evening':4700,'night':5200},'ring':[[49.1,55.1],[49.2,55.1],[49.2,55.2],[49.1,55.2],[49.1,55.1]],'intercity_city_id':'Q900','intercity_point_name':'РКБ'}]}
  self.write();self.client=TestClient(create_app(str(self.root/'db.sqlite'),str(self.pricing),'x'*40));token=self.client.post('/v1/sessions',json={'phone':'79990000000'}).json()['token'];self.headers={'Authorization':'Bearer '+token}
  self.route={'origin':{'label':'Подача','latitude':.5,'longitude':.5},'destination':{'label':'Подменённое имя','latitude':55.15,'longitude':49.15,'tariff_zone_id':'rkb'}}
 def tearDown(self):self.tmp.cleanup()
 def write(self):self.pricing.write_text(json.dumps(self.config));validate_config(Config.model_validate(self.config))
 def test_real_intercity_order_without_prepayment_and_badge_persisted(self):
  q=self.client.post('/v1/quotes',headers=self.headers,json=self.route);self.assertEqual(q.status_code,200,q.text);self.assertIn(q.json()['price_rub'],[4200,4700,5200])
  r=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'intercity-1'},json={'quote_id':q.json()['id']});self.assertEqual(r.status_code,201,r.text);self.assertTrue(r.json()['is_intercity']);self.assertEqual(r.json()['destination']['label'],'Казань · РКБ')
  self.assertTrue(self.client.get('/ops/rides',headers={'Authorization':'Bearer '+'x'*40}).json()[0]['is_intercity'])
 def test_public_city_then_points_and_missing_price_blocks_quote(self):
  response=self.client.get('/v1/intercity');self.assertEqual(response.headers['cache-control'],'no-store');city=next(c for c in response.json()['rows'] if c['id']=='Q900');self.assertEqual([p['name'] for p in city['points']],['Центр','РКБ']);self.assertEqual(city['points'][1]['price'],4200)
  self.config['zones'][2]['prices']=None;self.write();r=self.client.post('/v1/quotes',headers=self.headers,json=self.route);self.assertEqual(r.status_code,409)
 def test_point_id_cannot_price_wrong_coordinates_or_city_order_as_intercity(self):
  self.route['destination']['latitude']=.8;self.route['destination']['longitude']=.8
  self.assertEqual(self.client.post('/v1/quotes',headers=self.headers,json=self.route).status_code,409)
  self.route['destination'].pop('tariff_zone_id');q=self.client.post('/v1/quotes',headers=self.headers,json=self.route);self.assertEqual(q.status_code,200)
  r=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'local-ride-1'},json={'quote_id':q.json()['id']});self.assertFalse(r.json()['is_intercity'])
 def test_normal_destination_search_contains_village_city_and_custom_points(self):
  village={'id':'mamy','name':'Мамыково Степное','category':'village','priority':910,'prices':{'day':450,'evening':450,'night':450},'ring':[[2,2],[3,2],[3,3],[2,3],[2,2]]}
  self.config['zones'].append(village);self.write()
  r=self.client.get('/v1/destinations');self.assertEqual(r.status_code,200);self.assertEqual(r.headers['cache-control'],'no-store')
  rows={p['id']:p for p in r.json()['rows']};self.assertNotIn('city',rows);self.assertEqual(rows['intercity-Q900']['label'],'Казань · центр');self.assertEqual(rows['rkb']['label'],'Казань · РКБ')
  self.route['destination']={**rows['mamy'],'tariff_zone_id':'mamy'};self.route['destination'].pop('id')
  q=self.client.post('/v1/quotes',headers=self.headers,json=self.route);self.assertEqual(q.status_code,200,q.text);self.assertEqual(q.json()['price_rub'],450)
 def test_chosen_point_price_wins_over_overlapping_zone(self):
  self.config['zones'][1]['priority']=950;self.write();price=calculate(self.config,(.5,.5),(49.15,55.15),band='day',destination_zone_id='rkb');self.assertEqual(price['price_rub'],4200)
 def test_custom_city_appears_with_its_points_without_apk_changes(self):
  self.config['intercity_cities']=[{'id':'custom-test','name':'Новый город','latitude':57.5,'longitude':48.5}]
  self.config['zones'].append({'id':'intercity-custom-test','name':'Новый город · Центр','category':'village','priority':810,'prices':None,'ring':[[48,57],[49,57],[49,58],[48,58],[48,57]],'intercity_city_id':'custom-test','intercity_point_name':'Центр'})
  self.write()
  city=next(c for c in self.client.get('/v1/intercity').json()['rows'] if c['id']=='custom-test')
  self.assertEqual(city['name'],'Новый город');self.assertEqual(city['region'],'Межгород');self.assertEqual(city['points'][0]['name'],'Центр');self.assertIsNone(city['points'][0]['price'])
  self.assertIn('intercity-custom-test',[p['id'] for p in self.client.get('/v1/destinations').json()['rows']])
  self.route['destination']={'label':'Новый город','latitude':57.5,'longitude':48.5,'tariff_zone_id':'intercity-custom-test'}
  self.assertEqual(self.client.post('/v1/quotes',headers=self.headers,json=self.route).status_code,409)
  self.config['zones'][-1]['prices']={'day':1234,'evening':1234,'night':1234};self.write()
  q=self.client.post('/v1/quotes',headers=self.headers,json=self.route);self.assertEqual(q.status_code,200,q.text);self.assertEqual(q.json()['price_rub'],1234)
 def test_custom_city_duplicate_names_ids_and_orphan_points_rejected(self):
  for item in [{'id':'custom-test','name':'Казань','latitude':57,'longitude':48}, {'id':'Q900','name':'Новый город','latitude':57,'longitude':48}, {'id':'custom-test','name':'   ','latitude':57,'longitude':48}]:
   self.config['intercity_cities']=[item]
   with self.assertRaises(ValueError):validate_config(Config.model_validate(self.config))
  self.config['intercity_cities']=[];self.config['zones'][2]['intercity_city_id']='missing'
  with self.assertRaises(ValueError):validate_config(Config.model_validate(self.config))
 def test_information_notice_does_not_create_unpriced_destinations(self):
  self.config['intercity_note']='Перевозки в ДНР и ЛНР. Стоимость согласовывается лично с водителем.';self.write()
  data=self.client.get('/v1/intercity').json()
  self.assertEqual(data['notice'],self.config['intercity_note'])
  self.assertFalse(any('ДНР' in c['name'] or 'ЛНР' in c['name'] for c in data['rows']))
