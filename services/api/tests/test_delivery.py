import json,sqlite3,time,unittest
from unittest.mock import patch
import test_passenger as p
import test_dispatch as d
from app.delivery import Delivery,calculate_delivery

class DeliveryPricingTests(unittest.TestCase):
    session=p.PassengerTests.session
    setUp=p.PassengerTests.setUp
    tearDown=p.PassengerTests.tearDown
    def configure(self):
        data=json.loads(self.pricing.read_text())
        data['services']=[{'id':'delivery','name':'Доставка','prices':{'day':220,'evening':220,'night':220}}, {'id':'shopping','name':'Покупки','prices':{'day':400,'evening':450,'night':450}}]
        self.pricing.write_text(json.dumps(data))
        return data
    def details(self,**changes):return {'kind':'parcel','description':'Документы','recipient_phone':'+79990000003','recipient_name':'Получатель','to_door':False,'comment':'Позвоните у входа',**changes}
    def test_quote_stores_delivery_and_uses_published_price(self):
        self.configure();details=self.details(to_door=True)
        q=self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'delivery':details})
        self.assertEqual(q.status_code,200,q.text);self.assertEqual(q.json()['price_rub'],320)
        r=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'delivery-request'},json={'quote_id':q.json()['id']})
        self.assertEqual(r.status_code,201,r.text);self.assertEqual(r.json()['delivery'],details)
        self.assertIn('ДОСТАВКА',r.json()['options']['comment'])
        self.assertNotIn(details['recipient_phone'],r.json()['options']['comment'])
    def test_validation_and_capability_endpoint(self):
        self.configure()
        data=self.client.get('/v1/delivery/options').json();self.assertTrue(data['enabled']);self.assertEqual(len(data['kinds']),3)
        for details in [self.details(description='   '),self.details(recipient_phone='bad'),self.details(kind='unknown')]:
            self.assertEqual(self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'delivery':details}).status_code,422)
    def test_service_missing_and_intercity_never_use_city_price(self):
        self.assertEqual(self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'delivery':self.details()}).status_code,409)
        cfg=self.configure()
        with self.assertRaises(ValueError):calculate_delivery(cfg,{'is_intercity':True},Delivery(**self.details()))
        result=calculate_delivery(cfg,{'band':'night'},Delivery(**self.details(kind='shopping')))
        self.assertEqual(result['price_rub'],450)

    def test_area_rates_all_bands_and_metadata(self):
        cfg=self.configure()
        cfg['services'] += [
            {'id':'delivery_center','name':'Центр','prices':{'day':150,'evening':170,'night':190}},
            {'id':'delivery_district','name':'Район','prices':{'day':200,'evening':220,'night':240}}]
        cfg['services'][1]['prices']={'day':350,'evening':350,'night':350}
        self.pricing.write_text(json.dumps(cfg))
        for area,prices in [('center',[150,170,190]),('district',[200,220,240])]:
            data=Delivery(**self.details(area=area))
            for band,price in zip(['day','evening','night'],prices):
                self.assertEqual(calculate_delivery(cfg,{'band':band},data)['price_rub'],price)
        for band in ['day','evening','night']:
            self.assertEqual(calculate_delivery(cfg,{'band':band},Delivery(**self.details(kind='shopping')))['price_rub'],350)
        areas=self.client.get('/v1/delivery/options').json()['areas']
        self.assertEqual(areas[0]['prices']['night'],190)
        q=self.client.post('/v1/quotes',headers=self.headers,json={**self.route,'delivery':self.details(area='district')})
        self.assertEqual(q.status_code,200,q.text)
        ride=self.client.post('/v1/rides',headers={**self.headers,'Idempotency-Key':'district-delivery'},json={'quote_id':q.json()['id']})
        self.assertEqual(ride.json()['delivery']['area'],'district')

class DeliveryDriverTests(d.DispatchTests):
    # Reuse the district/order fixtures, not inherited dispatch tests.
    def test_only_delivery_capable_driver_receives_and_contact_is_private(self):
        self.enable();old=self.driver(100);new=self.driver(800);rid=self.ride()
        details={'kind':'parcel','description':'Документы','recipient_phone':'+79990000003','to_door':True}
        with sqlite3.connect(self.path/'db.sqlite') as c:
            route=json.loads(c.execute('SELECT route FROM rides WHERE id=?',(rid,)).fetchone()[0]);route['delivery']=details
            c.execute('UPDATE rides SET route=? WHERE id=?',(json.dumps(route),rid))
        self.assertEqual(self.state(old)['offers'],[])
        self.assertEqual(self.client.post('/driver/v1/rides/'+rid+'/accept',headers=old,json={}).status_code,409)
        h={**new,'X-Arina-Features':'delivery-v1'}
        offers=self.client.get('/driver/v1/state',headers=h).json()['offers'];self.assertEqual(len(offers),1)
        self.assertNotIn('recipient_phone',offers[0]['delivery'])
        r=self.client.post('/driver/v1/rides/'+rid+'/accept',headers=h,json={})
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['delivery']['recipient_phone'],details['recipient_phone'])
        for action,status in [('arrive','arrived'),('start','in_progress'),('complete','completed')]:
            r=self.client.post('/driver/v1/rides/'+rid+'/'+action,headers=h,json={});self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['status'],status)
