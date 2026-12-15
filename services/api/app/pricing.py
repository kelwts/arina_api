"""Versioned pricing, Moscow time bands, validated geographic zones."""
import json
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field, model_validator
from shapely.geometry import Polygon
from .zones import PriceZone, ZonePricing

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
class Prices(Strict):
    day: int = Field(gt=0,le=1000000,strict=True)
    evening: int = Field(gt=0,le=1000000,strict=True)
    night: int = Field(gt=0,le=1000000,strict=True)
class Template(Strict):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    name: str = Field(min_length=1,max_length=160)
    category: Literal['city','district','village','overlay','distance'] = 'district'
    group: str = Field(default='other',max_length=40)
    prices: Prices | None = None
    internal_prices: Prices | None = None
    priority: int = Field(default=20,ge=0,le=1000,strict=True)
    color: str = Field(default='#7545e8',pattern=r'^#[0-9a-fA-F]{6}$')
class Zone(Template):
    ring: list[tuple[float,float]] = Field(min_length=4,max_length=1000)
    template_id: str | None = Field(default=None,max_length=80)
    intercity_city_id: str | None = Field(default=None,pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    intercity_point_name: str | None = Field(default=None,min_length=1,max_length=120)
class Pair(Strict):
    origin: str
    destination: str
    prices: Prices
class Special(Strict):
    id: str
    name: str = Field(max_length=160)
    origins: list[str] = Field(min_length=1,max_length=20)
    destinations: list[str] = Field(min_length=1,max_length=20)
    prices: Prices
    symmetric: bool = True
    priority: int = Field(ge=0,le=1000)
class Settings(Strict):
    roundtrip_return_percent: int = Field(default=50,ge=0,le=200)
    free_wait_minutes: int = Field(default=5,ge=0,le=60)
    wait_per_minute: int = Field(default=5,ge=0,le=1000)
    baggage: int = Field(default=50,ge=0,le=10000)
    store_stop: int = Field(default=50,ge=0,le=10000)
    tow_multiplier: int = Field(default=3,ge=1,le=10)
    km_prices: Prices = Field(default_factory=lambda:Prices(day=35,evening=40,night=40))
    outside_prepayment: bool = True
class Service(Strict):
    id: str
    name: str = Field(min_length=1,max_length=160)
    prices: Prices | None = None
    mode: Literal['fixed','hour','multiplier','negotiated'] = 'fixed'
    multiplier: int | None = Field(default=None,ge=1,le=10,strict=True)
    note: str = Field(default='',max_length=600)
    @model_validator(mode='after')
    def check_price(self):
        if self.mode in ('fixed','hour') and self.prices is None:raise ValueError('Укажите стоимость услуги')
        if self.mode in ('multiplier','negotiated') and self.prices is not None:raise ValueError('У этой услуги нет фиксированной цены')
        if (self.mode=='multiplier') != (self.multiplier is not None):raise ValueError('Укажите множитель только для тарифа ×')
        return self

def service_tariffs(config):
    rows=[]
    for raw in config.get('services',[]):
        s=Service.model_validate(raw)
        # Existing delivery services remain in the administrator catalogue.
        if s.mode=='fixed':continue
        text=(f'{s.prices.day} ₽/час' if s.mode=='hour' else f'Тариф ×{s.multiplier}' if s.mode=='multiplier' else 'Индивидуально')
        rows.append({'name':s.name,'district':s.note,'region':'','price':None,'price_text':text,'kind':'service'})
    return rows

class IntercityCity(Strict):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,70}$')
    name: str = Field(min_length=1,max_length=120)
    region: str = Field(default='Межгород',max_length=160)
    latitude: float = Field(ge=-85,le=85)
    longitude: float = Field(ge=-180,le=180)
