"""Server-owned arrival clock. Fare and waiting fee remain separate."""
import math,time,json

def migrate_waiting(c):
    columns={r['name'] for r in c.execute('PRAGMA table_info(rides)')}
    for name,kind in [('trip_started_at','REAL'),('start_location','TEXT'),('end_location','TEXT'),('arrived_at','REAL'),('waiting_ended_at','REAL'),('wait_fee','INTEGER NOT NULL DEFAULT 0'),('free_wait_seconds','INTEGER NOT NULL DEFAULT 300'),('wait_rate','INTEGER NOT NULL DEFAULT 5')]:
        if name not in columns:c.execute(f'ALTER TABLE rides ADD COLUMN {name} {kind}')
    # Existing waiting trips have no reliable arrival timestamp: do not invent one.

def waiting_fee(row,now=None):
    if row['arrived_at'] is None or row['status']!='arrived':return row['wait_fee']
    extra=max(0,(time.time() if now is None else now)-row['arrived_at']-row['free_wait_seconds'])
    return math.ceil(extra/60)*row['wait_rate']

def waiting_snapshot(row):
    now=time.time();fee=waiting_fee(row,now)
    return {'arrived_at':row['arrived_at'],'waiting_ended_at':row['waiting_ended_at'],
      'free_wait_seconds':row['free_wait_seconds'],'wait_per_minute_rub':row['wait_rate'],
      'wait_fee_rub':fee,'server_time':now,'base_price_rub':row['price'],'price_rub':row['price']+fee}

def waiting_transition(c,row,target):
    if target==row['status']:return
    now=time.time()
    if target=='in_progress':
        from .operations import fresh_position
        pos=fresh_position(row['location'],now)
        c.execute('UPDATE rides SET trip_started_at=?,start_location=? WHERE id=?',(now,json.dumps(pos) if pos else None,row['id']))
    if target=='arrived':
        published=c.execute('SELECT published FROM pricing_state WHERE id=1').fetchone()
        settings=json.loads(published['published']).get('settings',{}) if published and published['published'] else {}
        free=int(settings.get('free_wait_minutes',5))*60;rate=int(settings.get('wait_per_minute',5))
        c.execute('UPDATE rides SET arrived_at=?,waiting_ended_at=NULL,wait_fee=0,free_wait_seconds=?,wait_rate=? WHERE id=?',(now,free,rate,row['id']))
    elif row['status']=='arrived':
        fee=waiting_fee(row,now) if target=='in_progress' else 0
        c.execute('UPDATE rides SET waiting_ended_at=?,wait_fee=? WHERE id=?',(now,fee,row['id']))
