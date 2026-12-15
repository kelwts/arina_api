'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const copy = value => structuredClone(value);
const money = n => new Intl.NumberFormat('ru-RU').format(n) + ' ₽';
const bands = ['day','evening','night'];
const bandNames = ['День','Вечер','Ночь'];
const categoryNames = {city:'Город',district:'Район',village:'Деревня / посёлок',overlay:'Доплата',distance:'За километр'};
let csrf = '', state, config, dirty = false, editorDirty = false, busy = false, selected = null, catalogMode = false, map, group, selectedLayer, drawHandler, searchMarker, selectionMode, checkMarkers = {}, checkPoints = {}, toastTimer;
const layers = new Map();
function toast(text,error=false){clearTimeout(toastTimer);$('toast').textContent=text;$('toast').className=error?'error-toast':'';$('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,error?7500:4000);}
async function api(path,{method='GET',body}={}){
 const controller=new AbortController(); const timer=setTimeout(()=>controller.abort(),18000);
 try{
  const response=await fetch('/admin-api'+path,{method,credentials:'same-origin',headers:{'Content-Type':'application/json',...(method!=='GET'&&csrf?{'X-CSRF-Token':csrf}:{})},body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
  let data;try{data=await response.json();}catch{throw Error('Сервис временно недоступен. Повторите попытку');}
  if(!response.ok){if(response.status===401&&path!=='/login'){$('app').hidden=true;$('login').hidden=false;}
   throw Error(typeof data.detail==='string'?data.detail:response.status===422?'Проверьте заполнение цен и границ':'Не удалось выполнить действие');}
  return data;
 }catch(e){if(e.name==='AbortError')throw Error('Сервер не ответил вовремя. Проверьте связь');if(e instanceof TypeError)throw Error('Нет связи с сервером');throw e;}finally{clearTimeout(timer);}
}
function changed(){dirty=true;renderStatus();}
function renderStatus(){
 $('save-state').textContent=dirty||editorDirty?'Есть изменения':`Черновик · версия ${state?.revision??0}`;
 $('save-state').classList.toggle('dirty',dirty||editorDirty);
 const published=state?.published_revision!=null;
 $('live-status').textContent=published?`Действует версия ${state.published_revision}`:'Цены ещё не опубликованы';
 $('live-detail').textContent=published?`${state.published_zone_count} зон · ${new Date(state.published_at*1000).toLocaleString('ru-RU')}`:'Нарисуйте зоны и обновите цены — заказы станут доступны внутри границ';
 document.querySelector('.status-dot').classList.toggle('live',published);
 $('save-draft').disabled=busy;$('publish').disabled=busy;
}
async function confirmAction(title,text,action='Продолжить'){
 $('confirm-title').textContent=title;$('confirm-text').textContent=text;$('confirm-ok').textContent=action;
 const dialog=$('confirm-dialog');dialog.returnValue='';dialog.showModal();
 return await new Promise(resolve=>dialog.addEventListener('close',()=>resolve(dialog.returnValue==='ok'),{once:true}));
}
async function saveDraft(){
 if(editorDirty)throw Error('Сначала сохраните открытую территорию кнопкой справа');
 if(!dirty)return;
 busy=true;renderStatus();
 try{state=await api('/pricing/draft',{method:'PUT',body:{revision:state.revision,config}});config=copy(state.config);dirty=false;renderStatus();}
 finally{busy=false;renderStatus();}
}
async function run(action){if(busy)return;try{await action();}catch(e){toast(e.message,true);}}
function initMap(){
 if(map)return;
 L.drawLocal.draw.handlers.polygon.tooltip={start:'Поставьте первую точку границы',cont:'Добавляйте точки по границе',end:'Нажмите первую точку, чтобы закончить'};
 L.drawLocal.draw.handlers.circle.tooltip.start='Потяните от центра, чтобы выделить круг';
 L.drawLocal.draw.handlers.circle.radius='Радиус';
 L.drawLocal.draw.handlers.rectangle.tooltip.start='Потяните по карте, чтобы выделить территорию';
 L.drawLocal.draw.handlers.simpleshape.tooltip.end='Отпустите, чтобы закончить';
 map=L.map('map',{zoomControl:false,preferCanvas:false}).setView([54.43,50.81],13);
 L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',maxNativeZoom:19,maxZoom:18,detectRetina:devicePixelRatio>1}).addTo(map);
 L.control.zoom({position:'bottomright'}).addTo(map);map.attributionControl.setPrefix(false);
 group=L.featureGroup().addTo(map);
 map.on(L.Draw.Event.CREATED,e=>{if(!selected)return;selected.ring=e.layerType==='circle'?circleRing(e.layer.getLatLng(),e.layer.getRadius()):e.layer.toGeoJSON().geometry.coordinates[0].map(p=>p.slice(0,2));editorDirty=true;stopDraw();renderMap();renderBoundary();renderStatus();toast('Граница нарисована. Сохраните территорию');});
 map.on('click',e=>{if(!selectionMode)return;const key=selectionMode;checkPoints[key]={latitude:e.latlng.lat,longitude:e.latlng.lng};
  if(checkMarkers[key])map.removeLayer(checkMarkers[key]);
  checkMarkers[key]=L.marker(e.latlng,{icon:L.divIcon({className:'',html:`<div class="check-marker">${key.toUpperCase()}</div>`,iconSize:[30,30]})}).addTo(map);
  selectionMode=null;$('map-hint').textContent='Точка выбрана. Вернитесь к проверке маршрута';$('check-coordinates').textContent=['a','b'].map(k=>checkPoints[k]?`${k.toUpperCase()}: ${checkPoints[k].latitude.toFixed(5)}, ${checkPoints[k].longitude.toFixed(5)}`:`${k.toUpperCase()}: не выбрана`).join(' · ');
  setTab('check');});
}
function renderMap(){
 if(!map)return;disableEdit();group.clearLayers();layers.clear();
 for(const z of config.zones){const layer=zoneLayer(selected?.id===z.id?selected:z);layers.set(z.id,layer);}
 if(selected?.ring?.length){const layer=layers.get(selected.id)||zoneLayer(selected);selectedLayer=layer;layer.setStyle({weight:3,fillOpacity:.2});}
}
function zoneLayer(z){const layer=L.polygon(z.ring.map(p=>[p[1],p[0]]),{color:z.color,weight:2,fillOpacity:.1,dashArray:z.category==='overlay'?'5 5':null}).addTo(group);
 const label=document.createElement('span');label.textContent=`${z.name} · ${z.category==='overlay'?'+':''}${(z.prices?money(z.prices.day):'Цена не задана')}`;layer.bindTooltip(label,{className:'zone-tooltip',sticky:true});
 layer.on('click',e=>{if(drawHandler?.enabled()||selectionMode)return;L.DomEvent.stopPropagation(e);run(()=>selectZone(z));});return layer;}
function disableEdit(){if(selectedLayer?.editing?.enabled()){selectedLayer.editing.disable();}selectedLayer=null;}
function stopDraw(){drawHandler?.disable();drawHandler=null;$('cancel-draw').hidden=true;$('draw-polygon').classList.remove('active');$('draw-rectangle').classList.remove('active');$('draw-circle').classList.remove('active');$('map-hint').textContent='Выберите территорию из прайса или создайте свою';}
async function discardEditor(){if(!editorDirty)return true;return await confirmAction('Не сохранять территорию?','Изменения в открытой карточке будут потеряны. Остальной черновик останется.','Не сохранять');}
async function selectZone(zone,isTemplate=false){
 if(!await discardEditor())return;stopDraw();disableEdit();
 selected=copy(zone);if(isTemplate){selected.template_id=zone.id;selected.id=crypto.randomUUID();selected.ring=[];if(selected.color==='#7545e8')selected.color={city:'#39a875',district:'#ed9b38',village:'#7545e8',overlay:'#3789c8',distance:'#64828a'}[selected.category];}
 editorDirty=false;renderEditor();renderMap();renderList();
 if(selected.ring.length)map.fitBounds(layers.get(selected.id).getBounds(),{padding:[60,70],maxZoom:15});
 else{$('place-search').value=selected.name.replace(/Мамыково (Степное|Лесное)/,'Мамыково');toast('Найдите место на карте и обведите его границу');}
 renderStatus();
}
function renderEditor(){
 $('editor-empty').hidden=!!selected;$('zone-form').hidden=!selected;if(!selected)return;
 $('editor-name').textContent=selected.name||'Новая территория';$('zone-kind').textContent=categoryNames[selected.category];
 for(const [id,key] of [['zone-name','name'],['zone-category','category'],['zone-color','color'],['zone-priority','priority'],['zone-group','group']])$(id).value=selected[key];
 if(!$('zone-group').value)$('zone-group').value='other';
 for(const b of bands){$('price-'+b).value=(selected.prices?.[b]??'');$('internal-'+b).value=selected.internal_prices?.[b]??(selected.prices?.[b]??'');}
 $('internal-enabled').checked=!!selected.internal_prices;$('internal-prices').hidden=!selected.internal_prices;
 $('delete-zone').hidden=!config.zones.some(z=>z.id===selected.id);renderBoundary();
}
function renderBoundary(){const ready=!!selected?.ring?.length;$('boundary-state').textContent=ready?`Граница задана · ${selected.ring.length-1} точек`:'Граница пока не нарисована';$('boundary-state').classList.toggle('ready',ready);$('edit-boundary').textContent=ready?'Изменить границы на карте':'Нарисовать границы на карте';}
function renderList(){
 $('zone-count').textContent=config.zones.length;
 const assigned=new Set(config.zones.map(z=>z.template_id).filter(Boolean));
 $('catalog-count').textContent=config.catalog.filter(z=>!assigned.has(z.id)).length;
 $('show-zones').classList.toggle('active',!catalogMode);$('show-catalog').classList.toggle('active',catalogMode);
 const q=$('zone-filter').value.toLocaleLowerCase('ru').replaceAll('ё','е').trim();
 const items=(catalogMode?config.catalog:config.zones).filter(z=>z.name.toLocaleLowerCase('ru').replaceAll('ё','е').includes(q));
 $('zone-list').innerHTML=items.length?items.map(z=>`<button class="zone-item ${selected?.id===z.id||selected?.template_id===z.id?'selected':''}" data-id="${esc(z.id)}"><span class="swatch" style="background:${esc(z.color)}"></span><span class="zone-text"><strong>${esc(z.name)}</strong><small>${esc(categoryNames[z.category])}${catalogMode?' · '+(assigned.has(z.id)?'на карте':'нужна граница'):''}</small></span><b>${z.category==='overlay'?'+':''}${(z.prices?money(z.prices.day):'Цена не задана')}</b></button>`).join(''):`<div class="empty-list">${q?'Ничего не найдено. Можно создать свою территорию.':catalogMode?'Прайс пока пуст':'Пока нет зон на карте.<br>Откройте «Из прайса», выберите территорию и обведите её.'}</div>`;
 $('zone-list').querySelectorAll('[data-id]').forEach(button=>button.onclick=()=>run(async()=>{const z=items.find(z=>z.id===button.dataset.id);const existing=config.zones.find(x=>x.template_id===z.id);await selectZone(existing||z,catalogMode&&!existing);}));
}
function circleRing(center,radius){
 const lat=center.lat*Math.PI/180,lon=center.lng*Math.PI/180,d=radius/6371008.8;
 const ring=Array.from({length:64},(_,i)=>{const bearing=2*Math.PI*i/64;const y=Math.asin(Math.sin(lat)*Math.cos(d)+Math.cos(lat)*Math.sin(d)*Math.cos(bearing));const x=lon+Math.atan2(Math.sin(bearing)*Math.sin(d)*Math.cos(lat),Math.cos(d)-Math.sin(lat)*Math.sin(y));return [x*180/Math.PI,y*180/Math.PI];});
 ring.push([...ring[0]]);return ring;
}
async function newZone(){await selectZone({id:crypto.randomUUID(),name:'Новая территория',category:'district',group:'other',prices:{day:200,evening:220,night:240},priority:20,color:'#ed9b38',ring:[]});}
async function draw(type){
 if(!selected){await newZone();if(!selected)return;}
 disableEdit();stopDraw();drawHandler=type==='rectangle'?new L.Draw.Rectangle(map,{shapeOptions:{color:selected.color}}):type==='circle'?new L.Draw.Circle(map,{shapeOptions:{color:selected.color}}):new L.Draw.Polygon(map,{allowIntersection:false,showArea:false,shapeOptions:{color:selected.color}});
 drawHandler.enable();$('cancel-draw').hidden=false;$('draw-'+type).classList.add('active');
 $('map-hint').textContent=type==='rectangle'?'Потяните по карте, чтобы выделить территорию':type==='circle'?'Потяните от центра до края района':'Обведите границу по точкам. Нажмите первую точку, чтобы закончить';
}
function editorValues(){
 const z=copy(selected);z.name=$('zone-name').value.trim();z.category=$('zone-category').value;z.group=$('zone-group').value;z.color=$('zone-color').value;z.priority=Number($('zone-priority').value);
 const filled=bands.map(b=>$('price-'+b).value.trim());if(filled.some(Boolean)&&!filled.every(Boolean))throw Error('Укажите все три цены или оставьте все поля пустыми');z.prices=filled.some(Boolean)?Object.fromEntries(bands.map(b=>[b,Number($('price-'+b).value)])):null;z.internal_prices=$('internal-enabled').checked?Object.fromEntries(bands.map(b=>[b,Number($('internal-'+b).value)])):null;
 if(selectedLayer?.editing?.enabled())z.ring=selectedLayer.toGeoJSON().geometry.coordinates[0].map(p=>p.slice(0,2));return z;
}
const tabs={zones:['Зоны и населённые пункты','Нарисуйте границы, задайте цены — остальное посчитает Арина.'],routes:['Цены между территориями','Отдельные направления и исключения из обычного тарифа.'],settings:['Прайс и дополнительные услуги','Управляйте временем, ожиданием и особыми условиями.'],check:['Проверка стоимости','Посмотрите, как сработают правила до их публикации.']};
function setTab(tab){for(const key of Object.keys(tabs))$('tab-'+key).hidden=key!==tab;document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('active',b.dataset.tab===tab));$('page-title').textContent=tabs[tab][0]+'.';$('page-subtitle').textContent=tabs[tab][1];if(tab==='zones'){requestAnimationFrame(()=>map.invalidateSize());}if(tab==='routes')renderRoutes();if(tab==='settings')renderSettings();}
function priceInputs(prices,key){return bands.map((b,i)=>`<label>${bandNames[i]}, ₽<input type="number" min="1" max="1000000" data-price="${esc(key)}" data-band="${b}" value="${prices?.[b]??''}" required></label>`).join('');}
function renderRoutes(){
 const options=config.zones.filter(z=>z.category!=='overlay').map(z=>`<option value="${esc(z.id)}">${esc(z.name)}</option>`).join('');
 for(const id of ['pair-origin','pair-destination']){const old=$(id).value;$(id).innerHTML='<option value="">Выберите зону</option>'+options;$(id).value=old;}
 const name=id=>config.zones.find(z=>z.id===id)?.name||id;
 $('pair-list').innerHTML=config.route_prices.length?config.route_prices.map((p,i)=>`<div class="price-row"><div class="row-title">${esc(name(p.origin))} → ${esc(name(p.destination))}</div>${priceInputs(p.prices,'pair-'+i)}<button data-remove="${i}">Удалить</button></div>`).join(''):'<div class="empty-list">Сначала добавьте территории на карте. Затем здесь можно задать цену между любыми двумя зонами.</div>';
 $('special-list').innerHTML=config.special_rules.map((r,i)=>`<div class="price-row"><div class="row-title">${esc(r.name)}<small>${r.symmetric?'В обе стороны':'В одну сторону'}</small></div>${priceInputs(r.prices,'special-'+i)}<span></span></div>`).join('');
 document.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{config.route_prices.splice(Number(b.dataset.remove),1);changed();renderRoutes();});
 bindPrices($('tab-routes'));
}
function bindPrices(container){container.querySelectorAll('[data-price]').forEach(input=>input.onchange=()=>{if(!input.checkValidity()){input.reportValidity();return;}
 const [type,index]=input.dataset.price.split('-');const lists={pair:config.route_prices,special:config.special_rules,service:config.services,catalog:config.catalog};(lists[type][Number(index)].prices??={day:0,evening:0,night:0})[input.dataset.band]=Number(input.value);changed();});}
const settingNames={roundtrip_return_percent:'Обратная поездка, % от суммы туда',free_wait_minutes:'Бесплатное ожидание, минут',wait_per_minute:'Далее ожидание, ₽ / мин',baggage:'Багаж, ₽',store_stop:'Остановка у магазина, ₽',tow_multiplier:'Буксировка, множитель тарифа'};
function renderSettings(){
 $('return-label').textContent=config.settings.roundtrip_return_percent+'%';
 $('settings-fields').innerHTML=Object.entries(settingNames).map(([key,label])=>`<label>${label}<input data-setting="${key}" type="number" min="${key==='tow_multiplier'?1:0}" max="${key==='roundtrip_return_percent'?200:key==='tow_multiplier'?10:key==='free_wait_minutes'?60:1000}" value="${config.settings[key]}"></label>`).join('');
 $('settings-fields').querySelectorAll('[data-setting]').forEach(input=>input.onchange=()=>{if(!input.checkValidity()){input.reportValidity();return;}config.settings[input.dataset.setting]=Number(input.value);$('return-label').textContent=config.settings.roundtrip_return_percent+'%';changed();});
 $('outside-prepayment').checked=config.settings.outside_prepayment;
 $('km-fields').innerHTML=bands.map((b,i)=>`<label>${bandNames[i]}<input data-km="${b}" type="number" min="1" max="1000000" value="${config.settings.km_prices[b]}"></label>`).join('');
 $('km-fields').querySelectorAll('[data-km]').forEach(input=>input.onchange=()=>{if(!input.checkValidity()){input.reportValidity();return;}config.settings.km_prices[input.dataset.km]=Number(input.value);changed();});
 $('services-list').innerHTML=config.services.map((s,i)=>`<div class="price-row"><div class="row-title">${esc(s.name)}${s.note?`<small>${esc(s.note)}</small>`:''}</div>${s.mode==='negotiated'?'<strong>Индивидуально</strong>':s.mode==='multiplier'?`<strong>Тариф ×${s.multiplier}</strong>`:priceInputs(s.prices,'service-'+i)}<span>${s.mode==='hour'?'За час':''}</span></div>`).join('');bindPrices($('services-list'));
}
async function initApp(){
 const remote=await api('/pricing');
 if(!dirty){state=remote;config=copy(state.config);}
 $('login').hidden=true;$('app').hidden=false;initMap();renderStatus();renderList();renderMap();renderEditor();renderRoutes();renderSettings();requestAnimationFrame(()=>map.invalidateSize());
}
$('login-form').onsubmit=async e=>{e.preventDefault();const button=e.submitter;button.disabled=true;$('login-error').textContent='';try{const result=await api('/login',{method:'POST',body:{password:$('password').value}});csrf=result.csrf;$('password').value='';const next=new URLSearchParams(location.search).get('next');location.href=next&&/^\/admin\/(?:[a-z-]+\.html)?$/.test(next)?next:'/admin/';}catch(error){$('login-error').textContent=error.message;}finally{button.disabled=false;}};
$('logout').onclick=()=>run(async()=>{if((dirty||editorDirty)&&!await confirmAction('Выйти без сохранения?','Несохранённые изменения будут потеряны.','Выйти'))return;await api('/logout',{method:'POST'});dirty=false;editorDirty=false;location.reload();});
$('save-draft').onclick=()=>run(async()=>{await saveDraft();toast('Черновик сохранён. Действующие цены не изменились');});
$('publish').onclick=()=>run(async()=>{if(editorDirty)await saveTerritory();await saveDraft();if(!config.zones.some(z=>z.category!=='overlay'))throw Error('Сначала нарисуйте хотя бы одну ценовую зону на карте');if(state.published_revision===state.revision){toast('Эта версия уже действует');return;}if(!await confirmAction('Обновить цены в приложении?',`Для клиентов начнут действовать ${config.zones.filter(z=>z.category!=='overlay').length} ценовых зон и ${config.route_prices.length} направлений. Сохранённые цены уже созданных заказов сохранятся. Время расчёта — Нурлат. Необведённые территории из прайса останутся неактивными.`,'Обновить цены'))return;
 busy=true;renderStatus();try{state=await api('/pricing/publish',{method:'POST',body:{revision:state.revision}});toast('Цены обновлены в приложении. Переустановка не нужна');}finally{busy=false;renderStatus();}});
$('show-zones').onclick=()=>{catalogMode=false;renderList();};$('show-catalog').onclick=$('open-catalog').onclick=()=>{catalogMode=true;renderList();};$('zone-filter').oninput=renderList;
$('new-zone').onclick=()=>run(newZone);$('draw-polygon').onclick=()=>run(()=>draw('polygon'));$('draw-rectangle').onclick=()=>run(()=>draw('rectangle'));$('draw-circle').onclick=()=>run(()=>draw('circle'));$('cancel-draw').onclick=stopDraw;
$('fit-zones').onclick=()=>{if(group.getLayers().length)map.fitBounds(group.getBounds(),{padding:[50,80],maxZoom:14});else map.setView([54.43,50.81],13);};
$('close-editor').onclick=()=>run(async()=>{if(!await discardEditor())return;selected=null;editorDirty=false;renderEditor();renderMap();renderList();renderStatus();});
$('zone-form').addEventListener('input',()=>{editorDirty=true;renderStatus();});$('zone-category').onchange=()=>{const kind=$('zone-category').value;$('zone-kind').textContent=categoryNames[kind];const defaults={city:[10,'center','#39a875'],district:[20,'other','#ed9b38'],village:[30,'village','#7545e8'],overlay:[100,'other','#3789c8'],distance:[1,'other','#64828a']}[kind];$('zone-priority').value=defaults[0];$('zone-group').value=defaults[1];$('zone-color').value=defaults[2];};$('internal-enabled').onchange=()=>{$('internal-prices').hidden=!$('internal-enabled').checked;};
async function saveTerritory(){if(!$('zone-form').reportValidity())throw Error('Заполните название и цены территории');if(!selected?.ring?.length)throw Error('Сначала обведите границу на карте');const z=editorValues();const i=config.zones.findIndex(x=>x.id===z.id);if(i<0)config.zones.push(z);else config.zones[i]=z;selected=copy(z);editorDirty=false;disableEdit();changed();await saveDraft();renderEditor();renderList();renderMap();renderRoutes();toast('Территория сохранена. Обновите цены в приложении, чтобы включить её');}
$('zone-form').onsubmit=e=>{e.preventDefault();run(saveTerritory);};
$('edit-boundary').onclick=()=>run(async()=>{if(!selected?.ring?.length){await draw('polygon');return;}stopDraw();selectedLayer=layers.get(selected.id)||selectedLayer;if(!selectedLayer)return;
 selectedLayer.editing.enable();editorDirty=true;renderStatus();$('map-hint').textContent='Перетащите точки границы, затем сохраните территорию';selectedLayer.on('edit',()=>{selected.ring=selectedLayer.toGeoJSON().geometry.coordinates[0].map(p=>p.slice(0,2));editorDirty=true;renderBoundary();renderStatus();});map.fitBounds(selectedLayer.getBounds(),{padding:[55,75],maxZoom:16});});
$('delete-zone').onclick=()=>run(async()=>{if(!await confirmAction('Удалить территорию?',`«${selected.name}» и связанные направления будут убраны из черновика. Действующие цены изменятся только после публикации.`,'Удалить из черновика'))return;
 const id=selected.id;config.zones=config.zones.filter(z=>z.id!==id);config.route_prices=config.route_prices.filter(p=>p.origin!==id&&p.destination!==id);selected=null;editorDirty=false;changed();await saveDraft();renderEditor();renderList();renderMap();renderRoutes();toast('Территория удалена из черновика');});
document.querySelectorAll('[data-tab]').forEach(button=>button.onclick=()=>setTab(button.dataset.tab));
$('pair-form').onsubmit=e=>{e.preventDefault();run(async()=>{const origin=$('pair-origin').value,destination=$('pair-destination').value;if(origin===destination)throw Error('Выберите две разные зоны');
 const prices=Object.fromEntries(bands.map(b=>[b,Number($('pair-'+b).value)]));const put=(a,b)=>{const old=config.route_prices.find(p=>p.origin===a&&p.destination===b);if(old)old.prices=copy(prices);else config.route_prices.push({origin:a,destination:b,prices:copy(prices)});};put(origin,destination);if($('pair-both').checked)put(destination,origin);changed();await saveDraft();renderRoutes();toast('Направление сохранено в черновик');});};
$('outside-prepayment').onchange=()=>{config.settings.outside_prepayment=$('outside-prepayment').checked;changed();};
$('search-form').onsubmit=e=>{e.preventDefault();run(async()=>{const q=$('place-search').value.trim();if(q.length<2)throw Error('Введите название места');const button=e.submitter;button.disabled=true;try{const results=await api('/places?q='+encodeURIComponent(q));$('search-results').hidden=false;$('search-results').innerHTML=results.length?results.map((r,i)=>`<button type="button" data-place="${i}">${esc(r.label)}</button>`).join(''):'<div class="empty-list">Ничего не найдено. Попробуйте полное название и район.</div>';
 if(results.some(r=>r.source==='GeoNames'))$('search-results').insertAdjacentHTML('beforeend','<div class="small-note" style="padding:0 15px 10px">Названия: <a href="https://www.geonames.org/" target="_blank" rel="noopener">GeoNames</a> · CC BY 4.0</div>');
 $('search-results').querySelectorAll('[data-place]').forEach(b=>b.onclick=()=>{const r=results[Number(b.dataset.place)];map.setView([r.latitude,r.longitude],14);if(searchMarker)map.removeLayer(searchMarker);searchMarker=L.circleMarker([r.latitude,r.longitude],{radius:5,color:'#7545e8',fillOpacity:1}).addTo(map);$('search-results').hidden=true;$('place-search').value=r.name;});}finally{button.disabled=false;}});};
for(const key of ['a','b'])$('check-'+key).onclick=()=>{stopDraw();selectionMode=key;setTab('zones');$('map-hint').textContent=`Нажмите на карте, чтобы указать точку ${key.toUpperCase()}`;};
$('run-check').onclick=()=>run(async()=>{if(!checkPoints.a||!checkPoints.b)throw Error('Выберите обе точки на карте');await saveDraft();const body={origin:checkPoints.a,destination:checkPoints.b,band:$('check-band').value,roundtrip:$('check-roundtrip').checked,baggage:$('check-baggage').checked,store_stop:$('check-store').checked,towing:$('check-towing').checked};if($('check-km').value)body.distance_km=Number($('check-km').value);
 try{const result=await api('/pricing/check',{method:'POST',body});$('check-result').innerHTML=`<p class="eyebrow">РАСЧЁТ ПО ЧЕРНОВИКУ</p><h3>${esc(result.origin_name)} → ${esc(result.destination_name)}</h3><div class="total">${money(result.price_rub)}</div>${(result.breakdown||[]).map(line=>`<div class="breakdown"><span>${esc(line.label)}</span><span>${money(line.amount)}</span></div>`).join('')}${result.prepayment?'<div class="prepay-note">По этому направлению требуется предоплата</div>':''}<p class="small-note">${esc(bandNames[bands.indexOf(body.band)])} · часовой пояс Нурлата</p>`;}catch(e){$('check-result').innerHTML=`<p class="eyebrow">РАСЧЁТ НЕДОСТУПЕН</p><h3>Проверьте правила маршрута</h3><p class="muted">${esc(e.message)}</p>`;throw e;}});
$('history-button').onclick=()=>run(async()=>{const rows=await api('/pricing/history');$('history-list').innerHTML=rows.length?rows.map(r=>`<div class="history-row"><div>Версия ${r.revision} · ${r.zones} зон<small>${new Date(r.created*1000).toLocaleString('ru-RU')}</small></div><button class="secondary" data-restore="${r.revision}">В черновик</button></div>`).join(''):'<div class="empty-list">Публикаций пока нет</div>';
 $('history-list').querySelectorAll('[data-restore]').forEach(button=>button.onclick=()=>run(async()=>{if(editorDirty||dirty)throw Error('Сначала сохраните свои изменения в черновик');const revision=Number(button.dataset.restore);$('history-dialog').close();if(!await confirmAction('Вернуть предыдущую версию?',`Версия ${revision} заменит текущий черновик. Действующие цены пока не изменятся.`,'Вернуть в черновик'))return;state=await api('/pricing/restore',{method:'POST',body:{revision:state.revision,source_revision:revision}});config=copy(state.config);selected=null;renderEditor();renderList();renderMap();renderSettings();renderRoutes();renderStatus();toast('Версия возвращена в черновик');}));$('history-dialog').showModal();});
$('close-history').onclick=()=>$('history-dialog').close();
window.addEventListener('beforeunload',e=>{if(dirty||editorDirty){e.preventDefault();e.returnValue='';}});
(async()=>{try{csrf=(await api('/session')).csrf;await initApp();}catch{} })();
document.addEventListener('pointerdown',event=>{if(!event.target.closest('.map-toolbar'))$('search-results').hidden=true;});