class Config(Strict):
    intercity_cities: list[IntercityCity] = Field(default_factory=list,max_length=200)
    intercity_note: str = Field(default='',max_length=600)
    zones: list[Zone] = Field(default_factory=list,max_length=500)
    route_prices: list[Pair] = Field(default_factory=list,max_length=10000)
    catalog: list[Template] = Field(default_factory=list,max_length=500)
    special_rules: list[Special] = Field(default_factory=list,max_length=100)
    settings: Settings = Field(default_factory=Settings)
    services: list[Service] = Field(default_factory=list,max_length=100)

def validate_config(config: Config):
    original=json.loads(Path(__file__).with_name('intercity_seed.json').read_text())['rows']
    city_ids={c['id'] for c in original}
    city_names={' '.join(c['name'].casefold().replace('ё','е').split()) for c in original}
    for city in config.intercity_cities:
        name=' '.join(city.name.casefold().replace('ё','е').split())
        if not name or city.id in city_ids or name in city_names:raise ValueError('Город уже есть в межгороде или название пустое')
        city_ids.add(city.id);city_names.add(name)
    ids=[z.id for z in config.zones]
    if len(set(ids))!=len(ids):raise ValueError('У зон должны быть разные идентификаторы')
    shapes=[]
    for z in config.zones:
        if z.intercity_city_id and (z.intercity_city_id not in city_ids or z.category not in ('village','distance')):
            raise ValueError('Укажите существующий город межгорода для точки «'+z.name+'»')
        if z.category=='overlay' and z.prices is None:raise ValueError('Для доплаты нужно указать цену')
        if z.ring[0]!=z.ring[-1] or any(not -180<=x<=180 or not -90<=y<=90 for x,y in z.ring):
            raise ValueError('Неверная граница зоны «'+z.name+'»')
        shape=Polygon(z.ring)
        if not shape.is_valid or shape.area<1e-12:raise ValueError('Граница «'+z.name+'» пересекает себя или не образует площадь')
        shapes.append(shape)
    for i,a in enumerate(config.zones):
        for j in range(i):
            b=config.zones[j]
            if a.category!='overlay' and b.category!='overlay' and a.priority==b.priority and shapes[i].intersection(shapes[j]).area>1e-12:
                raise ValueError('Зоны «'+a.name+'» и «'+b.name+'» пересекаются: задайте разные приоритеты')
    pairs=set()
    for p in config.route_prices:
        key=(p.origin,p.destination)
        if p.origin not in ids or p.destination not in ids or p.origin==p.destination or key in pairs:raise ValueError('Проверьте направления между зонами: отсутствующая зона или повтор')
        pairs.add(key)
    return config

def seed():return json.loads(Path(__file__).with_name('tariff_seed.json').read_text())

def time_band(now: datetime | None=None):
    hour=(now or datetime.now(ZoneInfo('Europe/Moscow'))).astimezone(ZoneInfo('Europe/Moscow')).hour
    return 'day' if 5<=hour<20 else 'evening' if 20<=hour else 'night'

def read_published(c, pricing_path):
    row=c.execute('SELECT published FROM pricing_state WHERE id=1').fetchone()
    if row and row['published'] is not None:return json.loads(row['published'])
    return json.loads(Path(pricing_path).read_text())

