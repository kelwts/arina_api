"""Private photo inspections and server-managed application notices."""
import hashlib, io, json, math, secrets, time, warnings, re
from fastapi import Depends, HTTPException, Request, Response, Query
from pydantic import BaseModel, ConfigDict, Field
from PIL import Image, ImageOps, UnidentifiedImageError

SLOTS=('front',)
LABELS={'front':'Перед автомобиля с номером','right':'Правый бок','left':'Левый бок','rear_trunk':'Зад с открытым багажником','selfie':'Селфи водителя'}
MAX_UPLOAD=500_000
class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class AdminDriverCreate(Strict):
    name:str=Field(min_length=1,max_length=80)
    plate:str=Field(min_length=1,max_length=20)
    car:str=Field(default='',max_length=100)
    phone:str=Field(default='',max_length=16)
class RotateKey(Strict):revision:int=Field(ge=1)
class CancelCheck(Strict):version:int=Field(ge=1)
class PhotoExemption(Strict):
    enabled:bool
    revision:int=Field(ge=1)

def orders_allowed(c,driver_id):
    account=c.execute('SELECT deleted_at FROM drivers WHERE id=?',(driver_id,)).fetchone()
    if not account or account['deleted_at'] is not None:return False
    details=c.execute('SELECT experience_since FROM driver_details WHERE driver_id=?',(driver_id,)).fetchone()
    if not details or details['experience_since'] is None:return False
    exemption=c.execute('SELECT photo_exempt FROM drivers WHERE id=?',(driver_id,)).fetchone()
    if exemption and exemption['photo_exempt']:return True
    car=c.execute("SELECT status FROM photo_checks WHERE driver_id=? AND kind='car' AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(driver_id,)).fetchone()
    selfie=c.execute("SELECT status FROM photo_checks WHERE driver_id=? AND kind='selfie' AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(driver_id,)).fetchone()
    return bool(car and car['status']=='approved' and (selfie is None or selfie['status']=='approved'))

def slots_for(kind):return ('selfie',) if kind=='selfie' else SLOTS

class Review(Strict):
    version:int=Field(ge=1)
    decision:str=Field(pattern='^(approved|rejected)$')
    comment:str=Field(default='',max_length=600)
class Assignment(Strict):
    note:str=Field(default='',max_length=600)
    kind:str=Field(default='car',pattern='^(car|selfie)$')
class Notice(Strict):
    title:str=Field(default='',max_length=80)
    text:str=Field(min_length=1,max_length=600)
    audience:str=Field(pattern='^(all|driver|passenger)$')
    active:bool=True
class EditNotice(Notice):version:int=Field(ge=1)

def init_fleet(db):
    with db() as c:
        if 'access_revision' not in {r['name'] for r in c.execute('PRAGMA table_info(drivers)')}:
            c.execute('ALTER TABLE drivers ADD COLUMN access_revision INTEGER NOT NULL DEFAULT 1')
    with db() as c:
        columns={r['name'] for r in c.execute('PRAGMA table_info(drivers)')}
        for name,definition in [('deleted_at','REAL'),('photo_exempt','INTEGER NOT NULL DEFAULT 0'),('photo_exempt_revision','INTEGER NOT NULL DEFAULT 1')]:
            if name not in columns:c.execute(f'ALTER TABLE drivers ADD COLUMN {name} {definition}')
    with db() as c:c.executescript('''
      CREATE TABLE IF NOT EXISTS photo_checks(id TEXT PRIMARY KEY,driver_id TEXT NOT NULL REFERENCES drivers(id),status TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,profile TEXT NOT NULL,requested INTEGER NOT NULL DEFAULT 0,note TEXT NOT NULL DEFAULT '',created REAL NOT NULL,submitted REAL,reviewed REAL,comment TEXT NOT NULL DEFAULT '');

      CREATE TABLE IF NOT EXISTS check_photos(check_id TEXT NOT NULL REFERENCES photo_checks(id),slot TEXT NOT NULL,image BLOB NOT NULL,digest TEXT NOT NULL,width INTEGER NOT NULL,height INTEGER NOT NULL,updated REAL NOT NULL,PRIMARY KEY(check_id,slot));
      CREATE TABLE IF NOT EXISTS photo_access_audit(id INTEGER PRIMARY KEY,driver_id TEXT NOT NULL REFERENCES drivers(id),enabled INTEGER NOT NULL,changed REAL NOT NULL);
      CREATE TABLE IF NOT EXISTS app_notices(id TEXT PRIMARY KEY,version INTEGER NOT NULL,title TEXT NOT NULL,text TEXT NOT NULL,audience TEXT NOT NULL,active INTEGER NOT NULL,updated REAL NOT NULL);
    ''')
    with db() as c:
        if 'kind' not in {r['name'] for r in c.execute('PRAGMA table_info(photo_checks)')}:c.execute("ALTER TABLE photo_checks ADD COLUMN kind TEXT NOT NULL DEFAULT 'car'")
        c.execute('DROP INDEX IF EXISTS one_open_photo_check')
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_photo_kind ON photo_checks(driver_id,kind) WHERE status IN ('draft','pending')")

def check_json(c,row):
    if row is None:return None
    data={k:row[k] for k in ('id','driver_id','status','version','requested','note','created','submitted','reviewed','comment','kind')}
    data['photos']=[{'slot':p['slot'],'label':LABELS[p['slot']],'updated':p['updated']} for p in c.execute('SELECT slot,updated FROM check_photos WHERE check_id=?',(row['id'],))]
    data['required_slots']=list(slots_for(row['kind']))
    data['profile']=json.loads(row['profile'])
    return data

def new_check(c,driver,requested=False,note='',kind='car'):
    opened=c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind=? AND status IN ('draft','pending')",(driver['id'],kind)).fetchone()
    if opened:
        if requested and opened['status']=='pending':raise HTTPException(409,'Фотоконтроль уже на рассмотрении')
        if requested:
            c.execute('UPDATE photo_checks SET requested=1,note=?,version=version+1 WHERE id=?',(note.strip(),opened['id']))
            opened=c.execute('SELECT * FROM photo_checks WHERE id=?',(opened['id'],)).fetchone()
        return check_json(c,opened)
    uid=secrets.token_hex(16)
    c.execute('INSERT INTO photo_checks(id,driver_id,status,profile,requested,note,created,kind) VALUES(?,?,\'draft\',?,?,?,?,?)',(uid,driver['id'],driver['profile'],int(requested),note.strip(),time.time(),kind))
    return check_json(c,c.execute('SELECT * FROM photo_checks WHERE id=?',(uid,)).fetchone())

def photo_owned(c,uid,driver_id):
    row=c.execute('SELECT * FROM photo_checks WHERE id=? AND driver_id=?',(uid,driver_id)).fetchone()
    if row is None:raise HTTPException(404,'Фотоконтроль не найден')
    return row

def normalise_photo(raw):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw),formats=['JPEG','PNG']) as im:
                if not 320<=im.width<=5000 or not 240<=im.height<=5000 or im.width*im.height>4_000_000:raise ValueError('dimensions')
                im.verify()
            with Image.open(io.BytesIO(raw),formats=['JPEG','PNG']) as im:
                im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((1280,1280))
                # New pixel object prevents metadata (including GPS) from surviving.
                clean=Image.new('RGB',im.size);clean.paste(im)
                out=io.BytesIO();clean.save(out,format='JPEG',quality=80,exif=b'')
                if out.tell()>MAX_UPLOAD:out=io.BytesIO();clean.save(out,format='JPEG',quality=55,exif=b'')
                if out.tell()>MAX_UPLOAD:raise ValueError('size')
                return out.getvalue(),clean.width,clean.height
    except (OSError,ValueError,UnidentifiedImageError,Image.DecompressionBombError,Image.DecompressionBombWarning):raise HTTPException(422,'Нужна чёткая фотография JPEG/PNG размером не менее 320×240')

