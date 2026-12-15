import time
from unittest.mock import patch
from test_passenger import PassengerTests

class DriverTests(PassengerTests):
    def driver(self,name='Иван',approved=True):
        response=self.client.post('/ops/drivers',headers=self.ops,json={'name':name,'phone':'+79990000002','car':'Lada','plate':'A001AA'})
        self.assertEqual(response.status_code,201,response.text)
        if approved:
            import sqlite3,json
            with sqlite3.connect(self.db) as c:
                c.execute("INSERT INTO driver_details(driver_id,experience_since) VALUES(?,2016)",(response.json()['id'],))
                c.execute("INSERT INTO photo_checks(id,driver_id,status,profile,created) VALUES(?,?,'approved',?,?)",(response.json()['id'],response.json()['id'],'{}',time.time()))
            c.close()
        h={'Authorization':'Bearer '+response.json()['token']}
        self.assertEqual(self.client.post('/driver/v1/login',json={'token':response.json()['token']}).status_code,200)
        return h
    def gps(self,h,age=0):
        return self.client.post('/driver/v1/location',headers=h,json={'latitude':.2,'longitude':.2,'measured_at':time.time()-age,'accuracy':10})
    def test_real_driver_assignment_and_ownership(self):
        a,b=self.driver(),self.driver('Другой')
        self.assertEqual(self.client.post('/driver/v1/availability',headers=a,json={'online':True}).status_code,409)
        for h in [a,b]:
            self.assertEqual(self.gps(h).status_code,200)
            self.assertEqual(self.client.post('/driver/v1/availability',headers=h,json={'online':True}).status_code,200)
        r,_=self.order()
        self.assertEqual(len(self.client.get('/driver/v1/state',headers=a).json()['offers']),1)
        url='/driver/v1/rides/'+r['id']
        self.assertEqual(self.client.post(url+'/accept',headers=a,json={}).status_code,200)
        self.assertEqual(self.client.post(url+'/accept',headers=b,json={}).status_code,409)
        self.assertEqual(self.client.post(url+'/start',headers=b,json={}).status_code,403)
        self.assertEqual(self.client.post(url+'/start',headers=a,json={}).status_code,409)
        for action,status in [('arrive','arrived'),('start','in_progress'),('complete','completed')]:
            response=self.client.post(url+'/'+action,headers=a,json={})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['status'],status)
            self.assertEqual(self.client.post(url+'/'+action,headers=a,json={}).status_code,200)
    def test_eta_uses_road_time_and_excludes_stale_gps(self):
        h=self.driver();self.gps(h)
        self.client.post('/driver/v1/availability',headers=h,json={'online':True})
        with patch('app.drivers.road_route',return_value={'eta_seconds':245,'geometry':[[.2,.2],[.1,.1]]}):
            response=self.client.post('/v1/availability',headers=self.headers,json=self.route['origin']).json()
            self.assertEqual(response['eta_seconds'],245)
        with patch('app.drivers.time.time',return_value=time.time()+60):
            response=self.client.post('/v1/availability',headers=self.headers,json=self.route['origin']).json()
            self.assertEqual(response['available_drivers'],0)
            self.assertIsNone(response['eta_seconds'])
        self.assertEqual(self.gps(h,age=100).status_code,422)
    def test_name_persists_without_phone_identity_recovery(self):
        data=self.client.post('/v1/sessions',json={'phone':'+79990000001','name':'Анна'}).json()
        self.assertEqual(data['name'],'Анна')
        self.assertNotEqual(data['token'],self.headers['Authorization'][7:])
    def test_median_eta_considers_every_available_driver(self):
        drivers=[self.driver(str(i)) for i in range(8)]
        for h in drivers:
            self.gps(h)
            self.client.post('/driver/v1/availability',headers=h,json={'online':True})
        with patch('app.drivers.road_times',return_value=[60,120,180,240,240,300,360,480]) as routes:
            result=self.client.post('/v1/availability',headers=self.headers,json=self.route['origin']).json()
            self.assertEqual(result['eta_seconds'],240)
            self.assertEqual(result['sample_drivers'],8)
            self.assertEqual(len(routes.call_args.args[0]),8)
        # A driver assigned to another ride is excluded from pre-order ETA.
        r,_=self.order()
        self.client.post('/driver/v1/rides/'+r['id']+'/accept',headers=drivers[0],json={})
        with patch('app.drivers.road_times',return_value=[120]*7) as routes:
            self.client.post('/v1/availability',headers=self.headers,json=self.route['origin'])
            self.assertEqual(len(routes.call_args.args[0]),7)
    def test_driver_profile_real_rating_only(self):
        h=self.driver('Макарий')
        result=self.client.get('/driver/v1/state',headers=h).json()
        self.assertEqual(result['profile']['name'],'Макарий')
        self.assertIsNone(result['profile']['rating'])
        self.assertEqual(result['profile']['rating_count'],0)
        self.gps(h);self.client.post('/driver/v1/availability',headers=h,json={'online':True})
        r,_=self.order();url='/driver/v1/rides/'+r['id']
        for action in ['accept','arrive','start','complete']:self.client.post(url+'/'+action,headers=h,json={})
        self.client.post('/v1/rides/'+r['id']+'/rating',headers=self.headers,json={'stars':4})
        profile=self.client.get('/driver/v1/state',headers=h).json()['profile']
        self.assertEqual(profile['rating'],4)
        self.assertEqual(profile['rating_count'],1)

    def test_wait_clock_survives_refresh_and_freezes_at_start(self):
        h=self.driver();self.gps(h)
        self.client.post('/driver/v1/availability',headers=h,json={'online':True})
        rid=self.order()[0]['id'];url='/driver/v1/rides/'+rid
        self.client.post(url+'/accept',headers=h,json={})
        clock=time.time()
        with patch('app.waiting.time.time',return_value=clock):
            first=self.client.post(url+'/arrive',headers=h,json={}).json()
        self.assertEqual(first['arrived_at'],clock)
        self.assertEqual(first['free_wait_seconds'],300)
        for seconds,fee in [(299,0),(300,0),(301,5),(360,5),(361,10)]:
            with patch('app.waiting.time.time',return_value=clock+seconds):
                result=self.client.get('/v1/rides/'+rid,headers=self.headers).json()
                driver=self.client.get('/driver/v1/state',headers=h).json()['ride']
                repeated=self.client.post(url+'/arrive',headers=h,json={}).json()
            self.assertEqual(result['wait_fee_rub'],fee)
            self.assertEqual(driver['wait_fee_rub'],fee)
            self.assertEqual(result['price_rub'],first['base_price_rub']+fee)
            self.assertEqual(repeated['arrived_at'],clock)
        with patch('app.waiting.time.time',return_value=clock+361):
            started=self.client.post(url+'/start',headers=h,json={}).json()
        with patch('app.waiting.time.time',return_value=clock+900):
            frozen=self.client.get('/v1/rides/'+rid,headers=self.headers).json()
        self.assertEqual(started['wait_fee_rub'],10)
        self.assertEqual(frozen['wait_fee_rub'],10)
        self.assertEqual(frozen['waiting_ended_at'],clock+361)