def calculate(config, origin, destination, band=None, distance_km=None, roundtrip=False, baggage=False, store_stop=False, towing=False, destination_zone_id=None):
    band=band or time_band()
    if band not in ('day','evening','night'):raise ValueError('Выберите время поездки')
    # Existing hand-configured files remain supported until first admin publication.
    if config.get('zones') and 'prices' not in config['zones'][0]:
        zones=[PriceZone(z['id'],tuple(tuple(p) for p in z['ring']),z['price_rub'],z.get('priority',0)) for z in config['zones']]
        return ZonePricing(zones,{(p['origin'],p['destination']):p['price_rub'] for p in config.get('route_prices',[])}).quote(origin,destination)
    cfg=Config.model_validate(config)
    bases=[z for z in cfg.zones if z.category!='overlay']
    core=ZonePricing([PriceZone(z.id,tuple(z.ring),z.prices.day if z.prices else 1,z.priority) for z in bases])
    za,zb=core.zone_at(origin),core.zone_at(destination)
    if destination_zone_id:
        target=next((z for z in bases if z.id==destination_zone_id),None)
        if target is None or not PriceZone(target.id,tuple(target.ring),1,target.priority).covers(destination):raise ValueError("Точка назначения изменилась. Выберите её заново")
        zb=target
    byid={z.id:z for z in bases};a,b=byid[za.id],byid[zb.id]
    if a.prices is None or b.prices is None:raise ValueError('Цена для этого направления ещё не настроена')
    price=None;reason=''
    for p in cfg.route_prices:
        if (p.origin,p.destination)==(a.id,b.id):price=getattr(p.prices,band);reason='Цена между зонами';break
    if price is None and (a.category=='distance' or b.category=='distance'):
        if distance_km is None or not 0<distance_km<2000:raise ValueError('Для этого направления нужен маршрут по дорогам; километраж ещё не получен')
        import math
        price=math.ceil(distance_km*getattr(cfg.settings.km_prices,band));reason='По километражу'
    if price is None and a.id==b.id:
        if a.category=='village' and not a.internal_prices:raise ValueError('Цена внутри этой деревни ещё не задана отдельным правилом')
        price=getattr(a.internal_prices or a.prices,band);reason='Поездка внутри зоны'
    if price is None and (a.category=='village' or b.category=='village'):
        if a.category==b.category:raise ValueError('Цена между этими деревнями ещё не настроена')
        z=a if a.category=='village' else b
        price=getattr(z.prices,band);reason='Фиксированная цена населённого пункта'
    if price is None:
        atags={a.category,a.group};btags={b.category,b.group}
        matches=[]
        for rule in cfg.special_rules:
            forward=bool(atags.intersection(rule.origins)) and bool(btags.intersection(rule.destinations))
            backward=rule.symmetric and bool(btags.intersection(rule.origins)) and bool(atags.intersection(rule.destinations))
            if forward or backward:matches.append(rule)
        matches.sort(key=lambda r:r.priority,reverse=True)
        if len(matches)>1 and matches[0].priority==matches[1].priority:raise ValueError('Для маршрута подходят два правила одного приоритета')
        if matches:price=getattr(matches[0].prices,band);reason=matches[0].name
        else:price=max(getattr(a.prices,band),getattr(b.prices,band));reason='Цена городской зоны'
    lines=[{'label':reason,'amount':price}]
    for z in cfg.zones:
        if z.category=='overlay':
            shape=PriceZone(z.id,tuple(z.ring),z.prices.day,z.priority)
            if shape.covers(origin) or shape.covers(destination):
                amount=getattr(z.prices,band);price+=amount;lines.append({'label':z.name,'amount':amount})
    if towing:
        value=price*(cfg.settings.tow_multiplier-1);price+=value;lines.append({'label':'Буксировка','amount':value})
    if roundtrip:
        import math
        value=math.ceil(price*cfg.settings.roundtrip_return_percent/100);price+=value;lines.append({'label':'Обратная поездка '+str(cfg.settings.roundtrip_return_percent)+'%','amount':value})
    for active,value,label in [(baggage,cfg.settings.baggage,'Багаж'),(store_stop,cfg.settings.store_stop,'Остановка у магазина')]:
        if active:price+=value;lines.append({'label':label,'amount':value})
    return {'price_rub':price,'origin_zone':a.id,'destination_zone':b.id,'origin_name':a.name,'destination_name':b.name,'band':band,'breakdown':lines,'is_intercity':any(z.category in ('village','distance') for z in [a,b]),'prepayment':cfg.settings.outside_prepayment and any(z.category in ('village','distance') for z in [a,b])}
