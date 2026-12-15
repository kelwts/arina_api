from .driver_workspace import completed_transition
from .waiting import migrate_waiting, waiting_snapshot, waiting_transition
"""Persistent passenger API. No simulated transitions or driver movement."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from contextlib import contextmanager, asynccontextmanager
import asyncio
from typing import Literal
from uuid import uuid4
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
from .pricing import calculate, read_published
from .admin import attach_admin
from .drivers import attach_drivers, road_route
from .geocoding import resolve_address, canonical_label
from .delivery import Delivery, calculate_delivery, compatibility_comment, service as delivery_service, door_fee
from .fleet import active_notice

ACTIVE = ('searching', 'assigned', 'arrived', 'in_progress')
TRANSITIONS = {'searching': {'assigned', 'cancelled'}, 'assigned': {'arrived', 'cancelled'},
               'arrived': {'in_progress', 'cancelled'}, 'in_progress': {'completed'},
               'completed': set(), 'cancelled': set()}

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
class Point(Strict):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    label: str = Field(min_length=1, max_length=250)
    tariff_zone_id: str | None = Field(default=None,max_length=80)
class TripOptions(Strict):
    child: bool = False
    pet: bool = False
    baggage: bool = False
    store_stop: bool = False
    comment: str = Field(default='', max_length=500)
class Route(Strict):
    origin: Point
    destination: Point
    options: TripOptions = Field(default_factory=TripOptions)
    payment_method: Literal['cash','transfer'] = 'cash'
    delivery: Delivery | None = None
class RoutePreview(Strict):
    origin: Point
    destination: Point
class Contact(Strict):
    phone: str = Field(pattern=r'^\+?[0-9]{10,15}$')
    name: str = Field(default='', max_length=80)
class Order(Strict):
    quote_id: str
class Rating(Strict):
    stars: int = Field(ge=1, le=5)
class Driver(Strict):
    name: str = Field(min_length=1, max_length=80)
    car: str = Field(min_length=1, max_length=100)
    plate: str = Field(min_length=1, max_length=20)
    phone: str | None = Field(default=None, pattern=r'^\+?[0-9]{10,15}$')
class Location(Strict):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    measured_at: float
class Update(Strict):
    version: int = Field(ge=1)
    status: Literal['searching', 'assigned', 'arrived', 'in_progress', 'completed', 'cancelled']
    driver: Driver | None = None
    location: Location | None = None
    route: list[list[float]] | None = None  # GeoJSON order: longitude, latitude
    eta_seconds: int | None = Field(default=None, ge=0, le=86400)


def create_app(db_path: str | None = None, pricing_path: str | None = None,
               operator_token: str | None = None) -> FastAPI:
    db_path = db_path or os.getenv('EDU_DB_PATH', 'data/passenger.sqlite3')
    pricing_path = pricing_path or os.getenv('EDU_PRICING_PATH', 'data/pricing.json')
    operator_token = operator_token or os.getenv('EDU_OPERATOR_TOKEN', '')
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def db():
        conn = sqlite3.connect(db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, token_hash TEXT UNIQUE,
          phone TEXT NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS quotes(id TEXT PRIMARY KEY, owner TEXT NOT NULL,
          route TEXT NOT NULL, price INTEGER NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS rides(id TEXT PRIMARY KEY, owner TEXT NOT NULL,
          request_key TEXT NOT NULL, route TEXT NOT NULL, price INTEGER NOT NULL,
          status TEXT NOT NULL, version INTEGER NOT NULL, driver TEXT, location TEXT,
          geometry TEXT, eta INTEGER, updated REAL NOT NULL, created REAL NOT NULL,
          rating INTEGER, UNIQUE(owner,request_key));
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_owner ON rides(owner)
          WHERE status IN ('searching','assigned','arrived','in_progress');
        ''')
    with db() as c:
        if 'name' not in [r['name'] for r in c.execute('PRAGMA table_info(sessions)')]:
            c.execute("ALTER TABLE sessions ADD COLUMN name TEXT NOT NULL DEFAULT ''")
    with db() as c: migrate_waiting(c)
    os.chmod(db_path, 0o600)
    @asynccontextmanager
    async def lifespan(application):
        from .web_push import deliver_pending
        async def push_worker():
            while True:
                try:await asyncio.to_thread(deliver_pending,db)
                except asyncio.CancelledError:raise
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning('Web Push delivery deferred')
                await asyncio.sleep(3)
        task=asyncio.create_task(push_worker())
        try:yield
        finally:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
    app = FastAPI(lifespan=lifespan,title='ЕДУ — пассажирский API', version='0.3.0', docs_url=None, redoc_url=None)
    origins = [x.strip() for x in os.getenv('EDU_CORS_ORIGINS', '').split(',') if x.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins,
          allow_methods=['GET', 'POST'], allow_headers=['Authorization','Content-Type','Idempotency-Key'])

    def owner(authorization: str = Header(default='')) -> str:
        if not authorization.startswith('Bearer '): raise HTTPException(401, 'Нужен телефон для связи')
        digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
        with db() as c:
            row = c.execute('SELECT id FROM sessions WHERE token_hash=? AND expires>?', (digest,time.time())).fetchone()
        if row is None: raise HTTPException(401, 'Укажите телефон для связи заново')
        return row['id']

    def operator(authorization: str = Header(default='')):
        if len(operator_token) < 32: raise HTTPException(503, 'Диспетчерский доступ не настроен')
        if not hmac.compare_digest(authorization, 'Bearer '+operator_token): raise HTTPException(403, 'Нет доступа')

    def snapshot(row):
        return {'id': row['id'], 'status': row['status'], 'version': row['version'],
                **json.loads(row['route']), 'price_rub': row['price'],
                'driver': json.loads(row['driver']) if row['driver'] else None,
                'location': json.loads(row['location']) if row['location'] else None,
                'route_geometry': json.loads(row['geometry']) if row['geometry'] else [],
                'eta_seconds': row['eta'], 'updated_at': row['updated'],
                'payment_received_at':row['payment_received_at'],'completed_at':row['completed_at'],'completed_time_estimated':bool(row['completed_time_estimated']), 'rating': row['rating'], 'created_at': row['created'], **waiting_snapshot(row)}

    def owned(c, ride_id, user):
        row = c.execute('SELECT * FROM rides WHERE id=? AND owner=?', (ride_id,user)).fetchone()
        if row is None: raise HTTPException(404, 'Заказ не найден')
        return row

    @app.get('/v1/notice')
    def notice(response:Response,user: str = Depends(owner)):
        response.headers['Cache-Control']='no-store'
        with db() as c:return active_notice(c,'passenger')

    @app.get('/health')
    def health():
        with db() as c:
            try: configured=bool(read_published(c,pricing_path).get('zones'))
            except (OSError,ValueError): configured=False
        return {'status':'ok','mode':'passenger','storage':'sqlite','pricing_configured':configured}

    @app.post('/v1/sessions', status_code=201)
    def session(contact: Contact):
        # Phone is contact information, not an SMS-verified identity. Existing
        # sessions/history can never be retrieved just by supplying that phone.
        token, uid = secrets.token_urlsafe(32), str(uuid4())
        with db() as c:
            c.execute('INSERT INTO sessions(id,token_hash,phone,expires,name) VALUES(?,?,?,?,?)',
              (uid,hashlib.sha256(token.encode()).hexdigest(),contact.phone,time.time()+30*86400,contact.name.strip()))
        return {'token':token,'phone':contact.phone,'name':contact.name.strip()}

    @app.get('/v1/address')
    def address(lat: float = Query(ge=-90,le=90), lon: float = Query(ge=-180,le=180), user: str = Depends(owner)):
        return resolve_address(lat,lon)

    @app.get('/v1/delivery/options')
    def delivery_options(response:Response):
        response.headers['Cache-Control']='no-store'
        with db() as c:cfg=read_published(c,pricing_path)
        result=[]
        for kind in ['parcel','food','shopping']:
            try:result.append({'kind':kind,'prices':delivery_service(cfg,kind)['prices']})
            except ValueError:continue
        areas=[]
        for area,name in [('center','Центр'),('district','Район')]:
            try:areas.append({'area':area,'name':name,'prices':delivery_service(cfg,'parcel',area)['prices']})
            except ValueError:continue
        return {'enabled':bool(result),'kinds':result,'areas':areas,'door_fee_rub':door_fee(),'city_only':True}

    @app.post('/v1/quotes')
    def quote(route: Route, user: str = Depends(owner)):
        a,b = route.origin, route.destination
        canonical_label(a)
        canonical_label(b)
        if abs(a.latitude-b.latitude)<1e-7 and abs(a.longitude-b.longitude)<1e-7:
            raise HTTPException(422,'Выберите разные точки')
        try:
            with db() as c: config=read_published(c,pricing_path)
            if b.tariff_zone_id:
                target=next((z for z in config.get('zones',[]) if z['id']==b.tariff_zone_id and (z.get('category') in ('city','district','village','distance'))),None)
                if target is None:raise ValueError('Место назначения больше недоступно')
                # Preserve the passenger's street, house and landmark.
            result=calculate(config,(a.longitude,a.latitude),(b.longitude,b.latitude), baggage=route.options.baggage, store_stop=route.options.store_stop,destination_zone_id=b.tariff_zone_id)
            if route.delivery:
                result=calculate_delivery(config,result,route.delivery)
                route.options.comment=compatibility_comment(route.delivery)
        except (OSError,KeyError,ValueError,TypeError) as error:
            raise HTTPException(409,str(error) if route.delivery else 'Заказ пока недоступен: ценовые зоны для этого маршрута ещё не настроены')
        qid = str(uuid4())
        with db() as c:
            c.execute('INSERT INTO quotes VALUES(?,?,?,?,?)', (qid,user,json.dumps({**route.model_dump(exclude_none=True),'is_intercity':bool(result.get('is_intercity')), 'fare_breakdown':result.get('breakdown',[{'label':'Поездка','amount':result['price_rub']}])},ensure_ascii=False),result['price_rub'],time.time()+120))
        return {'id':qid,'price_rub':result['price_rub'],'currency':'RUB','expires_in':120}

    @app.post('/v1/route-preview')
    def route_preview(route: RoutePreview, response: Response, user: str = Depends(owner)):
        response.headers['Cache-Control'] = 'no-store'
        result = road_route(route.origin.model_dump(exclude_none=True), route.destination.model_dump(exclude_none=True))
        if result is None:
            raise HTTPException(503, 'Маршрут временно недоступен')
        return result

    @app.post('/v1/rides', status_code=201)
    def order(request: Order, user: str = Depends(owner), idempotency_key: str = Header(alias='Idempotency-Key',min_length=8,max_length=128)):
        with db() as c:
            existing = c.execute('SELECT * FROM rides WHERE owner=? AND request_key=?',(user,idempotency_key)).fetchone()
            if existing: return snapshot(existing)
            q = c.execute('SELECT * FROM quotes WHERE id=? AND owner=? AND expires>?',(request.quote_id,user,time.time())).fetchone()
            if not q: raise HTTPException(409,'Цена устарела. Рассчитайте маршрут заново')
            now, rid = time.time(), str(uuid4())
            try:
                c.execute('''INSERT INTO rides(id,owner,request_key,route,price,status,version,updated,created)
                  VALUES(?,?,?,?,?,'searching',1,?,?)''',(rid,user,idempotency_key,q['route'],q['price'],now,now))
            except sqlite3.IntegrityError:
                raise HTTPException(409,'У вас уже есть активный заказ')
            return snapshot(c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone())

    @app.get('/v1/rides/current')
    def current(user: str = Depends(owner)):
        with db() as c:
            row = c.execute("SELECT * FROM rides WHERE owner=? AND status IN ('searching','assigned','arrived','in_progress')",(user,)).fetchone()
            return snapshot(row) if row else None

    @app.get('/v1/rides')
    def history(user: str = Depends(owner)):
        with db() as c:
            return [snapshot(r) for r in c.execute('SELECT * FROM rides WHERE owner=? ORDER BY created DESC LIMIT 50',(user,))]

    @app.get('/v1/rides/{ride_id}')
    def get_ride(ride_id: str, user: str = Depends(owner)):
        with db() as c: return snapshot(owned(c,ride_id,user))

    @app.post('/v1/rides/{ride_id}/cancel')
    def cancel(ride_id: str, user: str = Depends(owner)):
        with db() as c:
            row = owned(c,ride_id,user)
            if row['status']=='cancelled': return snapshot(row)
            if row['status'] not in ('searching','assigned','arrived'): raise HTTPException(409,'Эту поездку уже нельзя отменить в приложении')
            waiting_transition(c,row,'cancelled')
            c.execute("UPDATE rides SET status='cancelled',version=version+1,updated=? WHERE id=?",(time.time(),ride_id))
            return snapshot(owned(c,ride_id,user))

    @app.post('/v1/rides/{ride_id}/rating')
    def rating(ride_id: str, request: Rating, user: str = Depends(owner)):
        with db() as c:
            row = owned(c,ride_id,user)
            if row['status'] not in ('in_progress','completed'): raise HTTPException(409,'Оценка доступна после начала поездки')
            c.execute('UPDATE rides SET rating=?,version=version+1,updated=? WHERE id=?',(request.stars,time.time(),ride_id))
            return snapshot(owned(c,ride_id,user))

    @app.get('/ops/rides', dependencies=[Depends(operator)])
    def pending():
        with db() as c:
            rows=c.execute("SELECT r.*,s.phone FROM rides r JOIN sessions s ON s.id=r.owner WHERE r.status IN ('searching','assigned','arrived','in_progress') ORDER BY r.created").fetchall()
            return [{**snapshot(r),'passenger_phone':r['phone']} for r in rows]

    @app.post('/ops/rides/{ride_id}', dependencies=[Depends(operator)])
    def update(ride_id: str, request: Update):
        with db() as c:
            row=c.execute('SELECT * FROM rides WHERE id=?',(ride_id,)).fetchone()
            if not row: raise HTTPException(404,'Заказ не найден')
            if row['version'] != request.version: raise HTTPException(409,'Заказ обновился, запросите актуальную версию')
            if request.status!=row['status'] and request.status not in TRANSITIONS[row['status']]:
                raise HTTPException(409,'Недопустимый переход статуса')
            if row['status'] in ('completed','cancelled'): raise HTTPException(409,'Заказ закрыт')
            if request.status=='assigned' and not (request.driver or row['driver']): raise HTTPException(422,'Нужны данные водителя')
            location = request.location.model_dump() if request.location else None
            if location:
                if not time.time()-120 <= location['measured_at'] <= time.time()+10: raise HTTPException(422,'Устаревшие координаты')
                old=json.loads(row['location']) if row['location'] else None
                if old and location['measured_at'] <= old['measured_at']: raise HTTPException(409,'Координаты устарели')
            geometry = request.route
            if geometry is not None:
                if len(geometry)>20000 or len(geometry)<2 or any(len(p)!=2 or not -180<=p[0]<=180 or not -90<=p[1]<=90 for p in geometry):
                    raise HTTPException(422,'Неверная дорожная геометрия')
            completed_transition(c,row,request.status)
            waiting_transition(c,row,request.status)
            changed_phase = request.status != row['status']
            c.execute('''UPDATE rides SET status=?,version=version+1,driver=?,location=?,geometry=?,eta=?,updated=? WHERE id=?''',
              (request.status, request.driver.model_dump_json() if request.driver else row['driver'],
               json.dumps(location) if location else row['location'],
               json.dumps(geometry) if geometry is not None else None if changed_phase else row['geometry'],
               request.eta_seconds if request.eta_seconds is not None else None if changed_phase else row['eta'], time.time(),ride_id))
            return snapshot(c.execute('SELECT * FROM rides WHERE id=?',(ride_id,)).fetchone())
    from .web_push import attach_web_push
    attach_web_push(app,db,owner)
    attach_drivers(app,db,owner,operator,snapshot)
    attach_admin(app,db,pricing_path)
    from .max_fallback import attach_max_fallback
    attach_max_fallback(app,db,operator,snapshot)
    return app
