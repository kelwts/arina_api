import io
import json
import os
import unittest
from email.message import Message
from urllib.response import addinfourl
from unittest.mock import patch
from app.osrm_client import routing_json


class RoutingNodeTest(unittest.TestCase):
    env = {'EDU_ROUTING_URL': 'http://127.0.0.1:18095',
           'EDU_ROUTING_FALLBACK_URL': 'https://routing.example/routed-car',
           'EDU_ROUTING_ALLOWED_HOSTS': '127.0.0.1,routing.example',
           'EDU_ROUTING_BOUNDS': '50.0,53.85,51.6,55.0'}
    points = [{'latitude': 54.43, 'longitude': 50.81}]

    def response(self, code):
        return io.BytesIO(json.dumps({'code': code}).encode())

    @patch.dict(os.environ, env)
    def test_node_used_first_and_network_failure_falls_back(self):
        with patch('app.osrm_client._opener.open', side_effect=[OSError('down'), self.response('Ok')]) as call:
            self.assertEqual(routing_json('/route/test', self.points), {'code': 'Ok'})
            self.assertEqual([c.args[0].full_url for c in call.call_args_list],
                             ['http://127.0.0.1:18095/route/test', 'https://routing.example/routed-car/route/test'])

    @patch.dict(os.environ, env)
    def test_outside_clipped_data_uses_fallback_and_no_route_falls_back(self):
        with patch('app.osrm_client._opener.open', return_value=self.response('Ok')) as call:
            routing_json('/table/test', [{'latitude': 56, 'longitude': 50.81}])
            self.assertTrue(call.call_args.args[0].full_url.startswith('https://routing.example/'))
        with patch('app.osrm_client._opener.open', side_effect=[self.response('NoRoute'), self.response('Ok')]) as call:
            self.assertEqual(routing_json('/route/test', self.points)['code'], 'Ok')
            self.assertEqual(call.call_count, 2)

    @patch.dict(os.environ, env)
    def test_primary_success_never_calls_reserve(self):
        with patch('app.osrm_client._opener.open', return_value=self.response('Ok')) as call:
            self.assertEqual(routing_json('/route/test', self.points), {'code': 'Ok'})
            call.assert_called_once()
            self.assertEqual(call.call_args.args[0].get_method(), 'GET')

    @patch.dict(os.environ, {**env, 'EDU_ROUTING_URL': 'https://other.invalid'})
    def test_unapproved_primary_is_not_contacted(self):
        with self.assertLogs('app.osrm_client', level='ERROR'):
            with patch('app.osrm_client._opener.open', return_value=self.response('Ok')) as call:
                self.assertEqual(routing_json('/route/test', self.points), {'code': 'Ok'})
                call.assert_called_once()
                self.assertEqual(call.call_args.args[0].full_url, 'https://routing.example/routed-car/route/test')

    @patch.dict(os.environ, {**env, 'EDU_ROUTING_ALLOWED_HOSTS': '127.0.0.1,routing.example,other.invalid'})
    def test_three_host_allowlist_does_not_send_requests(self):
        with self.assertLogs('app.osrm_client', level='ERROR'):
            with patch('app.osrm_client._opener.open') as call:
                self.assertIsNone(routing_json('/route/test', self.points))
                call.assert_not_called()

    @patch.dict(os.environ, {**env, 'EDU_ROUTING_FALLBACK_URL': ''})
    def test_redirect_never_reaches_a_new_host(self):
        headers = Message()
        headers['Location'] = 'http://other.invalid/route/test'
        response = addinfourl(io.BytesIO(), headers, 'http://127.0.0.1:18095/route/test', 302)
        response.msg = 'Found'
        with patch('urllib.request.HTTPHandler.http_open', return_value=response) as call:
            self.assertIsNone(routing_json('/route/test', self.points))
            call.assert_called_once()
            self.assertEqual(call.call_args.args[0].host, '127.0.0.1:18095')
