import copy
import unittest
from app.tariff_catalogue import tariff_catalogue

class CatalogueOrderTests(unittest.TestCase):
    def test_late_industrial_zone_is_next_to_city_districts_without_changing_prices(self):
        def z(name,category,price=200):return dict(name=name,category=category,prices=dict(day=price,evening=price+20,night=price+40))
        config={'zones':[z('Деревня','village'),z('Нурлат','city',140),z('Сахарный','district',180),z('ЖД','district',180),z('Афганский','district'),z('Доплата','overlay'),z('промзон','district'),z('Новый район','district')], 'services':[{'id':'music','name':'Музыка','mode':'hour','prices':dict(day=1500,evening=1500,night=1500)}]}
        before=copy.deepcopy(config);rows=tariff_catalogue(config)
        self.assertEqual([r['name'] for r in rows],['Нурлат','Сахарный','ЖД','промзон','Афганский','Новый район','Музыка','Деревня'])
        self.assertEqual(config,before)
        self.assertEqual(rows[3]['prices'],dict(day=200,evening=220,night=240))
    def test_normalised_names_and_order_of_other_rows_are_stable(self):
        rows=tariff_catalogue({'zones':[dict(name=n,category='district',prices=None) for n in ['Иной район','Промзона Афганский','Ж/Д','Сахарный','Ещё район']]})
        self.assertEqual([r['name'] for r in rows],['Сахарный','Ж/Д','Промзона Афганский','Иной район','Ещё район'])
        self.assertTrue(all(r['price'] is None for r in rows))

    def test_services_follow_last_klyuchi_polygon_before_other_districts(self):
        local=[dict(name=n,category='district',prices=None) for n in ['ЖД','Ключи-Нахаловка','Ключи-Нахаловка','Новый район']]
        services=[dict(id=n,name=n,mode='hour',prices=dict(day=1500,evening=1500,night=1500)) for n in ['Музыка','Караоке']]
        config={'zones':local,'services':services};before=copy.deepcopy(config)
        self.assertEqual([r['name'] for r in tariff_catalogue(config)],['ЖД','Ключи-Нахаловка','Ключи-Нахаловка','Музыка','Караоке','Новый район'])
        self.assertEqual(config,before)
