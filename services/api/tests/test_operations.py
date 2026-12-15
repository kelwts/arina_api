import json,sqlite3,time,unittest
import test_driver_workspace as workspace
from app.operations import fresh_position

class OperationsTests(unittest.TestCase):
    setUp=workspace.WorkspaceTests.setUp
    tearDown=workspace.WorkspaceTests.tearDown
    image=workspace.WorkspaceTests.image
    start=workspace.WorkspaceTests.start
    complete=workspace.WorkspaceTests.complete
    approve_car=workspace.WorkspaceTests.approve_car
    order=workspace.WorkspaceTests.order
    accept=workspace.WorkspaceTests.accept
    in_progress=workspace.WorkspaceTests.in_progress
    def test_journal_private_search_contacts_and_pagination(self):
        self.approve_car();ride=self.order();self.in_progress(ride)
        listing=self.client.get('/admin-api/trips?q=ПЕРВЫЙ&status=in_progress&limit=1').json()
        self.assertEqual(listing['total'],1);self.assertEqual(listing['items'][0]['id'],ride['id'])
        row=listing['items'][0];self.assertEqual(row['client']['phone'],'+79990000001');self.assertEqual(row['driver']['phone'],'+79990000002')
        self.assertEqual(self.client.get('/admin-api/trips?offset=1').json()['items'],[])
        self.assertEqual(self.client.get('/admin-api/trips?q=%').json()['total'],0)
        self.assertEqual(self.client.get('/admin-api/trips?status=invalid').status_code,422)
        self.assertEqual(self.client.get('/admin-api/trips?start=2026-10-15&end=2026-10-14').status_code,422)
        self.assertEqual(self.client.get('/admin-api/trips/unknown').status_code,404)
        raw=self.client.get('/admin-api/trips/'+ride['id']).text
        self.assertNotIn('token',raw);self.assertNotIn(self.drivers[0]['token'],raw)
        self.client.cookies.clear()
        for url in ['/admin-api/trips','/admin-api/trips/'+ride['id'],'/admin-api/overview']:
            self.assertEqual(self.client.get(url,headers=self.passenger).status_code,401)
    def test_actual_gps_and_completion_are_recorded_once(self):
        self.approve_car();ride=self.order();self.in_progress(ride)
        url='/admin-api/trips/'+ride['id'];start=self.client.get(url).json()
        self.assertIsNotNone(start['trip_started_at']);self.assertEqual(start['start_location']['latitude'],.2)
        pos={'latitude':.8,'longitude':.81,'measured_at':time.time(),'accuracy':10}
        with sqlite3.connect(self.path/'db.sqlite') as c:c.execute('UPDATE rides SET location=? WHERE id=?',(json.dumps(pos),ride['id']))
        settle='/driver/v1/rides/'+ride['id']+'/settle'
        self.assertEqual(self.client.post(settle,headers=self.h,json={'payment_method':'transfer'}).status_code,200)
        end=self.client.get(url).json();self.assertEqual(end['end_location']['longitude'],.81)
        self.assertEqual(end['wait_fee_rub'],5);self.assertEqual(end['price_rub'],145);self.assertFalse(end['completed_time_estimated'])
        self.client.post(settle,headers=self.h,json={'payment_method':'transfer'})
        self.assertEqual(self.client.get(url).json()['completed_at'],end['completed_at'])
        o=self.client.get('/admin-api/overview').json();self.assertEqual(o['today_completed'],1);self.assertEqual(o['today_total_rub'],145)
    def test_missing_or_stale_gps_is_not_invented(self):
        self.approve_car();ride=self.order();self.in_progress(ride)
        with sqlite3.connect(self.path/'db.sqlite') as c:
            c.execute('UPDATE rides SET location=?,trip_started_at=NULL,start_location=NULL WHERE id=?',(json.dumps({'latitude':.2,'longitude':.2,'measured_at':time.time()-600}),ride['id']))
        self.client.post('/driver/v1/rides/'+ride['id']+'/complete',headers=self.h,json={})
        row=self.client.get('/admin-api/trips/'+ride['id']).json()
        self.assertIsNone(row['end_location']);self.assertIsNone(row['trip_started_at']);self.assertEqual(row['origin']['label'],'А')
        self.assertIsNone(fresh_position({'latitude':float('nan'),'longitude':0,'measured_at':time.time()},time.time()))
    def test_cancelled_assignment_has_separate_effective_approval(self):
        self.approve_car();car=self.start()
        self.client.post('/admin-api/photo-checks/'+car['id']+'/cancel',headers=self.admin,json={'version':car['version']})
        rows=self.client.get('/admin-api/drivers').json();driver=next(r for r in rows if r['id']==self.drivers[0]['id'])
        self.assertEqual(driver['checks'][0]['status'],'cancelled');self.assertEqual(driver['effective_checks'][0]['status'],'approved');self.assertTrue(driver['can_accept_orders'])
