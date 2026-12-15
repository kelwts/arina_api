"""Read-only, admin-authenticated trip journal. Planned addresses and captured GPS are distinct."""
import json,math,time
from datetime import date,datetime,timedelta
from zoneinfo import ZoneInfo
from typing import Literal
from fastapi import Depends,HTTPException,Query
from .waiting import waiting_snapshot

TZ=ZoneInfo('Europe/Moscow')
STATUSES=('searching','assigned','arrived','in_progress','completed','cancelled')

def fresh_position(raw,now):
    try:
        p=json.loads(raw) if isinstance(raw,str) else raw
        lat,lon,t= float(p['latitude']),float(p['longitude']),float(p['measured_at'])
        if all(math.isfinite(v) for v in (lat,lon,t)) and -90<=lat<=90 and -180<=lon<=180 and -5<=now-t<=60:
            return {'latitude':lat,'longitude':lon,'measured_at':t}
    except (ValueError,TypeError,KeyError):pass
    return None

def attach_operations_admin(app,db,auth):
    with db() as c:c.execute('CREATE INDEX IF NOT EXISTS idx_admin_rides_created ON rides(created DESC,id DESC)')
    joins=' FROM rides r LEFT JOIN sessions s ON s.id=r.owner LEFT JOIN driver_rides dr ON dr.ride_id=r.id LEFT JOIN drivers d ON d.id=dr.driver_id '
    columns='r.*,s.name AS client_name,s.phone AS client_phone,dr.driver_id AS assigned_driver_id,d.profile AS current_driver'
    def serialize(row,detail=False):
        route=json.loads(row['route']);driver=json.loads(row['driver']) if row['driver'] else None
        current=json.loads(row['current_driver']) if row['current_driver'] else None
        result={'id':row['id'],'status':row['status'],'created_at':row['created'],'updated_at':row['updated'],
            'client':{'name':row['client_name'] or '', 'phone':row['client_phone'] or ''},
            'driver':({**(current or {}),**(driver or {})} if driver or current else None),'driver_id':row['assigned_driver_id'],
            'origin':route['origin'],'destination':route['destination'],'payment_method':route.get('payment_method','cash'),
            'payment_received_at':row['payment_received_at'],'completed_at':row['completed_at'],
            'completed_time_estimated':bool(row['completed_time_estimated']),'rating':row['rating'],**waiting_snapshot(row)}
        # Avoid writing times/locations for historical trips that were never captured.
        if detail:
            result.update({'options':route.get('options',{}),'fare_breakdown':route.get('fare_breakdown'),
                'trip_started_at':row['trip_started_at'],'start_location':json.loads(row['start_location']) if row['start_location'] else None,
                'end_location':json.loads(row['end_location']) if row['end_location'] else None,
                'last_driver_location':json.loads(row['location']) if row['location'] else None,
                'route_geometry':json.loads(row['geometry']) if row['geometry'] else None,'current_driver':current})
        return result
    @app.get('/admin-api/trips',dependencies=[Depends(auth)])
    def trips(q:str=Query(default='',max_length=120),status:Literal['all','searching','assigned','arrived','in_progress','completed','cancelled']='all',start:date|None=None,end:date|None=None,offset:int=Query(default=0,ge=0,le=1000000),limit:int=Query(default=30,ge=1,le=100)):
        if start and end and start>end:raise HTTPException(422,'Начало периода позже окончания')
        where=[];values=[]
        if status!='all':where.append('r.status=?');values.append(status)
        if start:where.append('r.created>=?');values.append(datetime.combine(start,datetime.min.time(),TZ).timestamp())
        if end:where.append('r.created<?');values.append(datetime.combine(end+timedelta(days=1),datetime.min.time(),TZ).timestamp())
        if q.strip():
            where.append("instr(searchfold(COALESCE(s.name,'')||' '||COALESCE(s.phone,'')||' '||COALESCE(json_extract(r.driver,'$.name'),'')||' '||COALESCE(json_extract(r.driver,'$.phone'),'')||' '||COALESCE(json_extract(r.driver,'$.plate'),'')||' '||COALESCE(json_extract(d.profile,'$.name'),'')||' '||COALESCE(json_extract(d.profile,'$.phone'),'')||' '||COALESCE(json_extract(d.profile,'$.plate'),'')||' '||r.id||' '||COALESCE(json_extract(r.route,'$.origin.label'),'')||' '||COALESCE(json_extract(r.route,'$.destination.label'),'')),?)>0")
            values.append(q.strip().casefold().replace('ё','е'))
        condition=' WHERE '+' AND '.join(where) if where else ''
        with db() as c:
            c.create_function('searchfold',1,lambda v:v.casefold().replace('ё','е'))
            total=c.execute('SELECT COUNT(*)'+joins+condition,values).fetchone()[0]
            rows=c.execute('SELECT '+columns+joins+condition+' ORDER BY r.created DESC,r.id DESC LIMIT ? OFFSET ?',values+[limit,offset]).fetchall()
            return {'items':[serialize(r) for r in rows],'total':total,'offset':offset,'limit':limit,'server_time':time.time()}
    @app.get('/admin-api/trips/{uid}',dependencies=[Depends(auth)])
    def trip(uid:str):
        with db() as c:
            row=c.execute('SELECT '+columns+joins+' WHERE r.id=?',(uid,)).fetchone()
            if row is None:raise HTTPException(404,'Поездка не найдена')
            return serialize(row,True)
    @app.get('/admin-api/overview',dependencies=[Depends(auth)])
    def overview():
        today=datetime.now(TZ).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        with db() as c:
            counts={s:0 for s in STATUSES};counts.update({r['status']:r['n'] for r in c.execute('SELECT status,COUNT(*) n FROM rides GROUP BY status')})
            daily=c.execute("SELECT COUNT(*),COALESCE(SUM(price+wait_fee),0) FROM rides WHERE status='completed' AND completed_at>=?",(today,)).fetchone()
            checks=c.execute("SELECT COUNT(*) FROM photo_checks WHERE status='pending'").fetchone()[0]
            online=c.execute('SELECT COUNT(*) FROM drivers WHERE online=1').fetchone()[0]
            fresh=c.execute('SELECT COUNT(*) FROM drivers WHERE online=1 AND location IS NOT NULL AND updated>=?',(time.time()-90,)).fetchone()[0]
            p=c.execute('SELECT published_revision,published_at,published FROM pricing_state WHERE id=1').fetchone()
            return {'counts':counts,'today_completed':daily[0],'today_total_rub':daily[1],'online':online,'online_recent':fresh,'pending_checks':checks,'published_at':p['published_at'],'published_revision':p['published_revision'],'zones':len(json.loads(p['published'])['zones']) if p['published'] else 0,'server_time':time.time()}
