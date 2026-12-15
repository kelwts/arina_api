import unittest
from pydantic import ValidationError
from app.pricing import Service,service_tariffs

class ServiceTariffTests(unittest.TestCase):
    def test_display_preserves_price_units(self):
        rows=service_tariffs({'services':[
            {'id':'music','name':'Музыка','mode':'hour','prices':{'day':1500,'evening':1500,'night':1500}},
            {'id':'wedding','name':'Для свадьбы','mode':'negotiated','note':'От 3 часов'},
            {'id':'sober','name':'Трезвый водитель','mode':'multiplier','multiplier':3}]})
        self.assertEqual([r['price_text'] for r in rows],['1500 ₽/час','Индивидуально','Тариф ×3'])
        self.assertTrue(all(r['price'] is None for r in rows))
        self.assertNotIn('6000',str(rows))
    def test_invalid_price_modes_rejected(self):
        for payload in [dict(mode='hour'),dict(mode='multiplier'),dict(mode='negotiated',prices={'day':6000,'evening':6000,'night':6000}),dict(mode='hour',prices={'day':1,'evening':1,'night':1},multiplier=3)]:
            with self.assertRaises(ValidationError):Service(id='test',name='Test',**payload)
    def test_legacy_service_preserved(self):
        old={'id':'old','name':'Доставка','prices':{'day':220,'evening':220,'night':220}}
        self.assertEqual(Service.model_validate(old).mode,'fixed')
        self.assertEqual(service_tariffs({'services':[old]}),[])
