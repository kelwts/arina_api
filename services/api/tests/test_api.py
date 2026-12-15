import unittest
from fastapi.testclient import TestClient
from app.legacy_demo import app

class ApiTests(unittest.TestCase):
    def setUp(self): self.client = TestClient(app)
    def test_contract(self):
        payload = {'origin': 'home', 'destination': 'district'}
        self.assertEqual(self.client.post('/v1/quotes', json=payload).json()['price_rub'], 180)
        result = self.client.post('/v1/rides', json=payload)
        self.assertEqual(result.status_code, 201)
        ride_id = result.json()['id']
        self.assertEqual(self.client.get('/v1/rides/'+ride_id).json()['status'], 'searching')
        url = '/v1/rides/'+ride_id+'/demo-transition'
        self.assertEqual(self.client.post(url, json={'status':'completed'}).status_code, 409)
        self.assertEqual(self.client.post(url, json={'status':'cancelled'}).status_code, 200)
    def test_invalid(self):
        self.assertEqual(self.client.get('/v1/rides/missing').status_code, 404)
        self.assertEqual(self.client.post('/v1/quotes', json={'origin':'x','destination':'y'}).status_code, 422)
