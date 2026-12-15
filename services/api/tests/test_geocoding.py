import unittest
from app.geocoding import resolve_address,addresses
class GeocodingTests(unittest.TestCase):
    def test_known_house_uses_address_without_moving_gps(self):
        a=addresses()[0];lat=a['lat']+.0002;lon=a['lon']
        result=resolve_address(lat,lon)
        self.assertTrue(result['address_found'])
        self.assertNotIn('местоположение',result['label'])
        self.assertEqual(result['latitude'],lat)
        self.assertEqual(result['longitude'],lon)
    def test_remote_coordinates_do_not_invent_address(self):
        result=resolve_address(-41,174)
        self.assertFalse(result['address_found'])
        self.assertTrue(result['label'].startswith('Точка на карте'))
