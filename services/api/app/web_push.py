"""Opt-in passenger Web Push. Network delivery runs outside SQLite transactions."""
import base64, hashlib, json, os, time
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

class Subscription(BaseModel):
    model_config=ConfigDict(extra='forbid')
    endpoint:str=Field(max_length=2048)
    keys:dict[str,str]
    expirationTime:float|None=None
class Removal(BaseModel):
    model_config=ConfigDict(extra='forbid')
    endpoint:str=Field(max_length=2048)

def allowed_endpoint(endpoint):
    try:
        u=urlsplit(endpoint);host=(u.hostname or '').lower()
        allowed=(host=='web.push.apple.com' or host.endswith('.push.apple.com') or host=='fcm.googleapis.com' or host=='updates.push.services.mozilla.com' or host.endswith('.push.services.mozilla.com'))
        return bool(u.scheme=='https' and allowed and not u.username and not u.password and not u.fragment and u.port in (None,443) and u.path not in ('','/'))
    except ValueError:return False

def decode_key(value):
    if not isinstance(value,str) or len(value)>128:raise ValueError('Invalid key')
    return base64.b64decode(value+'='*(-len(value)%4),altchars=b'-_',validate=True)

def validate_subscription(data):
    if not allowed_endpoint(data.endpoint):raise HTTPException(422,'Недопустимый адрес сервиса уведомлений')
    try:
        if set(data.keys)!={'p256dh','auth'}:raise ValueError()
        point=decode_key(data.keys['p256dh']);auth=decode_key(data.keys['auth'])
        if len(point)!=65 or point[0]!=4 or len(auth)!=16:raise ValueError()
        # Validate the public point on the standard P-256 curve; encryption stays in pywebpush.
        modulus=0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
        b=0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
        x=int.from_bytes(point[1:33],'big');y=int.from_bytes(point[33:],'big')
        if x>=modulus or y>=modulus or (y*y-(x*x*x-3*x+b))%modulus:raise ValueError()
    except (ValueError,TypeError,KeyError):raise HTTPException(422,'Некорректные ключи уведомлений')

def settings():
    private=os.getenv('EDU_WEB_PUSH_PRIVATE_KEY','');public=os.getenv('EDU_WEB_PUSH_PUBLIC_KEY','');subject=os.getenv('EDU_WEB_PUSH_SUBJECT','')
    return private,public,subject.rstrip('/')

def configured():
    private,public,subject=settings()
    return bool(private and public and subject.startswith(('mailto:','https://')) and Path(private).is_file())

def attach_web_push(app,db,owner):
    with db() as c:c.executescript('''
      CREATE TABLE IF NOT EXISTS web_push_subscriptions(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES sessions(id),endpoint TEXT NOT NULL,keys TEXT NOT NULL,created REAL NOT NULL);
      CREATE INDEX IF NOT EXISTS web_push_owner ON web_push_subscriptions(owner);
      CREATE TABLE IF NOT EXISTS web_push_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id TEXT NOT NULL,owner TEXT NOT NULL,status TEXT NOT NULL,version INTEGER NOT NULL,created REAL NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,next_attempt REAL NOT NULL DEFAULT 0,UNIQUE(ride_id,version));
      CREATE TABLE IF NOT EXISTS web_push_receipts(job_id INTEGER NOT NULL REFERENCES web_push_outbox(id) ON DELETE CASCADE,subscription_id TEXT NOT NULL,PRIMARY KEY(job_id,subscription_id));
      CREATE TRIGGER IF NOT EXISTS ride_web_push_status AFTER UPDATE OF status ON rides
      WHEN NEW.status!=OLD.status AND NEW.status IN ('assigned','arrived','in_progress','completed','cancelled')
      BEGIN
        INSERT OR IGNORE INTO web_push_outbox(ride_id,owner,status,version,created)
        SELECT NEW.id,NEW.owner,NEW.status,NEW.version,strftime('%s','now')
        WHERE EXISTS(SELECT 1 FROM web_push_subscriptions WHERE owner=NEW.owner);
      END;
    ''')
    @app.get('/v1/push/config')
    def config(response:Response):
        response.headers['Cache-Control']='no-store'
        return {'enabled':configured(),'public_key':settings()[1] if configured() else None}
    @app.post('/v1/push/subscriptions')
    def subscribe(data:Subscription,user=Depends(owner)):
        if not configured():raise HTTPException(503,'Уведомления ещё не подключены')
        validate_subscription(data);uid=hashlib.sha256(data.endpoint.encode()).hexdigest()
        with db() as c:
            count=c.execute('SELECT COUNT(*) FROM web_push_subscriptions WHERE owner=?',(user,)).fetchone()[0]
            existing=c.execute('SELECT id FROM web_push_subscriptions WHERE id=?',(uid,)).fetchone()
            if count>=5 and not existing:raise HTTPException(429,'Слишком много устройств с уведомлениями')
            c.execute('INSERT INTO web_push_subscriptions VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET owner=excluded.owner,keys=excluded.keys,created=excluded.created',(uid,user,data.endpoint,json.dumps(data.keys),time.time()))
        return {'subscribed':True}
    @app.post('/v1/push/unsubscribe')
    def unsubscribe(data:Removal,user=Depends(owner)):
        with db() as c:c.execute('DELETE FROM web_push_subscriptions WHERE id=? AND owner=?',(hashlib.sha256(data.endpoint.encode()).hexdigest(),user))
        return {'subscribed':False}

