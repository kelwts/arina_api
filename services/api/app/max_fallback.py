"""Server-authoritative handoff to MAX after 60 seconds. Never clone a ride."""
import json,os,time
from fastapi import Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from .waiting import waiting_transition
from .driver_workspace import completed_transition

ACTIVE=('assigned','arrived','in_progress')
class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class Profile(Strict):
    name:str=Field(min_length=1,max_length=80)
    car:str=Field(min_length=1,max_length=100)
    plate:str=Field(min_length=1,max_length=20)
    phone:str|None=Field(default=None,pattern=r'^\+?[0-9]{10,15}$')
class Offer(Strict):
    driver_uid:int=Field(gt=0,le=9223372036854775807)
    profile:Profile
class Command(Strict):driver_uid:int=Field(gt=0,le=9223372036854775807)

def exported(c,rid):return c.execute('SELECT 1 FROM max_fallback_rides WHERE ride_id=?',(rid,)).fetchone() is not None

def expire(c,stamp):
    c.execute("UPDATE max_fallback_offers SET status='expired' WHERE status='active' AND expires<=?",(stamp,))
    c.execute("UPDATE max_fallback_offers SET status='withdrawn' WHERE status='active' AND ride_id IN (SELECT id FROM rides WHERE status!='searching')")

def attach_max_fallback(app,db,operator,snapshot):
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS max_fallback_rides(ride_id TEXT PRIMARY KEY REFERENCES rides(id),driver_uid INTEGER,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS max_fallback_offers(id INTEGER PRIMARY KEY,ride_id TEXT NOT NULL REFERENCES rides(id),driver_uid INTEGER NOT NULL,profile TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,notified INTEGER NOT NULL DEFAULT 0);
        CREATE UNIQUE INDEX IF NOT EXISTS max_offer_ride ON max_fallback_offers(ride_id) WHERE status='active';
        CREATE UNIQUE INDEX IF NOT EXISTS max_offer_driver ON max_fallback_offers(driver_uid) WHERE status='active';''')
    def since():
        try:return float(os.environ.get('EDU_MAX_FALLBACK_SINCE','0'))
        except ValueError:return 0
    def ride(c,rid):
        r=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
        if not r:raise HTTPException(404,'Заказ не найден')
        return r
    def state(c,r):
        data=snapshot(r);link=c.execute('SELECT driver_uid FROM max_fallback_rides WHERE ride_id=?',(r['id'],)).fetchone()
        data['max_driver_uid']=link['driver_uid'] if link else None
        data['tried']=[x['driver_uid'] for x in c.execute("SELECT driver_uid FROM max_fallback_offers WHERE ride_id=? AND status IN ('expired','declined')",(r['id'],))]
        active=c.execute("SELECT * FROM max_fallback_offers WHERE ride_id=? AND status='active'",(r['id'],)).fetchone()
        data['max_offer']=dict(active) if active else None
        if link and link['driver_uid'] and r['status'] in ACTIVE:
            data['passenger']=dict(c.execute('SELECT name,phone FROM sessions WHERE id=?',(r['owner'],)).fetchone())
        return data
    @app.get('/ops/max-fallback',dependencies=[Depends(operator)])
    def pending():
        with db() as c:
            stamp=time.time();expire(c,stamp);start=since()
            rows=c.execute("SELECT r.* FROM rides r WHERE (r.status='searching' AND r.created<=? AND r.created>=? AND ?>0) OR r.id IN (SELECT ride_id FROM max_fallback_rides) ORDER BY r.created",(stamp-60,start,start)).fetchall()
            # Terminal cards are kept one day for cancellation/completion reconciliation.
            rows=[r for r in rows if r['status'] in ('searching',*ACTIVE) or r['updated']>stamp-86400]
            return {'enabled':start>0,'rows':[state(c,r) for r in rows]}
    @app.post('/ops/max-fallback/{rid}/offer',dependencies=[Depends(operator)])
    def offer(rid:str,data:Offer):
        with db() as c:
            stamp=time.time();expire(c,stamp);r=ride(c,rid)
            if since()<=0 or r['created']<since() or r['created']>stamp-60 or r['status']!='searching':raise HTTPException(409,'Резервный поиск пока недоступен')
            existing=c.execute("SELECT * FROM max_fallback_offers WHERE ride_id=? AND status='active'",(rid,)).fetchone()
            if existing:
                if existing['driver_uid']==data.driver_uid:return state(c,r)
                raise HTTPException(409,'Заказ уже предложен другому водителю')
            if c.execute("SELECT 1 FROM max_fallback_offers WHERE driver_uid=? AND status='active'",(data.driver_uid,)).fetchone():raise HTTPException(409,'У водителя уже есть предложение')
            if c.execute("SELECT 1 FROM max_fallback_rides f JOIN rides r ON r.id=f.ride_id WHERE f.driver_uid=? AND r.status IN ('assigned','arrived','in_progress')",(data.driver_uid,)).fetchone():raise HTTPException(409,'Водитель занят')
            if c.execute("SELECT 1 FROM max_fallback_offers WHERE ride_id=? AND driver_uid=? AND status IN ('declined','expired')",(rid,data.driver_uid)).fetchone():raise HTTPException(409,'Этот водитель уже пропустил заказ')
            c.execute('INSERT OR IGNORE INTO max_fallback_rides VALUES(?,NULL,?)',(rid,stamp))
            c.execute("UPDATE dispatch_offers SET status='withdrawn' WHERE ride_id=? AND status='active'",(rid,))
            c.execute("INSERT INTO max_fallback_offers(ride_id,driver_uid,profile,status,created,expires) VALUES(?,?,?,'active',?,?)",(rid,data.driver_uid,data.profile.model_dump_json(),stamp,stamp+15))
            return state(c,r)
    @app.post('/ops/max-fallback/{rid}/{action}',dependencies=[Depends(operator)])
    def command(rid:str,action:str,data:Command):
        with db() as c:
            stamp=time.time();expire(c,stamp);r=ride(c,rid)
            link=c.execute('SELECT * FROM max_fallback_rides WHERE ride_id=?',(rid,)).fetchone()
            if not link:raise HTTPException(409,'Заказ не передан в MAX')
            active=c.execute("SELECT * FROM max_fallback_offers WHERE ride_id=? AND driver_uid=? AND status='active'",(rid,data.driver_uid)).fetchone()
            if action in ('notified','decline'):
                if not active:raise HTTPException(409,'Предложение уже недоступно')
                c.execute('UPDATE max_fallback_offers SET '+("notified=1" if action=='notified' else "status='declined'")+' WHERE id=?',(active['id'],))
                return state(c,r)
            if action=='accept':
                if link['driver_uid']==data.driver_uid and r['status'] in (*ACTIVE,'completed'):return state(c,r)
                if not active or r['status']!='searching':raise HTTPException(409,'Заказ уже недоступен')
                if c.execute("SELECT 1 FROM max_fallback_rides f JOIN rides r ON r.id=f.ride_id WHERE f.driver_uid=? AND r.status IN ('assigned','arrived','in_progress')",(data.driver_uid,)).fetchone():raise HTTPException(409,'У водителя уже есть поездка')
                c.execute('UPDATE max_fallback_rides SET driver_uid=? WHERE ride_id=?',(data.driver_uid,rid))
                c.execute("UPDATE max_fallback_offers SET status='accepted' WHERE id=?",(active['id'],))
                c.execute("UPDATE rides SET status='assigned',driver=?,location=NULL,geometry=NULL,eta=NULL,version=version+1,updated=? WHERE id=?",(active['profile'],stamp,rid))
            else:
                if link['driver_uid']!=data.driver_uid:raise HTTPException(403,'Это не ваш заказ')
                target={'arrive':'arrived','start':'in_progress','complete':'completed','cancel':'cancelled'}.get(action)
                if target is None:raise HTTPException(404,'Команда не найдена')
                if r['status']==target:return state(c,r)
                expected={'arrive':('assigned',),'start':('arrived',),'complete':('in_progress',),'cancel':('assigned','arrived')}[action]
                if r['status'] not in expected:raise HTTPException(409,'Статус заказа изменился')
                completed_transition(c,r,target);waiting_transition(c,r,target)
                c.execute('UPDATE rides SET status=?,geometry=NULL,eta=NULL,version=version+1,updated=? WHERE id=?',(target,stamp,rid))
            return state(c,ride(c,rid))
