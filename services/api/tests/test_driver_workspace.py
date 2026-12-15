import unittest,time,sqlite3,json
from unittest.mock import patch
import test_fleet as fleet_test

class WorkspaceTests(unittest.TestCase):
    setUp=fleet_test.FleetTests.setUp
    tearDown=fleet_test.FleetTests.tearDown
    image=fleet_test.FleetTests.image
    start=fleet_test.FleetTests.start
    complete=fleet_test.FleetTests.complete
    def approve_car(self):
        x=self.complete()
        r=self.client.post('/admin-api/photo-checks/'+x['id']+'/review',headers=self.admin,json={'version':x['version'],'decision':'approved'})
        self.assertEqual(r.status_code,200,r.text)
    def order(self,method='transfer',key='workspace-trip'):
        self.path.joinpath('pricing.json').write_text(json.dumps({'zones':[{'id':'city','price_rub':140,'ring':[[0,0],[1,0],[1,1],[0,1],[0,0]]}]}))
        route={'origin':{'label':'А','latitude':.1,'longitude':.1},'destination':{'label':'Б','latitude':.8,'longitude':.8},'payment_method':method}
        q=self.client.post('/v1/quotes',headers=self.passenger,json=route)
        if method not in ('cash','transfer'):return q
        self.assertEqual(q.status_code,200,q.text)
        r=self.client.post('/v1/rides',headers={**self.passenger,'Idempotency-Key':key},json={'quote_id':q.json()['id']})
        self.assertEqual(r.status_code,201,r.text);return r.json()
    def accept(self,r):
        self.client.post('/driver/v1/location',headers=self.h,json={'latitude':.2,'longitude':.2,'measured_at':time.time(),'accuracy':10})
        self.client.post('/driver/v1/availability',headers=self.h,json={'online':True})
        response=self.client.post('/driver/v1/rides/'+r['id']+'/accept',headers=self.h,json={})
        self.assertEqual(response.status_code,200,response.text)
    def in_progress(self,r):
        self.accept(r);url='/driver/v1/rides/'+r['id']
        self.client.post(url+'/arrive',headers=self.h,json={})
        with sqlite3.connect(self.path/'db.sqlite') as c:c.execute('UPDATE rides SET arrived_at=? WHERE id=?',(time.time()-301,r['id']))
        c.close()
        self.assertEqual(self.client.post(url+'/start',headers=self.h,json={}).status_code,200)
    def test_receipt_is_manual_owned_idempotent_and_earnings_split(self):
        self.approve_car();r=self.order();self.assertEqual(r['payment_method'],'transfer')
        url='/driver/v1/rides/'+r['id']+'/settle'
        self.assertEqual(self.client.post(url,headers=self.h,json={'payment_method':'transfer'}).status_code,404)
        self.in_progress(r)
        self.assertEqual(self.client.post(url,headers=self.other,json={'payment_method':'transfer'}).status_code,404)
        self.assertEqual(self.client.post(url,headers=self.h,json={'payment_method':'cash'}).status_code,409)
        response=self.client.post(url,headers=self.h,json={'payment_method':'transfer'});self.assertEqual(response.status_code,200,response.text)
        paid=response.json();self.assertEqual(paid['price_rub'],145);self.assertIsNotNone(paid['payment_received_at']);self.assertEqual(paid['status'],'completed')
        second=self.client.post(url,headers=self.h,json={'payment_method':'transfer'}).json();self.assertEqual(second['payment_received_at'],paid['payment_received_at'])
        income=self.client.get('/driver/v1/earnings',headers=self.h).json()
        self.assertEqual(income['trip_count'],1);self.assertEqual(income['transfer_rub'],145);self.assertEqual(income['cash_rub'],0);self.assertEqual(income['received_transfer_rub'],145);self.assertEqual(income['unconfirmed_rub'],0)
        other=self.client.get('/driver/v1/earnings',headers=self.other).json();self.assertEqual(other['total_rub'],0)
        self.assertEqual(self.client.get('/driver/v1/state',headers=self.h).json()['profile']['completed_trips'],1)
    def test_completion_without_receipt_remains_unconfirmed(self):
        self.approve_car();r=self.order('cash');self.in_progress(r)
        url='/driver/v1/rides/'+r['id']
        x=self.client.post(url+'/complete',headers=self.h,json={}).json();self.assertIsNone(x['payment_received_at'])
        i=self.client.get('/driver/v1/earnings',headers=self.h).json();self.assertEqual(i['cash_rub'],145);self.assertEqual(i['unconfirmed_rub'],145);self.assertEqual(i['received_cash_rub'],0)
        self.client.post(url+'/settle',headers=self.h,json={'payment_method':'cash'})
        i=self.client.get('/driver/v1/earnings',headers=self.h).json();self.assertEqual(i['received_cash_rub'],145);self.assertEqual(i['trip_count'],1)
        self.assertEqual(self.order('card').status_code,422)
    def test_experience_required_and_future_year_rejected(self):
        self.approve_car()
        with sqlite3.connect(self.path/'db.sqlite') as c:c.execute('DELETE FROM driver_details WHERE driver_id=?',(self.drivers[0]['id'],))
        c.close()
        s=self.client.get('/driver/v1/state',headers=self.h).json();self.assertFalse(s['can_accept_orders']);self.assertFalse(s['profile']['profile_complete'])
        self.assertEqual(self.client.post('/driver/v1/profile',headers=self.h,json={'experience_since':2099}).status_code,422)
        self.assertEqual(self.client.post('/driver/v1/profile',headers=self.h,json={'experience_since':2010}).status_code,200)
        self.assertTrue(self.client.get('/driver/v1/state',headers=self.h).json()['can_accept_orders'])
    def test_parallel_selfie_check_and_avatar_are_private_until_selected(self):
        car=self.start()
        x=self.client.post('/admin-api/drivers/'+self.drivers[0]['id']+'/photo-check',headers=self.admin,json={'kind':'selfie'}).json()
        self.assertEqual(x['kind'],'selfie');self.assertNotEqual(x['id'],car['id'])
        self.assertEqual(self.client.put('/driver/v1/photo-checks/'+x['id']+'/photos/front',headers=self.h,content=self.image()).status_code,422)
        self.assertEqual(self.client.put('/driver/v1/photo-checks/'+x['id']+'/photos/selfie',headers=self.h,content=self.image()).status_code,200)
        pending=self.client.post('/driver/v1/photo-checks/'+x['id']+'/submit',headers=self.h).json();self.assertEqual(pending['status'],'pending')
        self.assertEqual(self.client.post('/driver/v1/avatar',headers=self.h,json={'check_id':x['id']}).status_code,409)
        self.client.post('/admin-api/photo-checks/'+x['id']+'/review',headers=self.admin,json={'version':pending['version'],'decision':'approved'})
        self.assertEqual(self.client.get('/driver/v1/avatar',headers=self.h).status_code,404)
        self.assertEqual(self.client.post('/driver/v1/avatar',headers=self.other,json={'check_id':x['id']}).status_code,409)
        self.assertEqual(self.client.post('/driver/v1/avatar',headers=self.h,json={'check_id':x['id']}).status_code,200)
        self.assertIn('no-store',self.client.get('/driver/v1/avatar',headers=self.h).headers['cache-control'])
        self.approve_car();r=self.order();self.accept(r)
        profile=self.client.get('/v1/rides/'+r['id']+'/driver-profile',headers=self.passenger);self.assertEqual(profile.status_code,200);self.assertEqual(profile.json()['experience_since'],2016)
        self.assertEqual(self.client.get('/v1/rides/'+r['id']+'/driver-avatar',headers=self.passenger).status_code,200)
        stranger=self.client.post('/v1/sessions',json={'phone':'+79990009999','name':'Чужой'}).json()['token']
        self.assertEqual(self.client.get('/v1/rides/'+r['id']+'/driver-avatar',headers={'Authorization':'Bearer '+stranger}).status_code,404)
        self.client.post('/admin-api/drivers/'+self.drivers[0]['id']+'/photo-check',headers=self.admin,json={'kind':'selfie'})
        self.assertFalse(self.client.get('/driver/v1/state',headers=self.h).json()['can_accept_orders'])