TEXT={
 'assigned':('Водитель назначен','Откройте Арину: машина и время подачи уже в заказе.'),
 'arrived':('Машина подъехала','Водитель ждёт в месте подачи. Проверьте оставшееся бесплатное ожидание.'),
 'in_progress':('Вы в пути','Пристегните ремень. Хорошей поездки!'),
 'completed':('Поездка завершена','Спасибо, что выбрали Арину. Можно оценить поездку.'),
 'cancelled':('Заказ отменён','Откройте Арину, чтобы посмотреть состояние заказа.'),
}

def deliver_pending(db,send=None,now=None):
    """One worker; at most 20 messages/tick. Retry transient errors, discard expired subscriptions."""
    if not configured():return 0
    if send is None:
        from pywebpush import webpush
        send=webpush
    stamp=time.time() if now is None else now
    with db() as c:
        c.execute('DELETE FROM web_push_outbox WHERE created<? OR attempts>=5',(stamp-3600,))
        c.execute('DELETE FROM web_push_subscriptions WHERE owner IN (SELECT id FROM sessions WHERE expires<=?)',(stamp,))
        jobs=[dict(r) for r in c.execute('SELECT * FROM web_push_outbox WHERE next_attempt<=? ORDER BY id LIMIT 20',(stamp,))]
    sent=0
    for job in jobs:
        with db() as c:
            # Do not announce obsolete phases after a delivery outage.
            ride=c.execute('SELECT status FROM rides WHERE id=?',(job['ride_id'],)).fetchone()
            if not ride or ride['status']!=job['status']:
                c.execute('DELETE FROM web_push_outbox WHERE id=?',(job['id'],));continue
            subscriptions=[dict(r) for r in c.execute('SELECT * FROM web_push_subscriptions WHERE owner=?',(job['owner'],))]
        retry=False
        title,body=TEXT[job['status']]
        payload=json.dumps({'title':title,'body':body,'tag':'arina-'+job['ride_id'],'url':'/app/','event_id':str(job['id'])},ensure_ascii=False)
        for sub in subscriptions:
            with db() as c:
                if c.execute('SELECT 1 FROM web_push_receipts WHERE job_id=? AND subscription_id=?',(job['id'],sub['id'])).fetchone():continue
            try:
                private,_,subject=settings()
                send(subscription_info={'endpoint':sub['endpoint'],'keys':json.loads(sub['keys'])},data=payload,vapid_private_key=private,vapid_claims={'sub':subject},ttl=300,timeout=8)
                with db() as c:c.execute('INSERT OR IGNORE INTO web_push_receipts VALUES(?,?)',(job['id'],sub['id']))
                sent+=1
            except Exception as e:
                code=getattr(getattr(e,'response',None),'status_code',None)
                if code in (404,410):
                    with db() as c:c.execute('DELETE FROM web_push_subscriptions WHERE id=?',(sub['id'],))
                else:retry=True
        with db() as c:
            if retry:c.execute('UPDATE web_push_outbox SET attempts=attempts+1,next_attempt=? WHERE id=?',(stamp+min(300,15*2**job['attempts']),job['id']))
            else:c.execute('DELETE FROM web_push_outbox WHERE id=?',(job['id'],))
    return sent
