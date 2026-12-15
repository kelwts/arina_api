import base64,hashlib,json,os,sqlite3,tempfile,time,unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.passenger import create_app
from app.web_push import deliver_pending,allowed_endpoint

def encoded(b):return base64.urlsafe_b64encode(b).decode().rstrip('=')
POINT=bytes.fromhex('046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c2964fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5')
class PushTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.path=self.root/'db.sqlite';key=self.root/'private.pem';key.write_text('test-only')
  self.env=patch.dict(os.environ,{'EDU_WEB_PUSH_PRIVATE_KEY':str(key),'EDU_WEB_PUSH_PUBLIC_KEY':encoded(POINT),'EDU_WEB_PUSH_SUBJECT':'mailto:dev@example.com'});self.env.start()
  self.client=TestClient(create_app(str(self.path),str(self.root/'pricing.json'),'operator'*8))
  self.user=self.client.post('/v1/sessions',json={'phone':'+79990000001','name':'Тест'}).json();self.headers={'Authorization':'Bearer '+self.user['token']}
  self.other=self.client.post('/v1/sessions',json={'phone':'+79990000002','name':'Другой'}).json();self.h2={'Authorization':'Bearer '+self.other['token']}
  self.subscription={'endpoint':'https://web.push.apple.com/test/endpoint','expirationTime':None,'keys':{'p256dh':encoded(POINT),'auth':encoded(b'0'*16)}}
 def tearDown(self):self.client.close();self.env.stop();self.tmp.cleanup()
 @contextmanager
 def db(self):
  c=sqlite3.connect(self.path);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
  try:yield c;c.commit()
  except Exception:c.rollback();raise
  finally:c.close()
 def add_ride(self):
  with self.db() as c:
   owner=c.execute('SELECT id FROM sessions WHERE token_hash=?',(hashlib.sha256(self.user['token'].encode()).hexdigest(),)).fetchone()[0]
   c.execute("INSERT INTO rides(id,owner,request_key,route,price,status,version,updated,created) VALUES('ride',?,'request','{}',180,'searching',1,?,?)",(owner,time.time(),time.time()))
 def change(self,status,rollback=False):
  try:
   with self.db() as c:
    c.execute('UPDATE rides SET status=?,version=version+1 WHERE id=\'ride\'',(status,))
    if rollback:raise ValueError()
  except ValueError:pass
 def subscribe(self):return self.client.post('/v1/push/subscriptions',headers=self.headers,json=self.subscription)
 def test_requires_auth_and_rejects_ssrf_invalid_keys(self):
  self.assertEqual(self.client.post('/v1/push/subscriptions',json=self.subscription).status_code,401)
  for endpoint in ['http://web.push.apple.com/test','https://127.0.0.1/test','https://web.push.apple.com.evil.test/x','https://user@web.push.apple.com/test','https://web.push.apple.com:8091/test']:
   self.assertFalse(allowed_endpoint(endpoint));self.assertEqual(self.client.post('/v1/push/subscriptions',headers=self.headers,json={**self.subscription,'endpoint':endpoint}).status_code,422)
  self.assertEqual(self.client.post('/v1/push/subscriptions',headers=self.headers,json={**self.subscription,'keys':{'p256dh':encoded(b'\x04'+b'\0'*64),'auth':encoded(b'0'*16)}}).status_code,422)
 def test_opt_in_idempotency_and_owner_scoped_unsubscribe(self):
  for _ in range(2):self.assertEqual(self.subscribe().status_code,200)
  self.client.post('/v1/push/unsubscribe',headers=self.h2,json={'endpoint':self.subscription['endpoint']})
  with self.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM web_push_subscriptions').fetchone()[0],1)
  self.client.post('/v1/push/unsubscribe',headers=self.headers,json={'endpoint':self.subscription['endpoint']})
  with self.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM web_push_subscriptions').fetchone()[0],0)
 def test_status_transaction_and_minimal_payload(self):
  self.subscribe();self.add_ride();self.change('assigned',rollback=True)
  with self.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM web_push_outbox').fetchone()[0],0)
  self.change('assigned');calls=[]
  self.assertEqual(deliver_pending(self.db,send=lambda **kw:calls.append(kw)),1)
  data=json.loads(calls[0]['data']);self.assertEqual(data['title'],'Водитель назначен');self.assertEqual(data['url'],'/app/');self.assertNotIn('phone',data);self.assertNotIn('address',data)
  self.assertEqual(deliver_pending(self.db,send=lambda **kw:calls.append(kw)),0)
 def test_stale_events_and_expired_subscription(self):
  self.subscribe();self.add_ride();self.change('assigned');self.change('arrived')
  class Gone(Exception):
   response=type('Response',(),{'status_code':410})()
  def send(**kw):raise Gone()
  self.assertEqual(deliver_pending(self.db,send=send),0)
  with self.db() as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM web_push_subscriptions').fetchone()[0],0)
   self.assertEqual(c.execute('SELECT COUNT(*) FROM web_push_outbox').fetchone()[0],0)
 def test_transient_failure_is_retried_without_duplicate_successes(self):
  self.subscribe();self.add_ride();self.change('assigned')
  def fail(**kw):raise TimeoutError()
  deliver_pending(self.db,send=fail)
  with self.db() as c:
   job=dict(c.execute('SELECT * FROM web_push_outbox').fetchone());self.assertEqual(job['attempts'],1)
  calls=[];deliver_pending(self.db,send=lambda **kw:calls.append(kw),now=job['next_attempt']+1);self.assertEqual(len(calls),1)
 def test_unconfigured_does_not_claim_notifications_work(self):
  with patch.dict(os.environ,{'EDU_WEB_PUSH_PUBLIC_KEY':''}):
   self.assertEqual(self.client.get('/v1/push/config').json(),{'enabled':False,'public_key':None})
   self.assertEqual(self.subscribe().status_code,503)
