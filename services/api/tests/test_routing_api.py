"""Exercise the real FastAPI route/ETA handlers without contacting any server."""
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import drivers
from app.passenger import create_app


PRIMARY = 'https://primary.example.test'
RESERVE = 'https://reserve.example.test/osrm'
POINTS = {'origin': {'latitude': 54.43, 'longitude': 50.81, 'label': 'A'},
          'destination': {'latitude': 54.44, 'longitude': 50.82, 'label': 'B'}}
GEOMETRY = [[50.81, 54.43], [50.82, 54.44]]


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


class RoutingApiTest(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(os.environ, {
            'EDU_ROUTING_URL': '',
            'EDU_ROUTING_FALLBACK_URL': RESERVE,
            'EDU_ROUTING_ALLOWED_HOSTS': 'primary.example.test,reserve.example.test',
            'EDU_ROUTING_BOUNDS': '',
        }), patch.dict(drivers._route_cache, clear=True), patch.dict(drivers._table_cache, clear=True),
                  patch.object(drivers, '_last_route', float('-inf'))):
            p.start()
            self.addCleanup(p.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = str(Path(directory.name) / 'routing.sqlite3')
        operator = 'routing-local-test-' * 3
        self.client = TestClient(create_app(self.db, str(Path(directory.name) / 'prices.json'), operator))
        self.addCleanup(self.client.close)
        session = self.client.post('/v1/sessions', json={'phone': '+79990000001'})
        self.assertEqual(session.status_code, 201, session.text)
        self.headers = {'Authorization': 'Bearer ' + session.json()['token']}
        self.ops = {'Authorization': 'Bearer ' + operator}

    def preview(self):
        return self.client.post('/v1/route-preview', headers=self.headers, json=POINTS)

    def test_route_preview_works_with_only_reserve_configured(self):
        data = response({'code': 'Ok', 'routes': [{'geometry': {'coordinates': GEOMETRY}, 'duration': 21.3}]})
        with patch('app.osrm_client._opener.open', return_value=data) as call:
            result = self.preview()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {'eta_seconds': 22, 'geometry': GEOMETRY})
        call.assert_called_once()
        upstream = call.call_args.args[0]
        self.assertTrue(upstream.full_url.startswith(RESERVE + '/route/v1/driving/'))
        self.assertEqual(upstream.get_method(), 'GET')

    def test_route_preview_uses_reserve_on_invalid_primary_route(self):
        malformed = response({'code': 'Ok', 'routes': []})
        valid = response({'code': 'Ok', 'routes': [{'geometry': {'coordinates': GEOMETRY}, 'duration': 42}]})
        with patch.dict(os.environ, {'EDU_ROUTING_URL': PRIMARY}), patch('app.osrm_client._opener.open', side_effect=[malformed, valid]) as call:
            result = self.preview()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['eta_seconds'], 42)
        self.assertEqual([c.args[0].host for c in call.call_args_list],
                         ['primary.example.test', 'reserve.example.test'])

    def test_both_down_returns_503_without_fabricated_geometry(self):
        with patch.dict(os.environ, {'EDU_ROUTING_URL': PRIMARY}), patch('app.osrm_client._opener.open', side_effect=OSError('unavailable')) as call:
            result = self.preview()
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('geometry', result.json())
        self.assertEqual([c.args[0].host for c in call.call_args_list],
                         ['primary.example.test', 'reserve.example.test'])

    def test_pickup_eta_uses_reserve_matrix(self):
        for i in (1, 2):
            provision = self.client.post('/ops/drivers', headers=self.ops, json={
                'name': f'Driver {i}', 'phone': f'+7999000000{i + 1}', 'car': 'Test car', 'plate': f'T{i}',
            })
            self.assertEqual(provision.status_code, 201, provision.text)
            uid, token = (provision.json()[key] for key in ('id', 'token'))
            with sqlite3.connect(self.db) as c:
                c.execute('UPDATE drivers SET photo_exempt=1 WHERE id=?', (uid,))
                c.execute('INSERT INTO driver_details(driver_id,experience_since) VALUES(?,2016)', (uid,))
            auth = {'Authorization': 'Bearer ' + token}
            gps = self.client.post('/driver/v1/location', headers=auth, json={
                'latitude': POINTS['origin']['latitude'] + i * .01,
                'longitude': POINTS['origin']['longitude'], 'accuracy': 10, 'measured_at': time.time(),
            })
            self.assertEqual(gps.status_code, 200, gps.text)
            online = self.client.post('/driver/v1/availability', headers=auth, json={'online': True})
            self.assertEqual(online.status_code, 200, online.text)
        matrix = response({'code': 'Ok', 'durations': [[30], [60]]})
        with patch('app.osrm_client._opener.open', return_value=matrix) as call:
            result = self.client.post('/v1/availability', headers=self.headers, json=POINTS['origin'])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['available_drivers'], 2)
        self.assertEqual(result.json()['sample_drivers'], 2)
        self.assertEqual(result.json()['eta_seconds'], 45)
        call.assert_called_once()
        self.assertTrue(call.call_args.args[0].full_url.startswith(RESERVE + '/table/v1/driving/'))
