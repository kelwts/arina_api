from .delivery import capable
from .dispatch import init_dispatch, dispatch, region_at, config as dispatch_config
from .driver_workspace import init_workspace,attach_workspace,profile_details,completed_transition
from .waiting import waiting_transition
from .osrm_client import routing_json
"""Personal driver credentials, atomic assignments and fresh GPS availability."""
import hashlib
import json
import math
import statistics
import secrets
import time
import threading
from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from .fleet import attach_driver_fleet, active_notice, check_json, orders_allowed

class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
class DriverCreate(Input):
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(pattern=r'^\+?[0-9]{10,15}$')
    car: str = Field(min_length=1, max_length=100)
    plate: str = Field(min_length=1, max_length=20)
class Login(Input):
    token: str = Field(min_length=32, max_length=200)
class GPS(Input):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    measured_at: float
    accuracy: float = Field(ge=0, le=500)
class Availability(Input):
    online: bool
class Pickup(Input):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    label: str = Field(max_length=250)

_route_lock = threading.Lock()
_route_cache = {}
_last_route = 0.0


def _valid_duration(value):
    return type(value) in (int, float) and 0 <= value <= 86400


def _route_result(data):
    route = data['routes'][0]
    points = route['geometry']['coordinates']
    duration = route['duration']
    if not _valid_duration(duration) or not isinstance(points, list) or not 2 <= len(points) <= 20000:
        return None
    if any(not isinstance(p, list) or len(p) != 2 or
           not all(type(x) in (int, float) for x in p) or
           not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90) for p in points):
        return None
    return {'eta_seconds': math.ceil(duration), 'geometry': points}


def road_route(a, b):
    global _last_route
    key = tuple(round(p[k], 3) for p in (a, b) for k in ('latitude', 'longitude'))
    now = time.monotonic()
    with _route_lock:
        cached = _route_cache.get(key)
        if cached and now-cached[0] < 15: return cached[1]
        if now-_last_route < 1: return None
        _last_route = now
    path = f"/route/v1/driving/{a['longitude']},{a['latitude']};{b['longitude']},{b['latitude']}?overview=full&geometries=geojson"
    result = routing_json(path, [a, b], decode=_route_result)
    if result is not None:
        with _route_lock:
            if len(_route_cache) > 1024: _route_cache.clear()
            _route_cache[key] = (time.monotonic(), result)
    return result


_table_cache = {}
_table_lock = threading.Lock()


def _matrix_times(data, size):
    rows = data['durations']
    if not isinstance(rows, list) or len(rows) != size:
        return None
    times = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 1:
            return None
        duration = row[0]
        if duration is None:  # OSRM marks disconnected pairs as null.
            continue
        if not _valid_duration(duration):
            return None
        times.append(math.ceil(duration))
    return times


def road_times(locations, destination):
    """One OSRM matrix request per group, never straight-line ETA."""
    if not locations:
        return []
    if len(locations) == 1:
        route = road_route(locations[0], destination)
        return [route['eta_seconds']] if route else []
    key = tuple((round(p['latitude'],4), round(p['longitude'],4)) for p in locations+[destination])
    with _table_lock:
        cached = _table_cache.get(key)
        if cached and time.monotonic()-cached[0] < 20: return cached[1]
        times = []
        # Public OSRM commonly permits up to 100 coordinates per matrix.
        for offset in range(0, len(locations), 99):
            batch = locations[offset:offset+99]
            coords = ';'.join(f"{p['longitude']},{p['latitude']}" for p in batch+[destination])
            sources = ';'.join(str(i) for i in range(len(batch)))
            path = f'/table/v1/driving/{coords}?sources={sources}&destinations={len(batch)}&annotations=duration'
            result = routing_json(path, batch+[destination], decode=lambda data: _matrix_times(data, len(batch)))
            if result is None: return []
            times.extend(result)
        if len(_table_cache) > 256: _table_cache.clear()
        _table_cache[key] = (time.monotonic(),times)
        return times