def active_notice(c,role):
    row=c.execute("SELECT * FROM app_notices WHERE active=1 AND audience IN ('all',?) ORDER BY updated DESC,id DESC LIMIT 1",(role,)).fetchone()
    return dict(row) if row else None

def attach_driver_fleet(app,db,driver):
    init_fleet(db)
    @app.get('/driver/v1/photo-check')
    def latest(response:Response,kind:str=Query(default='car',pattern='^(car|selfie)$'),user=Depends(driver)):
        response.headers['Cache-Control']='no-store'
        with db() as c:return check_json(c,c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind=? AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(user['id'],kind)).fetchone())
    @app.post('/driver/v1/photo-checks')
    def start(data:Assignment=Assignment(),user=Depends(driver)):
        with db() as c:return new_check(c,user,kind=data.kind)
    @app.put('/driver/v1/photo-checks/{uid}/photos/{slot}')
    async def upload(uid:str,slot:str,request:Request,user=Depends(driver)):
        with db() as c:
            owned=photo_owned(c,uid,user['id'])
            if slot not in (('front','right','left','rear_trunk') if owned['kind']=='car' else slots_for(owned['kind'])):raise HTTPException(422,'Неизвестный ракурс')
            if owned['status']!='draft':raise HTTPException(409,'Эта проверка уже отправлена')
        raw=bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw)>MAX_UPLOAD:raise HTTPException(413,'Размер фотографии не должен превышать 500 КБ')
        image,w,h=normalise_photo(bytes(raw));digest=hashlib.sha256(image).hexdigest()
        with db() as c:
            if photo_owned(c,uid,user['id'])['status']!='draft':raise HTTPException(409,'Эта проверка уже отправлена')
            duplicate=c.execute('SELECT slot FROM check_photos WHERE check_id=? AND digest=? AND slot!=?',(uid,digest,slot)).fetchone()
            if duplicate:raise HTTPException(422,'Для каждого ракурса нужна отдельная фотография')
            c.execute('INSERT OR REPLACE INTO check_photos VALUES(?,?,?,?,?,?,?)',(uid,slot,image,digest,w,h,time.time()))
            c.execute('UPDATE photo_checks SET version=version+1 WHERE id=?',(uid,))
            return check_json(c,photo_owned(c,uid,user['id']))
    @app.get('/driver/v1/photo-checks/{uid}/photos/{slot}')
    def driver_photo(uid:str,slot:str,user=Depends(driver)):
        with db() as c:
            photo_owned(c,uid,user['id']);return photo_response(c,uid,slot)
    @app.post('/driver/v1/photo-checks/{uid}/submit')
    def submit(uid:str,user=Depends(driver)):
        with db() as c:
            row=photo_owned(c,uid,user['id'])
            if row['status']=='pending':return check_json(c,row)
            if row['status']!='draft':raise HTTPException(409,'Проверка уже завершена')
            slots={r['slot'] for r in c.execute('SELECT slot FROM check_photos WHERE check_id=?',(uid,))}
            if not set(slots_for(row['kind'])).issubset(slots):raise HTTPException(422,'Добавьте все фотографии для этой проверки')
            c.execute("UPDATE photo_checks SET status='pending',submitted=?,version=version+1 WHERE id=?",(time.time(),uid))
            return check_json(c,photo_owned(c,uid,user['id']))

