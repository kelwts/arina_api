"""Password-protected pricing administration; cookie + CSRF, atomic publication."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from threading import Lock
import httpx
from fastapi import Depends, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from .pricing import Config, Strict, calculate, read_published, seed, validate_config
from .fleet import attach_fleet_admin
from .dispatch import attach_dispatch_admin
from .operations import attach_operations_admin
from .private_releases import attach_private_releases
from .intercity import catalogue

COOKIE='edu_admin'
def password_hash(password, salt=None):
    salt=salt or secrets.token_hex(16)
    digest=hashlib.scrypt(password.encode(),salt=salt.encode(),n=16384,r=8,p=1).hex()
    return salt+':'+digest

def attach_admin(app, db, pricing_path):
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS admin_sessions(token_hash TEXT PRIMARY KEY,csrf TEXT,expires REAL);
        CREATE TABLE IF NOT EXISTS admin_attempts(ip TEXT PRIMARY KEY,window REAL,count INTEGER);
        CREATE TABLE IF NOT EXISTS pricing_state(id INTEGER PRIMARY KEY,revision INTEGER,draft TEXT,published TEXT,published_revision INTEGER,published_at REAL);
        CREATE TABLE IF NOT EXISTS pricing_history(revision INTEGER PRIMARY KEY,config TEXT,created REAL);
        ''')
        c.execute('INSERT OR IGNORE INTO pricing_state VALUES(1,0,?,NULL,NULL,NULL)',(json.dumps(seed()),))
    origin=os.getenv('EDU_ADMIN_ORIGIN','https://admin.podslux.ru:8443')
    allowed_origins={origin}
    if origin in {'https://admin.podslux.ru','https://admin.podslux.ru:8443'}:
        allowed_origins.update({'https://admin.podslux.ru','https://admin.podslux.ru:8443'})
    secure=os.getenv('EDU_ADMIN_SECURE_COOKIE','1')!='0'
    def csrf_origin(request):
        if request.headers.get('origin') not in allowed_origins:raise HTTPException(403,'Недопустимый источник запроса')
    def auth(request:Request):
        token=request.cookies.get(COOKIE,'')
        with db() as c:
            row=c.execute('SELECT csrf FROM admin_sessions WHERE token_hash=? AND expires>?',(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
        if row is None:raise HTTPException(401,'Войдите в админку')
        return row['csrf']
    def mutate(request:Request,csrf=Depends(auth),x_csrf_token:str=Header(default='')):
        csrf_origin(request)
        if not hmac.compare_digest(csrf,x_csrf_token):raise HTTPException(403,'Обновите страницу и повторите действие')
    attach_fleet_admin(app,db,auth,mutate)
    attach_dispatch_admin(app,db,auth,mutate)
    attach_operations_admin(app,db,auth)
    attach_private_releases(app,auth)
    class Login(Strict):
        password:str=Field(min_length=1,max_length=200)
    class Draft(Strict):
        revision:int=Field(ge=0)
        config:Config
    class Version(Strict):
        revision:int=Field(ge=0)
    class Restore(Version):
        source_revision:int=Field(ge=0)
    class Point(Strict):
        latitude:float=Field(ge=-90,le=90)
        longitude:float=Field(ge=-180,le=180)
    class Check(Strict):
        origin:Point
        destination:Point
        band:str='day'
        distance_km:float|None=Field(default=None,gt=0,lt=2000)
        roundtrip:bool=False
        baggage:bool=False
        store_stop:bool=False
        towing:bool=False
    def state(c):
        row=c.execute('SELECT * FROM pricing_state WHERE id=1').fetchone()
        return {'revision':row['revision'],'config':json.loads(row['draft']),
            'published_revision':row['published_revision'],'published_at':row['published_at'],
            'published_zone_count':len(json.loads(row['published'])['zones']) if row['published'] else 0}
    def version(c,rev):
        if c.execute('SELECT revision FROM pricing_state WHERE id=1').fetchone()['revision']!=rev:
            raise HTTPException(409,'Правила изменились в другой вкладке. Обновите страницу перед сохранением')
    def valid(config):
        try:validate_config(config)
        except ValueError as e:raise HTTPException(422,str(e))
    @app.post('/admin-api/login')
    def login(data:Login,request:Request,response:Response):
        csrf_origin(request)
        configured=os.getenv('EDU_ADMIN_PASSWORD_HASH','')
        if not configured:raise HTTPException(503,'Вход администратора ещё не настроен')
        ip=request.client.host if request.client else 'unknown'
        with db() as c:
            c.execute('DELETE FROM admin_sessions WHERE expires<?',(time.time(),))
            old=c.execute('SELECT * FROM admin_attempts WHERE ip=?',(ip,)).fetchone()
            count=old['count'] if old and old['window']>time.time()-900 else 0
            start=old['window'] if count else time.time()
            if count>=10:raise HTTPException(429,'Слишком много попыток. Повторите через 15 минут')
            c.execute('INSERT OR REPLACE INTO admin_attempts VALUES(?,?,?)',(ip,start,count+1))
        try:ok=hmac.compare_digest(password_hash(data.password,configured.split(':')[0]),configured)
        except (ValueError,TypeError):ok=False
        if not ok:raise HTTPException(401,'Неверный пароль')
        token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(24)
        with db() as c:
            c.execute('DELETE FROM admin_attempts WHERE ip=?',(ip,))
            c.execute('INSERT INTO admin_sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),csrf,time.time()+28800))
        response.set_cookie(COOKIE,token,max_age=28800,httponly=True,secure=secure,samesite='strict',path='/')
        response.headers['Cache-Control']='no-store'
        return {'csrf':csrf}
    @app.get('/admin-api/session')
    def session(response:Response,csrf=Depends(auth)):
        response.headers['Cache-Control']='no-store'
        return {'csrf':csrf}
    @app.post('/admin-api/logout',dependencies=[Depends(mutate)])
    def logout(request:Request,response:Response):
        with db() as c:c.execute('DELETE FROM admin_sessions WHERE token_hash=?',(hashlib.sha256(request.cookies.get(COOKIE,'').encode()).hexdigest(),))
        response.delete_cookie(COOKIE,path='/');return {'ok':True}
    @app.get('/v1/intercity')
    def passenger_intercity(response:Response):
        response.headers['Cache-Control']='no-store'
        with db() as c:config=read_published(c,pricing_path)
        return {'rows':catalogue(config),'notice':config.get('intercity_note','')}

    @app.get('/v1/destinations')
    def passenger_destinations(response:Response):
        response.headers['Cache-Control']='no-store'
        with db() as c:config=read_published(c,pricing_path)
        from shapely.geometry import Polygon
        rows=[]; seen=set()
        for z in sorted(config.get('zones',[]),key=lambda z:z.get('priority',0),reverse=True):
            if z.get('category') not in ('city','district','village','distance'):continue
            key=' '.join(re.sub(r'\b(деревня|село|поселок|пгт)\b','',z['name'].lower().replace('ё','е')).split())
            if key in seen:continue
            seen.add(key)
            # Representative point is guaranteed inside even a concave zone.
            shape=Polygon(z['ring']);point=shape.centroid
            if not shape.covers(point):point=shape.representative_point()
            rows.append({'id':z['id'],'label':z['name'].replace(' · межгород',' · центр'),'latitude':point.y,'longitude':point.x})
        return {'rows':rows}

    @app.get('/v1/tariffs')
    def passenger_tariffs(response:Response):
        response.headers['Cache-Control']='no-store'
        with db() as c:config=read_published(c,pricing_path)
        from .tariff_catalogue import tariff_catalogue
        return {'rows':tariff_catalogue(config)}

    @app.get('/admin-api/pricing',dependencies=[Depends(auth)])
    def get_state(response:Response):
        response.headers['Cache-Control']='no-store'
        with db() as c:return state(c)
    @app.put('/admin-api/pricing/draft',dependencies=[Depends(mutate)])
    def save(data:Draft):
        valid(data.config)
        with db() as c:
            version(c,data.revision)
            c.execute('UPDATE pricing_state SET draft=?,revision=revision+1 WHERE id=1',(data.config.model_dump_json(),))
            return state(c)
    @app.post('/admin-api/pricing/publish',dependencies=[Depends(mutate)])
    def publish(data:Version):
        with db() as c:
            version(c,data.revision)
            config=Config.model_validate(json.loads(c.execute('SELECT draft FROM pricing_state WHERE id=1').fetchone()['draft']))
            valid(config)
            if not any(z.category!='overlay' for z in config.zones):raise HTTPException(422,'Сначала нарисуйте хотя бы одну ценовую зону')
            if c.execute('SELECT published_revision FROM pricing_state WHERE id=1').fetchone()['published_revision']==data.revision:return state(c)
            now=time.time();serialized=config.model_dump_json()
            c.execute('INSERT INTO pricing_history VALUES(?,?,?)',(data.revision,serialized,now))
            c.execute('UPDATE pricing_state SET published=?,published_revision=?,published_at=? WHERE id=1',(serialized,data.revision,now))
            return state(c)
    @app.get('/admin-api/pricing/history',dependencies=[Depends(auth)])
    def history():
        with db() as c:return [{'revision':r['revision'],'created':r['created'],'zones':len(json.loads(r['config'])['zones'])} for r in c.execute('SELECT * FROM pricing_history ORDER BY revision DESC LIMIT 30')]
    @app.post('/admin-api/pricing/restore',dependencies=[Depends(mutate)])
    def restore(data:Restore):
        with db() as c:
            version(c,data.revision)
            row=c.execute('SELECT config FROM pricing_history WHERE revision=?',(data.source_revision,)).fetchone()
            if not row:raise HTTPException(404,'Версия не найдена')
            c.execute('UPDATE pricing_state SET draft=?,revision=revision+1 WHERE id=1',(row['config'],))
            return state(c)
    @app.post('/admin-api/pricing/check',dependencies=[Depends(mutate)])
    def check(data:Check):
        with db() as c:config=json.loads(c.execute('SELECT draft FROM pricing_state WHERE id=1').fetchone()['draft'])
        try:return calculate(config,(data.origin.longitude,data.origin.latitude),(data.destination.longitude,data.destination.latitude),data.band,data.distance_km,data.roundtrip,data.baggage,data.store_stop,data.towing)
        except ValueError as e:raise HTTPException(409,str(e))
    search_lock=Lock();last_search=[0.0];cache={}
    gazetteer=json.loads(Path(__file__).with_name('places.json').read_text())['places']
    def normalize(value):return re.sub(r'[^a-zа-я0-9 ]',' ',value.lower().replace('ё','е'))

    @app.get('/admin-api/places',dependencies=[Depends(auth)])
    def places(q:str):
        q=q.strip()
        if not 2<=len(q)<=120:raise HTTPException(422,'Введите название населённого пункта')
        normalized=normalize(re.sub(r'\([^)]*\)','',q))
        words=normalized.split()
        if 'мамыково' in words:words=[w for w in words if w not in ('степное','лесное')]
        if not words:raise HTTPException(422,'Введите название населённого пункта')
        matches=[]
        for p in gazetteer:
            if any(all(word in normalize(alias) for word in words) for alias in p['aliases']):matches.append(p)
        if matches:
            matches.sort(key=lambda p:(normalize(p['name'])!=normalized,p['distance_km']))
            return [{'name':p['name'],'label':p['name']+(', '+p['area'] if p.get('area') else '')+' · '+str(p['distance_km']).replace('.',',')+' км от Нурлата',
                'latitude':p['latitude'],'longitude':p['longitude'],'source':'GeoNames'} for p in matches[:8]]
        with search_lock:
            if q in cache and cache[q][0]>time.time()-86400:return cache[q][1]
            if time.time()-last_search[0]<1:raise HTTPException(429,'Подождите секунду перед следующим поиском')
            last_search[0]=time.time()
            try:
                url=os.getenv('EDU_GEOCODER_URL','https://photon.komoot.io/api/')
                r=httpx.get(url,params={'q':q,'lat':54.43,'lon':50.81,'limit':6},headers={'User-Agent':'EDU-zone-admin/0.4 (+https://admin.podslux.ru:8443/admin/)'},timeout=12)
                r.raise_for_status();data=r.json()
                items=[]
                for f in data['features']:
                    p=f['properties'];lon,lat=f['geometry']['coordinates'][:2]
                    if not -90<=lat<=90 or not -180<=lon<=180:continue
                    label=', '.join(dict.fromkeys(str(p[k]) for k in ['name','city','district','county','state','country'] if p.get(k)))
                    items.append({'name':p.get('name',q),'label':label,'latitude':lat,'longitude':lon})
            except (httpx.HTTPError,ValueError,KeyError,TypeError):raise HTTPException(502,'Поиск временно недоступен. Можно найти место, перемещая карту')
            if len(cache)>300:cache.clear()
            cache[q]=(time.time(),items);return items
    @app.middleware('http')
    async def admin_headers(request,call_next):
        response=await call_next(request)
        if request.url.path.startswith(('/admin/','/admin-api/')):
            response.headers['X-Frame-Options']='DENY'
            response.headers['Referrer-Policy']='strict-origin-when-cross-origin'
            response.headers['Cache-Control']='no-store'
            response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://tile.openstreetmap.org; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        return response
    static=Path(os.getenv('EDU_ADMIN_STATIC_DIR',str(Path(__file__).resolve().parents[3]/'apps/admin/dist')))
    if static.is_dir():
        @app.get('/admin',include_in_schema=False)
        def admin_redirect():return RedirectResponse('/admin/')
        app.mount('/admin',StaticFiles(directory=str(static),html=True),name='admin')
