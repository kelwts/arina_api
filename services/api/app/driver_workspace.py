"""Declared experience, approved portrait, trip earnings and manual receipts."""
import json,time
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from typing import Literal
from fastapi import Depends,HTTPException,Query,Response
from pydantic import BaseModel,ConfigDict,Field
TZ=ZoneInfo('Europe/Moscow')
class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class Experience(Strict):experience_since:int=Field(ge=1966,le=2100,strict=True)
class Portrait(Strict):check_id:str=Field(min_length=1,max_length=80)
class Receipt(Strict):payment_method:Literal['cash','transfer']

def init_workspace(db):
    with db() as c:
        c.execute('CREATE INDEX IF NOT EXISTS idx_driver_rides_driver ON driver_rides(driver_id,ride_id)')
        c.execute('CREATE TABLE IF NOT EXISTS driver_details(driver_id TEXT PRIMARY KEY REFERENCES drivers(id),experience_since INTEGER,avatar BLOB,avatar_updated REAL)')
        columns={r['name'] for r in c.execute('PRAGMA table_info(rides)')}
        for name,kind in [('completed_at','REAL'),('completed_time_estimated','INTEGER NOT NULL DEFAULT 0'),('payment_received_at','REAL'),('payment_confirmed_by','TEXT')]:
            if name not in columns:c.execute(f'ALTER TABLE rides ADD COLUMN {name} {kind}')
        c.execute("UPDATE rides SET completed_at=updated,completed_time_estimated=1 WHERE status='completed' AND completed_at IS NULL")

def profile_details(c,uid):
    row=c.execute('SELECT experience_since,avatar_updated FROM driver_details WHERE driver_id=?',(uid,)).fetchone()
    year=row['experience_since'] if row else None
    count=c.execute("SELECT COUNT(*) FROM driver_rides d JOIN rides r ON r.id=d.ride_id WHERE d.driver_id=? AND r.status='completed'",(uid,)).fetchone()[0]
    ratings=c.execute("SELECT AVG(r.rating),COUNT(r.rating) FROM driver_rides d JOIN rides r ON r.id=d.ride_id WHERE d.driver_id=? AND r.status='completed'",(uid,)).fetchone()
    return {'rating':round(ratings[0],2) if ratings[0] is not None else None,'rating_count':ratings[1],'experience_since':year,'experience_years':datetime.now(TZ).year-year if year else None,'profile_complete':year is not None,'completed_trips':count,'avatar_updated':row['avatar_updated'] if row else None}

def completed_transition(c,row,target):
    if target=='completed' and row['status']!='completed':
        from .operations import fresh_position
        now=time.time();pos=fresh_position(row['location'],now)
        c.execute('UPDATE rides SET completed_at=?,completed_time_estimated=0,end_location=? WHERE id=?',(now,json.dumps(pos) if pos else None,row['id']))

def owned_driver_ride(c,rid,uid):
    row=c.execute('SELECT r.* FROM rides r JOIN driver_rides d ON d.ride_id=r.id WHERE r.id=? AND d.driver_id=?',(rid,uid)).fetchone()
    if row is None:raise HTTPException(404,'Ваш заказ не найден')
    return row

