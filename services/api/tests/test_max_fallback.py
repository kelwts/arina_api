import os,sqlite3,time,unittest,concurrent.futures
from unittest.mock import patch
import test_drivers as helpers

class MaxFallbackTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'EDU_MAX_FALLBACK_SINCE':'1'});self.env.start()
        self.t=helpers.DriverTests();self.t.setUp();self.c=self.t.client;self.ops=self.t.ops
        self.profile={'name':'Бот водитель','car':'Логан','plate':'А123АА'}
    def tearDown(self):self.t.tearDown();self.env.stop()
    def ride(self,age=61):
        r,_=self.t.order()
        with sqlite3.connect(self.t.db) as c:c.execute('UPDATE rides SET created=? WHERE id=?',(time.time()-age,r['id']))
        return r
    def request(self,rid,action,uid=11):
        data={'driver_uid':uid}
        if action=='offer':data['profile']=self.profile
        return self.c.post('/ops/max-fallback/'+rid+'/'+action,headers=self.ops,json=data)
    def test_minute_boundary_and_no_anonymous_access(self):
        r=self.ride(59)
        self.assertEqual(self.c.get('/ops/max-fallback').status_code,403)
        self.assertEqual(self.c.get('/ops/max-fallback',headers=self.ops).json()['rows'],[])
        self.assertEqual(self.request(r['id'],'offer').status_code,409)
        with sqlite3.connect(self.t.db) as c:c.execute('UPDATE rides SET created=? WHERE id=?',(time.time()-60.01,r['id']))
        self.assertEqual(len(self.c.get('/ops/max-fallback',headers=self.ops).json()['rows']),1)
        self.assertEqual(self.request(r['id'],'offer').status_code,200)
    def test_handoff_keeps_one_ride_and_drivers_cannot_accept_twice(self):
        h=self.t.driver();self.t.gps(h);self.c.post('/driver/v1/availability',headers=h,json={'online':True})
        r=self.ride();first=self.request(r['id'],'offer');self.assertEqual(first.status_code,200,first.text)
        self.assertNotIn('passenger',first.json())
        self.assertEqual(self.request(r['id'],'offer').json()['max_offer']['id'],first.json()['max_offer']['id'])
        self.assertEqual(self.request(r['id'],'offer',22).status_code,409)
        self.assertEqual(self.c.post('/driver/v1/rides/'+r['id']+'/accept',headers=h,json={}).status_code,409)
        self.assertEqual(self.c.get('/driver/v1/state',headers=h).json()['offers'],[])
        accepted=self.request(r['id'],'accept');self.assertEqual(accepted.status_code,200,accepted.text)
        self.assertEqual(accepted.json()['passenger']['phone'],'+79990000001')
        self.assertEqual(self.request(r['id'],'accept',22).status_code,409)
        self.assertEqual(self.request(r['id'],'accept').json()['status'],'assigned')
        for action,status in [('arrive','arrived'),('start','in_progress'),('complete','completed')]:
            result=self.request(r['id'],action);self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.c.get('/v1/rides/'+r['id'],headers=self.t.headers).json()['status'],status)
        with sqlite3.connect(self.t.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM rides').fetchone()[0],1)
    def test_cancellation_and_expired_offer_cannot_be_accepted(self):
        r=self.ride();self.request(r['id'],'offer')
        with sqlite3.connect(self.t.db) as c:c.execute('UPDATE max_fallback_offers SET expires=?',(time.time()-1,))
        self.assertEqual(self.request(r['id'],'accept').status_code,409)
        self.assertEqual(self.request(r['id'],'offer').status_code,409)
        self.assertEqual(self.request(r['id'],'offer',22).status_code,200)
        self.c.post('/v1/rides/'+r['id']+'/cancel',headers=self.t.headers,json={})
        self.assertEqual(self.request(r['id'],'accept',22).status_code,409)
    def test_app_accept_racing_handoff_has_exactly_one_winner(self):
        h=self.t.driver();self.t.gps(h);self.c.post('/driver/v1/availability',headers=h,json={'online':True})
        r=self.ride()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            a=pool.submit(self.c.post,'/driver/v1/rides/'+r['id']+'/accept',headers=h,json={})
            b=pool.submit(self.request,r['id'],'offer')
            self.assertEqual(sorted([a.result().status_code,b.result().status_code]),[200,409])
    def test_pre_enable_orders_are_not_sent_and_disabled_channel_does_not_stop_app(self):
        r=self.ride()
        with patch.dict(os.environ,{'EDU_MAX_FALLBACK_SINCE':str(time.time())}):
            self.assertEqual(self.request(r['id'],'offer').status_code,409)
        with patch.dict(os.environ,{'EDU_MAX_FALLBACK_SINCE':'0'}):
            self.assertFalse(self.c.get('/ops/max-fallback',headers=self.ops).json()['enabled'])
            self.assertEqual(self.request(r['id'],'offer').status_code,409)
