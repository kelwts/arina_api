"""Delivery metadata and pricing from the existing published services."""
import os
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .pricing import time_band

class Delivery(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    kind:Literal['parcel','food','shopping']
    area:Literal['center','district']|None=None
    description:str=Field(min_length=1,max_length=300)
    recipient_name:str=Field(default='',max_length=80)
    recipient_phone:str=Field(pattern=r'^\+?[0-9]{10,15}$')
    to_door:bool=False
    comment:str=Field(default='',max_length=300)
    @field_validator('description','recipient_name','comment',mode='before')
    @classmethod
    def trim(cls,value):return value.strip() if isinstance(value,str) else value

NAMES={'parcel':'Посылка','food':'Еда','shopping':'Покупки'}

def door_fee():
    value=int(os.getenv('EDU_DELIVERY_DOOR_FEE','100'))
    if not 0<=value<=10000:raise ValueError('Доплата за доставку до двери не настроена')
    return value

def service(config,kind,area=None):
    sid=('delivery_'+area) if kind=='parcel' and area else ('shopping' if kind=='shopping' else 'delivery')
    row=next((s for s in config.get('services',[]) if s['id']==sid),None)
    if not row or row.get('mode','fixed')!='fixed' or not row.get('prices'):raise ValueError('Тариф доставки пока не настроен')
    return row

def calculate_delivery(config,result,data):
    if result.get('is_intercity'):raise ValueError('Доставка пока доступна только по городу и районам')
    row=service(config,data.kind,data.area);amount=row['prices'][result.get('band',time_band())]
    lines=[{'label':NAMES[data.kind]+(' · '+{'center':'Центр','district':'Район'}[data.area] if data.kind=='parcel' and data.area else ''),'amount':amount}]
    if data.to_door:
        fee=door_fee();amount+=fee;lines.append({'label':'Доставка до двери','amount':fee})
    return {**result,'price_rub':amount,'breakdown':lines,'prepayment':False}

def compatibility_comment(data):
    return ('ДОСТАВКА · '+NAMES[data.kind]+(' · '+{'center':'Центр','district':'Район'}[data.area] if data.kind=='parcel' and data.area else '')+(' · До двери' if data.to_door else ' · Передать лично')+' · '+data.description+' · '+data.comment).strip(' ·')[:500]

def capable(c,uid):
    r=c.execute('SELECT delivery FROM driver_capabilities WHERE driver_id=?',(uid,)).fetchone()
    return bool(r and r['delivery'])
