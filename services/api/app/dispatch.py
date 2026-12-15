"""Atomic one-at-a-time offers, expanding only within the pickup's dispatch area."""
import json, math, time
from functools import lru_cache
from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import Point, Polygon
from .delivery import capable
from .fleet import orders_allowed

class Region(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    id:str=Field(pattern=r'^[a-zA-Z0-9_-]{1,50}$')
    name:str=Field(min_length=1,max_length=80)
    ring:list[tuple[float,float]]=Field(min_length=4,max_length=1000)
class Settings(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool=True
    strict_regions:bool=True
    radii_km:list[float]=Field(default_factory=lambda:[2,3,4],min_length=1,max_length=6)
    offer_seconds:int=Field(default=20,ge=10,le=90)
    regions:list[Region]=Field(default_factory=list,max_length=30)
class Publish(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    config:Settings

def init_dispatch(db):
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS dispatch_settings(id INTEGER PRIMARY KEY,revision INTEGER NOT NULL,config TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS driver_capabilities(driver_id TEXT PRIMARY KEY REFERENCES drivers(id),delivery INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS dispatch_cycles(ride_id TEXT PRIMARY KEY REFERENCES rides(id),started REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS dispatch_offers(id INTEGER PRIMARY KEY,ride_id TEXT NOT NULL REFERENCES rides(id),driver_id TEXT NOT NULL REFERENCES drivers(id),status TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,distance_m REAL NOT NULL,radius_km REAL NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS one_offer_per_ride ON dispatch_offers(ride_id) WHERE status='active';
        CREATE UNIQUE INDEX IF NOT EXISTS one_offer_per_driver ON dispatch_offers(driver_id) WHERE status='active';''')
        c.execute('INSERT OR IGNORE INTO dispatch_settings VALUES(1,0,?)',(json.dumps(Settings(enabled=False,strict_regions=False).model_dump()),))

def config(c):return json.loads(c.execute('SELECT config FROM dispatch_settings WHERE id=1').fetchone()['config'])

@lru_cache(maxsize=16)
def shapes(raw):return [(r['id'],Polygon(r['ring'])) for r in json.loads(raw)]
def region_at(cfg,p):
    if not cfg['strict_regions']:return 'all'
    return next((uid for uid,shape in shapes(json.dumps(cfg['regions'],sort_keys=True)) if shape.covers(Point(p['longitude'],p['latitude']))),None)

def fresh(row,now):
    loc=json.loads(row['location']) if row['location'] else None
    return loc if loc and now-45 <= loc['measured_at'] <= now+5 and loc['accuracy']<=100 else None

def meters(a,b):
    lat1,lat2=map(math.radians,[a['latitude'],b['latitude']]);dl=math.radians(b['longitude']-a['longitude']);da=lat2-lat1
    h=math.sin(da/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin(dl/2)**2
    return 6371000*2*math.asin(min(1,math.sqrt(h)))

def busy(c,uid):return c.execute("SELECT 1 FROM driver_rides d JOIN rides r ON r.id=d.ride_id WHERE d.driver_id=? AND r.status IN ('assigned','arrived','in_progress')",(uid,)).fetchone() is not None

def dispatch(c,now=None):
    now=time.time() if now is None else now;cfg=config(c)
    if not cfg['enabled']:return
    # Expiry, GPS, admission and area are rechecked on every poll and acceptance.
    for o in c.execute("SELECT * FROM dispatch_offers WHERE status='active'").fetchall():
        driver=c.execute('SELECT * FROM drivers WHERE id=?',(o['driver_id'],)).fetchone()
        ride=c.execute('SELECT * FROM rides WHERE id=?',(o['ride_id'],)).fetchone()
        loc=fresh(driver,now) if driver else None
        pickup=json.loads(ride['route'])['origin'] if ride else None
        valid=bool(ride and ride['status']=='searching' and not c.execute('SELECT 1 FROM max_fallback_rides WHERE ride_id=?',(ride['id'],)).fetchone() and driver and driver['online'] and loc and orders_allowed(c,driver['id']) and not busy(c,driver['id']) and region_at(cfg,loc) is not None and region_at(cfg,loc)==region_at(cfg,pickup) and (not json.loads(ride['route']).get('delivery') or capable(c,driver['id'])))
        if o['expires']<=now or not valid:
            c.execute('UPDATE dispatch_offers SET status=? WHERE id=?',('expired' if o['expires']<=now else 'withdrawn',o['id']))
    reserved={r['driver_id'] for r in c.execute("SELECT driver_id FROM dispatch_offers WHERE status='active'")}
    drivers=[]
    for d in c.execute('SELECT * FROM drivers WHERE online=1'):
        loc=fresh(d,now)
        if loc and d['id'] not in reserved and orders_allowed(c,d['id']) and not busy(c,d['id']):drivers.append((dict(d),loc))
    for ride in c.execute("SELECT * FROM rides WHERE status='searching' AND id NOT IN (SELECT ride_id FROM max_fallback_rides) ORDER BY created,id").fetchall():
        if c.execute("SELECT 1 FROM dispatch_offers WHERE ride_id=? AND status='active'",(ride['id'],)).fetchone():continue
        pickup=json.loads(ride['route'])['origin'];area=region_at(cfg,pickup)
        if area is None:continue
        cycle=c.execute('SELECT started FROM dispatch_cycles WHERE ride_id=?',(ride['id'],)).fetchone()
        started=cycle['started'] if cycle else 0
        tried={r['driver_id'] for r in c.execute("SELECT driver_id FROM dispatch_offers WHERE ride_id=? AND created>=? AND status IN ('declined','expired','accepted')",(ride['id'],started))}
        eligible=[(meters(loc,pickup),d['id']) for d,loc in drivers if d['id'] not in reserved and region_at(cfg,loc)==area and (not json.loads(ride['route']).get('delivery') or capable(c,d['id']))]
        candidates=[item for item in eligible if item[1] not in tried]
        if not candidates and eligible and tried:
            # Keep the ride searching; pause between rounds instead of spamming on each poll.
            last=c.execute('SELECT MAX(expires) FROM dispatch_offers WHERE ride_id=?',(ride['id'],)).fetchone()[0]
            if last is None or now<last+10:continue
            c.execute('INSERT INTO dispatch_cycles VALUES(?,?) ON CONFLICT(ride_id) DO UPDATE SET started=excluded.started',(ride['id'],now))
            candidates=eligible
        if not candidates:continue
        distance,uid=min(candidates)
        radius=next((km for km in cfg['radii_km'] if distance<=km*1000),0)
        c.execute("INSERT INTO dispatch_offers(ride_id,driver_id,status,created,expires,distance_m,radius_km) VALUES(?,?,'active',?,?,?,?)",(ride['id'],uid,now,now+cfg['offer_seconds'],distance,radius))
        reserved.add(uid)

def attach_dispatch_admin(app,db,auth,mutate):
    @app.get('/admin-api/dispatch',dependencies=[Depends(auth)])
    def get():
        with db() as c:
            row=c.execute('SELECT * FROM dispatch_settings WHERE id=1').fetchone()
            return {'revision':row['revision'],'config':json.loads(row['config'])}
    @app.put('/admin-api/dispatch',dependencies=[Depends(mutate)])
    def save(data:Publish):
        cfg=data.config
        if any(not math.isfinite(x) or x<=0 or x>100 for x in cfg.radii_km) or sorted(set(cfg.radii_km))!=cfg.radii_km:raise HTTPException(422,'Радиусы должны возрастать')
        ids=[r.id for r in cfg.regions]
        if len(set(ids))!=len(ids):raise HTTPException(422,'У районов должны быть разные идентификаторы')
        polys=[]
        for r in cfg.regions:
            shape=Polygon(r.ring)
            if r.ring[0]!=r.ring[-1] or any(not -180<=x<=180 or not -90<=y<=90 for x,y in r.ring) or not shape.is_valid or shape.area<1e-12:raise HTTPException(422,'Проверьте границу района '+r.name)
            if any(shape.intersection(other).area>1e-12 for other in polys):raise HTTPException(422,'Районы распределения не должны пересекаться')
            polys.append(shape)
        if cfg.enabled and cfg.strict_regions and len(polys)<2:raise HTTPException(422,'Для разделения добавьте минимум два района')
        with db() as c:
            if c.execute('SELECT revision FROM dispatch_settings WHERE id=1').fetchone()['revision']!=data.revision:raise HTTPException(409,'Настройки изменились. Обновите страницу')
            c.execute('UPDATE dispatch_settings SET revision=revision+1,config=? WHERE id=1',(cfg.model_dump_json(),))
            c.execute("UPDATE dispatch_offers SET status='withdrawn' WHERE status='active'")
        return {'revision':data.revision+1,'config':cfg.model_dump()}
