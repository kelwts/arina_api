import unittest
from app.domain import DemoStore, Status, quote

class DomainTests(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(quote('home', 'center'), 140)
        self.assertEqual(quote('home', 'district'), 180)
        self.assertEqual(quote('district', 'center'), 180)
    def test_bad_route(self):
        for pair in [('home', 'home'), ('unknown', 'center')]:
            with self.assertRaises(ValueError): quote(*pair)
    def test_lifecycle(self):
        store = DemoStore()
        ride = store.create('home', 'center')
        for state in [Status.assigned, Status.arrived, Status.completed]:
            self.assertEqual(store.transition(ride.id, state).status, state)
        with self.assertRaises(ValueError): store.transition(ride.id, Status.cancelled)
    def test_cancel_and_invalid_transition(self):
        store = DemoStore()
        ride = store.create('home', 'center')
        with self.assertRaises(ValueError): store.transition(ride.id, Status.completed)
        store.transition(ride.id, Status.cancelled)
        with self.assertRaises(ValueError): store.transition(ride.id, Status.assigned)
    def test_missing(self):
        with self.assertRaises(KeyError): DemoStore().transition('missing', Status.cancelled)

if __name__ == '__main__': unittest.main()
