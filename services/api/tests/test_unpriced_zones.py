import unittest
from app.pricing import Config,calculate,validate_config

def zone(id, x, prices):
 return {'id':id,'name':id,'category':'village' if id!='city' else 'city','prices':prices,'ring':[[x,0],[x+1,0],[x+1,1],[x,1],[x,0]]}

class UnpricedZonesTest(unittest.TestCase):
 def test_unpriced_city_blocks_orders_until_all_prices_are_set(self):
  cfg=Config(zones=[zone('city',0,{'day':150,'evening':170,'night':190}),zone('kazan',5,None)]).model_dump()
  validate_config(Config.model_validate(cfg))
  with self.assertRaisesRegex(ValueError,'ещё не настроена'):calculate(cfg,(.5,.5),(5.5,.5))
  cfg['zones'][1]['prices']={'day':5000,'evening':5000,'night':5000}
  self.assertEqual(calculate(cfg,(.5,.5),(5.5,.5))['price_rub'],5000)
  self.assertEqual(calculate(cfg,(.1,.1),(.5,.5),band='evening')['price_rub'],170)
 def test_more_than_one_hundred_zones_and_unpriced_overlay_rejected(self):
  zones=[zone(str(i),-170+i*1.8,{'day':100,'evening':100,'night':100}) for i in range(178)]
  self.assertEqual(len(validate_config(Config(zones=zones)).zones),178)
  zones[0]['category']='overlay';zones[0]['prices']=None
  with self.assertRaisesRegex(ValueError,'доплаты'):validate_config(Config(zones=zones))

class PassengerTariffsTest(unittest.TestCase):
 def test_public_price_guide_includes_missing_prices_without_caching(self):
  import json,tempfile
  from pathlib import Path
  from fastapi.testclient import TestClient
  from app.passenger import create_app
  with tempfile.TemporaryDirectory() as t:
   p=Path(t);cfg=Config(zones=[zone('city',0,{'day':150,'evening':170,'night':190}),zone('kazan',5,None)])
   (p/'prices.json').write_text(cfg.model_dump_json())
   app=create_app(str(p/'db.sqlite3'),str(p/'prices.json'),'op'*32)
   with TestClient(app) as c:
    r=c.get('/v1/tariffs');self.assertEqual(r.status_code,200)
    self.assertEqual(r.headers['cache-control'],'no-store')
    self.assertEqual([x['price'] for x in r.json()['rows']],[150,None])