def attach_workspace(app,db,driver,owner,snapshot):
    @app.post('/driver/v1/profile')
    def update_profile(data:Experience,user=Depends(driver)):
        year=datetime.now(TZ).year
        if not year-60<=data.experience_since<=year:raise HTTPException(422,'Укажите год начала стажа: не в будущем и не более 60 лет назад')
        with db() as c:
            c.execute('INSERT INTO driver_details(driver_id,experience_since) VALUES(?,?) ON CONFLICT(driver_id) DO UPDATE SET experience_since=excluded.experience_since',(user['id'],data.experience_since))
            return profile_details(c,user['id'])
    @app.post('/driver/v1/avatar')
    def use_portrait(data:Portrait,user=Depends(driver)):
        with db() as c:
            row=c.execute("SELECT p.image FROM photo_checks k JOIN check_photos p ON p.check_id=k.id AND p.slot='selfie' WHERE k.id=? AND k.driver_id=? AND k.kind='selfie' AND k.status='approved'",(data.check_id,user['id'])).fetchone()
            if row is None:raise HTTPException(409,'Аватар можно выбрать из одобренного селфи')
            c.execute('INSERT INTO driver_details(driver_id,avatar,avatar_updated) VALUES(?,?,?) ON CONFLICT(driver_id) DO UPDATE SET avatar=excluded.avatar,avatar_updated=excluded.avatar_updated',(user['id'],row['image'],time.time()))
            return profile_details(c,user['id'])
    def avatar(c,uid):
        r=c.execute('SELECT avatar FROM driver_details WHERE driver_id=?',(uid,)).fetchone()
        if not r or not r['avatar']:raise HTTPException(404,'Аватар не установлен')
        return Response(bytes(r['avatar']),media_type='image/jpeg',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    @app.get('/driver/v1/avatar')
    def own_avatar(user=Depends(driver)):
        with db() as c:return avatar(c,user['id'])
    def passenger_driver(c,rid,uid):
        r=c.execute('SELECT d.driver_id,r.status,r.completed_at FROM driver_rides d JOIN rides r ON r.id=d.ride_id WHERE r.id=? AND r.owner=?',(rid,uid)).fetchone()
        if not r or r['status']=='cancelled' or (r['status']=='completed' and time.time()-(r['completed_at'] or 0)>86400):raise HTTPException(404,'Профиль водителя недоступен')
        return r['driver_id']
    @app.get('/v1/rides/{rid}/driver-profile')
    def public_profile(rid:str,user=Depends(owner)):
        with db() as c:
            uid=passenger_driver(c,rid,user)
            p=json.loads(c.execute('SELECT profile FROM drivers WHERE id=?',(uid,)).fetchone()[0])
            return {k:p.get(k,'') for k in ('name','car','plate')}|profile_details(c,uid)
    @app.get('/v1/rides/{rid}/driver-avatar')
    def public_avatar(rid:str,user=Depends(owner)):
        with db() as c:return avatar(c,passenger_driver(c,rid,user))
    @app.post('/driver/v1/rides/{rid}/settle')
    def settle(rid:str,data:Receipt,user=Depends(driver)):
        with db() as c:
            r=owned_driver_ride(c,rid,user['id'])
            if r['status'] not in ('in_progress','completed'):raise HTTPException(409,'Подтвердить оплату можно в конце поездки')
            method=json.loads(r['route']).get('payment_method','cash')
            if method!=data.payment_method:raise HTTPException(409,'Способ оплаты отличается от указанного в заказе')
            if r['payment_received_at'] is None:
                completed_transition(c,r,'completed')
                c.execute("UPDATE rides SET status='completed',payment_received_at=?,payment_confirmed_by=?,version=version+1,updated=? WHERE id=?",(time.time(),user['id'],time.time(),rid))
            return snapshot(c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone())
    @app.get('/driver/v1/earnings')
    def earnings(period:Literal['today','week','month']='today',offset:int=Query(default=0,ge=0,le=100000),user=Depends(driver)):
        now=datetime.now(TZ);start=now.replace(hour=0,minute=0,second=0,microsecond=0)
        if period=='week':start-=timedelta(days=6)
        if period=='month':start=start.replace(day=1)
        with db() as c:
            rows=c.execute("SELECT r.* FROM rides r JOIN driver_rides d ON d.ride_id=r.id WHERE d.driver_id=? AND r.status='completed' AND r.completed_at>=? AND r.completed_at<=? ORDER BY r.completed_at DESC,r.id DESC",(user['id'],start.timestamp(),now.timestamp())).fetchall()
            totals={'cash':0,'transfer':0};received={'cash':0,'transfer':0}
            days={}
            for r in rows:
                method=json.loads(r['route']).get('payment_method','cash');amount=r['price']+r['wait_fee'];totals[method]+=amount
                if r['payment_received_at'] is not None:received[method]+=amount
                day=datetime.fromtimestamp(r['completed_at'],TZ).strftime('%Y-%m-%d');days[day]=days.get(day,0)+amount
            day_cursor=start.date()
            while day_cursor<=now.date():
                days.setdefault(day_cursor.isoformat(),0);day_cursor+=timedelta(days=1)
            return {'period':period,'total_rub':sum(totals.values()),'cash_rub':totals['cash'],'transfer_rub':totals['transfer'],'received_cash_rub':received['cash'],'received_transfer_rub':received['transfer'],'unconfirmed_rub':sum(totals.values())-sum(received.values()),'trip_count':len(rows),'days':[{'date':k,'day':datetime.strptime(k,'%Y-%m-%d').strftime('%d.%m'),'amount':v} for k,v in sorted(days.items())], 'history':[snapshot(r) for r in rows[offset:offset+50]],'has_more':len(rows)>offset+50}