def attach_drivers(app, db, owner, operator, snapshot):
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS drivers(
          id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, profile TEXT NOT NULL,
          online INTEGER NOT NULL DEFAULT 0, location TEXT, updated REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS driver_rides(ride_id TEXT PRIMARY KEY REFERENCES rides(id),
          driver_id TEXT NOT NULL REFERENCES drivers(id));''')
    init_workspace(db)
    def driver(authorization: str = Header(default='')):
        digest = hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest()
        with db() as c: row = c.execute('SELECT * FROM drivers WHERE token_hash=?', (digest,)).fetchone()
        if not authorization.startswith('Bearer ') or row is None or row['deleted_at'] is not None: raise HTTPException(401, 'Нужен личный ключ водителя')
        return dict(row)
    attach_driver_fleet(app,db,driver)
    init_dispatch(db)
    attach_workspace(app,db,driver,owner,snapshot)
    def fresh(row):
        loc = json.loads(row['location']) if row['location'] else None
        return loc if loc and time.time()-loc['measured_at'] <= 45 and loc['accuracy'] <= 100 else None
    def assigned(c, uid):
        return c.execute("SELECT r.* FROM rides r JOIN driver_rides d ON d.ride_id=r.id WHERE d.driver_id=? AND r.status IN ('assigned','arrived','in_progress')", (uid,)).fetchone()
    @app.post('/ops/drivers', dependencies=[Depends(operator)], status_code=201)
    def provision(data: DriverCreate):
        token, uid = secrets.token_urlsafe(32), secrets.token_hex(16)
        with db() as c: c.execute('INSERT INTO drivers(id,token_hash,profile,updated) VALUES(?,?,?,?)', (uid,hashlib.sha256(token.encode()).hexdigest(),data.model_dump_json(),time.time()))
        return {'id':uid,'token':token}
    @app.post('/driver/v1/login')
    def login(data: Login):
        row = driver('Bearer '+data.token)
        return {'profile':json.loads(row['profile'])}
    @app.post('/driver/v1/availability')
    def availability(data: Availability, user=Depends(driver)):
        with db() as c:
            if not data.online and assigned(c,user['id']): raise HTTPException(409,'Сначала завершите поездку')
            if data.online and not fresh(user): raise HTTPException(409,'Дождитесь точного местоположения')
            c.execute('UPDATE drivers SET online=?,updated=? WHERE id=?',(int(data.online),time.time(),user['id']))
        return {'online':data.online}
    @app.post('/driver/v1/location')
    def location(data: GPS, user=Depends(driver)):
        if not time.time()-45 <= data.measured_at <= time.time()+5: raise HTTPException(422,'Устаревшие координаты')
        with db() as c:
            row=c.execute('SELECT * FROM drivers WHERE id=?',(user['id'],)).fetchone()
            old=json.loads(row['location']) if row['location'] else None
            if old and old['measured_at'] >= data.measured_at: raise HTTPException(409,'Координаты устарели')
            c.execute('UPDATE drivers SET location=?,updated=? WHERE id=?',(data.model_dump_json(),time.time(),user['id']))
            ride=assigned(c,user['id'])
        route=None
        if ride and ride['status'] in ('assigned','in_progress'):
            target=json.loads(ride['route'])['origin' if ride['status']=='assigned' else 'destination']
            route=road_route(data.model_dump(),target)
        with db() as c:
            current=assigned(c,user['id'])
            if current and ride and current['id']==ride['id'] and current['status']==ride['status']:
                existing=json.loads(current['location']) if current['location'] else None
                if not existing or existing['measured_at'] < data.measured_at:
                    c.execute('UPDATE rides SET location=?,geometry=?,eta=?,version=version+1,updated=? WHERE id=?',
                        (data.model_dump_json(),json.dumps(route['geometry']) if route else None,route['eta_seconds'] if route else None,time.time(),current['id']))
        return {'ok':True}
    @app.get('/driver/v1/state')
    def state(user=Depends(driver),x_arina_features:str=Header(default='')):
        with db() as c:
            supports='delivery-v1' in x_arina_features.split(',')
            c.execute('INSERT INTO driver_capabilities VALUES(?,?) ON CONFLICT(driver_id) DO UPDATE SET delivery=excluded.delivery',(user['id'],int(supports)))
            dispatch(c)
            row=c.execute('SELECT * FROM drivers WHERE id=?',(user['id'],)).fetchone()
            ride=assigned(c,user['id'])
            offers=[]
            allowed=orders_allowed(c,user['id'])
            if allowed and row['online'] and fresh(row) and not ride:
                if dispatch_config(c)['enabled']:
                    for o in c.execute("SELECT * FROM dispatch_offers WHERE driver_id=? AND status='active'",(user['id'],)):
                        offer=snapshot(c.execute('SELECT * FROM rides WHERE id=?',(o['ride_id'],)).fetchone())
                        offer.update(offer_id=o['id'],offer_expires_at=o['expires'],pickup_distance_m=round(o['distance_m']),search_radius_km=o['radius_km'])
                        if offer.get('delivery'):offer['delivery']={k:v for k,v in offer['delivery'].items() if k not in ('recipient_phone',)}
                        offers.append(offer)
                else:
                    offers=[]
                    for r in c.execute("SELECT * FROM rides WHERE status='searching' AND id NOT IN (SELECT ride_id FROM max_fallback_rides) ORDER BY created LIMIT 20"):
                        value=snapshot(r)
                        if value.get('delivery') and not supports:continue
                        if value.get('delivery'):value['delivery']={k:v for k,v in value['delivery'].items() if k!='recipient_phone'}
                        offers.append(value)
            result = snapshot(ride) if ride else None
            if ride:
                passenger = c.execute('SELECT phone,name FROM sessions WHERE id=?', (ride['owner'],)).fetchone()
                result['passenger'] = dict(passenger)
            profile = json.loads(row['profile'])
            ratings = c.execute("SELECT AVG(r.rating),COUNT(r.rating) FROM rides r JOIN driver_rides d ON d.ride_id=r.id WHERE d.driver_id=? AND r.status='completed'", (user['id'],)).fetchone()
            profile.update(**profile_details(c,user['id']))
            profile.update(id=user['id'],rating=round(ratings[0],2) if ratings[0] is not None else None, rating_count=ratings[1])
            return {'photo_exempt':bool(row['photo_exempt']),'can_accept_orders':allowed,'online':bool(row['online']), 'gps_fresh':bool(fresh(row)), 'ride':result,'offers':offers,'profile':profile,'notice':active_notice(c,'driver'),'photo_check':check_json(c,c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind='car' AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(user['id'],)).fetchone()),'selfie_check':check_json(c,c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind='selfie' AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(user['id'],)).fetchone())}
    @app.post('/driver/v1/rides/{rid}/{action}')
    def command(rid: str, action: str, user=Depends(driver)):
        targets={'accept':'assigned','arrive':'arrived','start':'in_progress','complete':'completed'}
        if action not in (*targets,'decline'): raise HTTPException(404,'Команда не найдена')
        with db() as c:
            dispatch(c)
            r=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
            if not r: raise HTTPException(404,'Заказ не найден')
            link=c.execute('SELECT driver_id FROM driver_rides WHERE ride_id=?',(rid,)).fetchone()
            if action=='decline':
                offer=c.execute("SELECT * FROM dispatch_offers WHERE ride_id=? AND driver_id=? AND status='active'",(rid,user['id'])).fetchone()
                if not offer:
                    if c.execute("SELECT 1 FROM dispatch_offers WHERE ride_id=? AND driver_id=? AND status='declined'",(rid,user['id'])).fetchone():return {'ok':True}
                    raise HTTPException(409,'Предложение уже недоступно')
                c.execute("UPDATE dispatch_offers SET status='declined' WHERE id=?",(offer['id'],))
                dispatch(c)
                return {'ok':True}
            if action=='accept':
                if c.execute('SELECT 1 FROM max_fallback_rides WHERE ride_id=?',(rid,)).fetchone():raise HTTPException(409,'Заказ передан водителям MAX')
                if link and link['driver_id']==user['id'] and r['status']!='cancelled': return snapshot(r)
                if not orders_allowed(c,user['id']): raise HTTPException(403,'Пройдите фотоконтроль и дождитесь одобрения администратора')
                if json.loads(r['route']).get('delivery') and not capable(c,user['id']):raise HTTPException(409,'Обновите водительское приложение для доставки')
                if r['status']!='searching' or assigned(c,user['id']): raise HTTPException(409,'Заказ уже принят или у вас есть поездка')
                if dispatch_config(c)['enabled']:
                    offer=c.execute("SELECT * FROM dispatch_offers WHERE ride_id=? AND driver_id=? AND status='active'",(rid,user['id'])).fetchone()
                    if not offer:raise HTTPException(409,'Предложение уже передано другому водителю')
                    c.execute("UPDATE dispatch_offers SET status='accepted' WHERE id=?",(offer['id'],))
                current=c.execute('SELECT * FROM drivers WHERE id=?',(user['id'],)).fetchone()
                if not current['online'] or not fresh(current): raise HTTPException(409,'Выйдите на линию со свежей геопозицией')
                c.execute('INSERT INTO driver_rides VALUES(?,?)',(rid,user['id']))
            else:
                if not link or link['driver_id']!=user['id']: raise HTTPException(403,'Это не ваш заказ')
                if r['status']==targets[action]: return snapshot(r)
                expected={'arrive':'assigned','start':'arrived','complete':'in_progress'}[action]
                if r['status']!=expected: raise HTTPException(409,'Статус заказа изменился')
            completed_transition(c,r,targets[action])
            waiting_transition(c,r,targets[action])
            c.execute('UPDATE rides SET status=?,driver=?,location=?,geometry=NULL,eta=NULL,version=version+1,updated=? WHERE id=?', (targets[action],user['profile'],current['location'] if action=='accept' else r['location'],time.time(),rid))
            return snapshot(c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone())
    @app.post('/v1/availability')
    def pickup(data: Pickup, passenger=Depends(owner)):
        with db() as c:
            rows=[d for d in c.execute("SELECT d.* FROM drivers d WHERE online=1 AND NOT EXISTS(SELECT 1 FROM driver_rides x JOIN rides r ON r.id=x.ride_id WHERE x.driver_id=d.id AND r.status IN ('assigned','arrived','in_progress'))").fetchall() if orders_allowed(c,d['id'])]
        with db() as c:cfg=dispatch_config(c)
        pickup_region=region_at(cfg,data.model_dump()) if cfg['enabled'] else 'all'
        candidates=[]
        for row in rows:
            loc=fresh(row)
            if loc and (not cfg['enabled'] or (pickup_region is not None and region_at(cfg,loc)==pickup_region)):
                distance=(loc['latitude']-data.latitude)**2+((loc['longitude']-data.longitude)*math.cos(math.radians(data.latitude)))**2
                if distance < .15**2: candidates.append((distance,loc))
        candidates.sort(key=lambda x:x[0])
        times=road_times([loc for _,loc in candidates],data.model_dump())
        return {'available_drivers':len(candidates),'eta_seconds':math.ceil(statistics.median(times)) if times else None,'estimated':True,'sample_drivers':len(times),'method':'median_road_time'}
