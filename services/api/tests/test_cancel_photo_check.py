import unittest
import test_fleet as fleet_test

class CancelTests(unittest.TestCase):
    setUp=fleet_test.FleetTests.setUp
    tearDown=fleet_test.FleetTests.tearDown
    image=fleet_test.FleetTests.image
    start=fleet_test.FleetTests.start
    complete=fleet_test.FleetTests.complete
    def cancel(self,c,headers=None,version=None):
        return self.client.post('/admin-api/photo-checks/'+c['id']+'/cancel',headers=self.admin if headers is None else headers,json={'version':c['version'] if version is None else version})
    def approve(self):
        c=self.complete()
        r=self.client.post('/admin-api/photo-checks/'+c['id']+'/review',headers=self.admin,json={'version':c['version'],'decision':'approved'})
        self.assertEqual(r.status_code,200);return r.json()
    def state(self):return self.client.get('/driver/v1/state',headers=self.h).json()
    def test_cancelling_recheck_restores_approval_and_preserves_history(self):
        approved=self.approve();new=self.start()
        self.assertFalse(self.state()['can_accept_orders'])
        r=self.cancel(new);self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['status'],'cancelled')
        state=self.state();self.assertTrue(state['can_accept_orders']);self.assertEqual(state['photo_check']['id'],approved['id'])
        latest=self.client.get('/driver/v1/photo-check',headers=self.h).json();self.assertEqual(latest['id'],approved['id'])
        history=self.client.get('/admin-api/photo-checks').json();self.assertTrue(any(c['id']==new['id'] and c['status']=='cancelled' for c in history))
        again=self.start();self.assertNotEqual(again['id'],new['id'])
    def test_cancel_first_car_does_not_bypass_initial_approval(self):
        c=self.start();self.assertEqual(self.cancel(c).status_code,200)
        self.assertFalse(self.state()['can_accept_orders']);self.assertIsNone(self.state()['photo_check'])
        self.assertIsNone(self.client.get('/driver/v1/photo-check',headers=self.h).json())
    def test_selfie_cancel_restores_access_and_rejects_late_upload(self):
        self.approve()
        c=self.client.post('/admin-api/drivers/'+self.drivers[0]['id']+'/photo-check',headers=self.admin,json={'kind':'selfie'}).json()
        self.assertFalse(self.state()['can_accept_orders']);self.assertEqual(self.cancel(c).status_code,200)
        self.assertTrue(self.state()['can_accept_orders']);self.assertIsNone(self.state()['selfie_check'])
        self.assertIsNone(self.client.get('/driver/v1/photo-check?kind=selfie',headers=self.h).json())
        self.assertEqual(self.client.put('/driver/v1/photo-checks/'+c['id']+'/photos/selfie',headers=self.h,content=self.image()).status_code,409)
    def test_pending_cancel_keeps_photos_and_stale_review_fails(self):
        c=self.complete();self.assertEqual(self.cancel(c).status_code,200)
        self.assertEqual(self.client.get('/admin-api/photo-checks/'+c['id']+'/photos/front').status_code,200)
        self.assertEqual(self.client.post('/driver/v1/photo-checks/'+c['id']+'/submit',headers=self.h).status_code,409)
        self.assertEqual(self.client.post('/admin-api/photo-checks/'+c['id']+'/review',headers=self.admin,json={'version':c['version'],'decision':'approved'}).status_code,409)
    def test_admin_csrf_version_and_completed_check_protected(self):
        c=self.start();self.assertEqual(self.cancel(c,{}).status_code,403)
        self.assertEqual(self.cancel(c,version=c['version']+1).status_code,409)
        self.client.cookies.clear();self.assertEqual(self.cancel(c,self.h).status_code,401)
    def test_approved_check_cannot_be_cancelled(self):
        self.assertEqual(self.cancel(self.approve()).status_code,409)
