import unittest
from app.zones import PriceZone, ZonePricing, rectangle

class ZonesTests(unittest.TestCase):
    def setUp(self):
        # Artificial coordinates, never published as geographic boundaries.
        self.city = PriceZone('city', rectangle(0,0,2,2), 140)
        self.village = PriceZone('village', rectangle(3,0,4,1), 250)
    def test_rectangle_boundary_and_village_price(self):
        pricing = ZonePricing([self.city, self.village])
        self.assertEqual(pricing.quote((0,0),(1,1))['price_rub'], 140)
        self.assertEqual(pricing.quote((3.1,.1),(3.9,.9))['price_rub'], 250)
    def test_interzone_requires_explicit_rule(self):
        with self.assertRaises(ValueError): ZonePricing([self.city,self.village]).quote((1,1),(3.1,.1))
        pricing = ZonePricing([self.city,self.village], {('city','village'):300})
        self.assertEqual(pricing.quote((1,1),(3.1,.1))['price_rub'],300)
    def test_priority_outside_and_overlap(self):
        with self.assertRaises(ValueError): ZonePricing([self.city]).zone_at((9,9))
        with self.assertRaises(ValueError): ZonePricing([self.city,self.city]).zone_at((1,1))
        district = PriceZone('district', rectangle(.5,.5,1.5,1.5), 180, priority=1)
        self.assertEqual(ZonePricing([self.city,district]).zone_at((1,1)).price_rub,180)
    def test_invalid_bounds(self):
        for bounds in [(2,0,1,1),(0,0,1,91)]:
            with self.assertRaises(ValueError): rectangle(*bounds)