def photo_response(c,uid,slot):
    row=c.execute('SELECT image FROM check_photos WHERE check_id=? AND slot=?',(uid,slot)).fetchone()
    if row is None:raise HTTPException(404,'Фотография не найдена')
    return Response(bytes(row['image']),media_type='image/jpeg',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

def attach_fleet_admin(app,db,auth,mutate):
    @app.get('/admin-api/drivers',dependencies=[Depends(auth)])
    def drivers():
        with db() as c:
            result=[]
            for driver in c.execute('SELECT id,profile,online,access_revision,photo_exempt,photo_exempt_revision FROM drivers WHERE deleted_at IS NULL ORDER BY updated DESC'):
                latest=c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind='car' ORDER BY created DESC,id DESC LIMIT 1",(driver['id'],)).fetchone()
                all_checks=[check_json(c,c.execute('SELECT * FROM photo_checks WHERE driver_id=? AND kind=? ORDER BY created DESC,id DESC LIMIT 1',(driver['id'],kind)).fetchone()) for kind in ('car','selfie')]
                effective=[check_json(c,c.execute("SELECT * FROM photo_checks WHERE driver_id=? AND kind=? AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(driver['id'],kind)).fetchone()) for kind in ('car','selfie')]
                from .driver_workspace import profile_details
                result.append({'effective_checks':[x for x in effective if x], 'checks':[x for x in all_checks if x], 'details':profile_details(c,driver['id']),'id':driver['id'],'profile':json.loads(driver['profile']),'online':bool(driver['online']),'photo_check':check_json(c,latest),'access_revision':driver['access_revision'],'photo_exempt':bool(driver['photo_exempt']),'photo_exempt_revision':driver['photo_exempt_revision'],'can_accept_orders':orders_allowed(c,driver['id'])})
            return result
    @app.post('/admin-api/drivers',dependencies=[Depends(mutate)],status_code=201)
    def create_driver(data:AdminDriverCreate,response:Response):
        name=data.name.strip();plate=data.plate.strip().upper();phone=data.phone.strip()
        if not name or not plate:raise HTTPException(422,'Укажите имя и госномер')
        if phone and not re.fullmatch(r'\+?[0-9]{10,15}',phone):raise HTTPException(422,'Введите телефон из 10–15 цифр')
        profile={'name':name,'plate':plate,'car':data.car.strip() or 'Автомобиль'}
        if phone:profile['phone']=phone
        token=secrets.token_urlsafe(32);uid=secrets.token_hex(16)
        with db() as c:
            c.execute('INSERT INTO drivers(id,token_hash,profile,updated) VALUES(?,?,?,?)',(uid,hashlib.sha256(token.encode()).hexdigest(),json.dumps(profile,ensure_ascii=False),time.time()))
            new_check(c,c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone(),True,'Пройдите фотоконтроль для доступа к заказам')
        response.headers['Cache-Control']='no-store'
        return {'id':uid,'profile':profile,'token':token,'access_revision':1}
    @app.post('/admin-api/drivers/{uid}/offline',dependencies=[Depends(mutate)])
    def take_driver_offline(uid:str,data:RotateKey):
        with db() as c:
            row=c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone()
            if row is None or row['deleted_at'] is not None:raise HTTPException(404,'Водитель не найден')
            if row['access_revision']!=data.revision:raise HTTPException(409,'Карточка изменилась. Обновите список')
            c.execute('UPDATE drivers SET online=0,updated=? WHERE id=?',(time.time(),uid))
            c.execute("UPDATE dispatch_offers SET status='withdrawn' WHERE driver_id=? AND status='active'",(uid,))
        return {'online':False}
    @app.post('/admin-api/drivers/{uid}/delete',dependencies=[Depends(mutate)])
    def delete_driver(uid:str,data:RotateKey):
        with db() as c:
            row=c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone()
            if row is None:raise HTTPException(404,'Водитель не найден')
            if row['deleted_at'] is not None:return {'deleted':True}
            if row['access_revision']!=data.revision:raise HTTPException(409,'Карточка изменилась. Обновите список')
            active=c.execute("SELECT 1 FROM driver_rides d JOIN rides r ON r.id=d.ride_id WHERE d.driver_id=? AND r.status IN ('assigned','arrived','in_progress')",(uid,)).fetchone()
            if active:raise HTTPException(409,'У водителя активная поездка. Сначала завершите или отмените её')
            now=time.time()
            c.execute('UPDATE drivers SET deleted_at=?,online=0,token_hash=?,access_revision=access_revision+1,updated=? WHERE id=?',(now,hashlib.sha256(secrets.token_bytes(32)).hexdigest(),now,uid))
            c.execute("UPDATE dispatch_offers SET status='withdrawn' WHERE driver_id=? AND status='active'",(uid,))
        return {'deleted':True}
    @app.post('/admin-api/drivers/{uid}/key',dependencies=[Depends(mutate)])
    def rotate_key(uid:str,data:RotateKey,response:Response):
        token=secrets.token_urlsafe(32)
        with db() as c:
            driver=c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone()
            if driver is None or driver['deleted_at'] is not None:raise HTTPException(404,'Водитель не найден')
            if driver['access_revision']!=data.revision:raise HTTPException(409,'Ключ уже изменился. Обновите список')
            c.execute('UPDATE drivers SET token_hash=?,access_revision=access_revision+1,updated=? WHERE id=?',(hashlib.sha256(token.encode()).hexdigest(),time.time(),uid))
        response.headers['Cache-Control']='no-store'
        return {'id':uid,'profile':json.loads(driver['profile']),'token':token,'access_revision':data.revision+1}
    @app.post('/admin-api/drivers/{uid}/photo-exemption',dependencies=[Depends(mutate)])
    def photo_exemption(uid:str,data:PhotoExemption):
        with db() as c:
            row=c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone()
            if row is None or row['deleted_at'] is not None:raise HTTPException(404,'Водитель не найден')
            if row['photo_exempt_revision']!=data.revision:raise HTTPException(409,'Допуск изменился. Обновите список')
            c.execute('UPDATE drivers SET photo_exempt=?,photo_exempt_revision=photo_exempt_revision+1,updated=? WHERE id=?',(int(data.enabled),time.time(),uid))
            c.execute('INSERT INTO photo_access_audit(driver_id,enabled,changed) VALUES(?,?,?)',(uid,int(data.enabled),time.time()))
            return {'photo_exempt':data.enabled,'photo_exempt_revision':data.revision+1,'can_accept_orders':orders_allowed(c,uid)}
    @app.post('/admin-api/drivers/{uid}/photo-check',dependencies=[Depends(mutate)])
    def assign(uid:str,data:Assignment):
        with db() as c:
            driver=c.execute('SELECT * FROM drivers WHERE id=?',(uid,)).fetchone()
            if driver is None or driver['deleted_at'] is not None:raise HTTPException(404,'Водитель не найден')
            return new_check(c,driver,True,data.note,data.kind)
    @app.get('/admin-api/photo-checks',dependencies=[Depends(auth)])
    def checks():
        with db() as c:return [check_json(c,r) for r in c.execute('SELECT * FROM photo_checks ORDER BY created DESC LIMIT 100')]
    @app.get('/admin-api/photo-checks/{uid}/photos/{slot}',dependencies=[Depends(auth)])
    def admin_photo(uid:str,slot:str):
        with db() as c:return photo_response(c,uid,slot)
    @app.post('/admin-api/photo-checks/{uid}/cancel',dependencies=[Depends(mutate)])
    def cancel_check(uid:str,data:CancelCheck):
        with db() as c:
            row=c.execute('SELECT * FROM photo_checks WHERE id=?',(uid,)).fetchone()
            if row is None:raise HTTPException(404,'Проверка не найдена')
            latest=c.execute("SELECT id FROM photo_checks WHERE driver_id=? AND kind=? AND status!='cancelled' ORDER BY created DESC,id DESC LIMIT 1",(row['driver_id'],row['kind'])).fetchone()
            if row['status'] not in ('draft','pending','rejected') or row['version']!=data.version or not latest or latest['id']!=uid:
                raise HTTPException(409,'Проверка уже изменилась. Обновите список')
            c.execute("UPDATE photo_checks SET status='cancelled',reviewed=?,version=version+1 WHERE id=?",(time.time(),uid))
            return check_json(c,c.execute('SELECT * FROM photo_checks WHERE id=?',(uid,)).fetchone())
    @app.post('/admin-api/photo-checks/{uid}/review',dependencies=[Depends(mutate)])
    def review(uid:str,data:Review):
        if data.decision=='rejected' and not data.comment.strip():raise HTTPException(422,'Напишите причину пересъёмки')
        with db() as c:
            row=c.execute('SELECT * FROM photo_checks WHERE id=?',(uid,)).fetchone()
            if row is None:raise HTTPException(404,'Проверка не найдена')
            if row['status']!='pending' or row['version']!=data.version:raise HTTPException(409,'Проверка уже изменилась. Обновите список')
            c.execute('UPDATE photo_checks SET status=?,comment=?,reviewed=?,version=version+1 WHERE id=?',(data.decision,data.comment.strip(),time.time(),uid))
            return check_json(c,c.execute('SELECT * FROM photo_checks WHERE id=?',(uid,)).fetchone())
    @app.get('/admin-api/notices',dependencies=[Depends(auth)])
    def notices():
        with db() as c:return [dict(r) for r in c.execute('SELECT * FROM app_notices ORDER BY updated DESC LIMIT 100')]
    @app.post('/admin-api/notices',dependencies=[Depends(mutate)])
    def create_notice(data:Notice):
        if not data.text.strip():raise HTTPException(422,'Введите текст объявления')
        uid=secrets.token_hex(16)
        with db() as c:
            c.execute('INSERT INTO app_notices VALUES(?,1,?,?,?,?,?)',(uid,data.title.strip(),data.text.strip(),data.audience,int(data.active),time.time()))
            return dict(c.execute('SELECT * FROM app_notices WHERE id=?',(uid,)).fetchone())
    @app.put('/admin-api/notices/{uid}',dependencies=[Depends(mutate)])
    def edit_notice(uid:str,data:EditNotice):
        if not data.text.strip():raise HTTPException(422,'Введите текст объявления')
        with db() as c:
            row=c.execute('SELECT * FROM app_notices WHERE id=?',(uid,)).fetchone()
            if row is None:raise HTTPException(404,'Объявление не найдено')
            if row['version']!=data.version:raise HTTPException(409,'Объявление изменилось. Обновите список')
            c.execute('UPDATE app_notices SET title=?,text=?,audience=?,active=?,version=version+1,updated=? WHERE id=?',(data.title.strip(),data.text.strip(),data.audience,int(data.active),time.time(),uid))
            return dict(c.execute('SELECT * FROM app_notices WHERE id=?',(uid,)).fetchone())
