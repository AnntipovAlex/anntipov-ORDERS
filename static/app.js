const $ = id => document.getElementById(id);
let previewKey = '', writable = false, missing = [], requestVersion = 0;
const now = new Date();
function localMinute(d){return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16)}
$('moment').value = localMinute(now);
async function api(path, body) {
  const r = await fetch('/api/'+path, body === undefined ? {} : {
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data = await r.json();
  if (!r.ok || data.error) throw Error(data.error || 'Ошибка запроса');
  return data;
}
function error(e){$('error').textContent=e ? e.message : ''}
function invalidate(){previewKey='';$('execute').disabled=true;$('previewRows').replaceChildren()}
function fill(select, rows, title, keep) {
  select.replaceChildren(new Option(title,''));
  for(const x of rows) select.add(new Option(x.name,x.id));
  if(keep && rows.some(x=>x.id===keep)) select.value=keep;
}
async function options(){
  const q=$('query').value, keep=$('agent').value;
  const x=await api('options?q='+encodeURIComponent(q));
  if(q!==$('query').value)return;
  fill($('agent'),x.agents,'Все контрагенты',keep);
  fill($('state'),x.states,'Все статусы',$('state').value);
  writable=x.writable;
  $('mode').textContent=x.demo?'Демонстрационный режим':writable?'МойСклад · запись разрешена':'МойСклад · только чтение';
}
let timer;
$('query').oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>options().catch(error),300)};
options().catch(error);
function clearSearch(){requestVersion++;missing=[];invalidate();$('orders').replaceChildren();$('count').textContent='Повторите поиск.';$('preview').disabled=true}
for(const id of ['query','agent','state','planned']) $(id).onchange=clearSearch;
$('moment').onchange=invalidate;
function line(parent, text, cls='') {
  const d=document.createElement('div');d.className='row '+cls;const s=document.createElement('span');s.textContent=text;d.append(s);parent.append(d);return d;
}
function selected(){return [...$('orders').querySelectorAll('input:checked')].map(e=>e.value)}
// Counterparty filter with a removable value and two matching modes.
let negative=true, chipValue='', menuVersion=0, filterTimer;
function filterValue(){return ($('filterInput').value.trim()||chipValue).trim()}
function renderChip(){
  $('chipText').textContent=chipValue;
  $('agentChip').hidden=!chipValue;
  $('filterInput').placeholder=chipValue?'':'Введите название';
}
function closeMenu(){
  menuVersion++;$('filterMenu').hidden=true;$('filterOpen').setAttribute('aria-expanded','false');
}
function chooseValue(value){
  chipValue=value.trim();$('filterInput').value='';renderChip();closeMenu();clearSearch();
}
function renderOperator(){
  $('operator').textContent=negative?'×':'•';
  $('operator').classList.toggle('positive',!negative);
  const title=negative?'Не содержит':'Содержит';
  $('operatorText').textContent=title;$('operator').title=title;
  $('operator').setAttribute('aria-label',title+'. Переключить режим');
}
$('operator').onclick=()=>{negative=!negative;renderOperator();closeMenu();clearSearch()};
$('removeChip').onclick=()=>{chooseValue('');$('filterInput').focus()};
async function showMenu(){
  const q=$('filterInput').value.trim(), version=++menuVersion, menu=$('filterMenu');
  menu.replaceChildren();menu.hidden=false;$('filterOpen').setAttribute('aria-expanded','true');
  try{
    const x=await api('options?q='+encodeURIComponent(q));
    if(version!==menuVersion)return;
    const values=[...new Set([...(q?[q]:[]),...x.agents.map(a=>a.name)])];
    for(const value of values){
      const b=document.createElement('button');b.type='button';b.textContent=value;
      b.onmousedown=e=>e.preventDefault();b.onclick=()=>chooseValue(value);menu.append(b);
    }
    if(!values.length){const p=document.createElement('div');p.textContent='Нет вариантов';menu.append(p)}
  }catch(e){if(version===menuVersion){closeMenu();error(e)}}
}
$('filterOpen').onclick=()=>{if($('filterMenu').hidden)showMenu();else closeMenu()};
$('filterInput').oninput=()=>{
  if(chipValue){chipValue='';renderChip()}
  clearSearch();clearTimeout(filterTimer);filterTimer=setTimeout(showMenu,250);
};
$('filterInput').onkeydown=e=>{
  if(e.key==='Enter'){e.preventDefault();chooseValue($('filterInput').value)}
  if(e.key==='Escape')closeMenu();
};
$('agentFilter').addEventListener('focusout',()=>setTimeout(()=>{
  if(!$('agentFilter').contains(document.activeElement)){
    if($('filterInput').value.trim())chooseValue($('filterInput').value);
    else closeMenu();
  }
},0));
document.addEventListener('click',e=>{if(!$('agentFilter').contains(e.target))closeMenu()});
renderChip();renderOperator();
$('search').onclick=async()=>{
  clearSearch();error();const version=requestVersion;$('search').disabled=true;
  try{
    const x=await api('search',{agent:$('agent').value,state:$('state').value,planned:$('planned').value,excludeAgent:negative?filterValue():'',agentContains:negative?'':filterValue()});
    if(version!==requestVersion)return;
    missing=x.missing;
    $('count').textContent='Найдено: '+x.total+' · Без отгрузок: '+missing.length+
      (x.unknown.length?' · Связи не определены: '+x.unknown.length:'');
    for(const o of missing){
      const row=document.createElement('label');row.className='row';
      const box=document.createElement('input');box.type='checkbox';box.value=o.id;box.checked=true;
      box.onchange=()=>{invalidate();$('preview').disabled=!selected().length};
      const span=document.createElement('span');span.textContent=o.name+(o.planned?' · '+o.planned:'');
      row.append(box,span);$('orders').append(row);
    }
    $('preview').disabled=!missing.length;
  }catch(e){error(e)}finally{$('search').disabled=false}
};
$('preview').onclick=async()=>{
  invalidate();error();$('preview').disabled=true;
  try{
    const x=await api('preview',{ids:selected(),moment:$('moment').value});
    previewKey=x.preview;
    for(const r of x.rows)line($('previewRows'),r.error?(r.name||r.id)+' · '+r.error:
      r.name+' · '+r.stock+' · '+r.action,r.error?'warn':r.action==='черновик'?'warn':'good');
    if(!x.writable)line($('previewRows'),'Запись отключена на сервере.','warn');
    $('execute').disabled=!x.writable||!x.rows.some(r=>!r.error);
  }catch(e){error(e)}finally{$('preview').disabled=!selected().length}
};
$('execute').onclick=async()=>{
  if(!previewKey||!confirm('Создать документы по результатам предпросмотра?'))return;
  const key=previewKey;invalidate();error();$('execute').disabled=true;
  $('report').replaceChildren();line($('report'),'Выполняется…');
  try{
    const x=await api('execute',{preview:key,confirm:true});
    $('report').replaceChildren();
    for(const r of x.report)line($('report'),(r.name||r.id)+' · '+(r.error||r.result+' · '+r.mode),r.error?'warn':'good');
  }catch(e){error(e);$('report').textContent='Результат неизвестен. Проверьте документы перед повтором.'}
  clearSearch();
};

// Calendar controls write the same local-minute values used by the search API.
function calendarControl(root) {
  const source=root.querySelector('input'), title=root.dataset.dateLabel, dateOnly=source.type==='date';
  const trigger=document.createElement('button');trigger.type='button';trigger.className='date-trigger';
  trigger.setAttribute('aria-label',title);trigger.setAttribute('aria-expanded','false');
  const display=document.createElement('span'), icon=document.createElement('span');
  icon.className='date-icon';icon.textContent='▦';icon.setAttribute('aria-hidden','true');
  trigger.append(display,icon);root.append(trigger);
  const popup=document.createElement('div');popup.className='calendar-popup';popup.hidden=true;
  popup.setAttribute('role','dialog');popup.setAttribute('aria-label',title);root.append(popup);
  const pad=n=>String(n).padStart(2,'0');
  const dateKey=d=>d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  const today=new Date();
  let view, draft, hours, minutes;
  function refreshDisplay(){
    const value=source.value;
    display.textContent=value?value.slice(0,10).split('-').reverse().join('.')+(dateOnly?'':' '+value.slice(11,16)):(dateOnly?'Выберите дату':'Выберите дату и время');
    trigger.classList.toggle('empty',!value);
  }
  function button(text,cls,action,label){
    const b=document.createElement('button');b.type='button';b.className=cls;b.textContent=text;
    if(label)b.setAttribute('aria-label',label);
    b.onclick=action;return b;
  }
  function close(focus=false){
    popup.hidden=true;trigger.setAttribute('aria-expanded','false');
    if(focus)trigger.focus();
  }
  function commit(value){
    source.value=value;source.dispatchEvent(new Event('change',{bubbles:true}));
    refreshDisplay();close(true);
  }
  function draw(){
    popup.replaceChildren();
    const head=document.createElement('div');head.className='calendar-head';
    const month=document.createElement('strong');
    const name=new Intl.DateTimeFormat('ru-RU',{month:'long'}).format(view);
    month.textContent=name.charAt(0).toUpperCase()+name.slice(1)+' '+view.getFullYear();
    const move=n=>{view=new Date(view.getFullYear(),view.getMonth()+n,1);draw()};
    head.append(button('‹','calendar-nav',()=>move(-1),'Предыдущий месяц'),month,
      button('›','calendar-nav',()=>move(1),'Следующий месяц'));popup.append(head);
    const grid=document.createElement('div');grid.className='calendar-grid';
    for(const day of ['Пн','Вт','Ср','Чт','Пт','Сб','Вс']){
      const el=document.createElement('span');el.className='weekday';el.textContent=day;grid.append(el);
    }
    const first=new Date(view.getFullYear(),view.getMonth(),1);
    const offset=(first.getDay()+6)%7;
    for(let i=0;i<42;i++){
      const d=new Date(first.getFullYear(),first.getMonth(),1-offset+i), key=dateKey(d);
      const b=button(String(d.getDate()),'calendar-day',()=>{
        draft=key;
        if(d.getMonth()!==view.getMonth())view=new Date(d.getFullYear(),d.getMonth(),1);
        draw();
      },key.split('-').reverse().join('.'));
      if(d.getMonth()!==view.getMonth())b.classList.add('other-month');
      if(key===dateKey(today))b.classList.add('today');
      b.setAttribute('aria-pressed',String(key===draft));grid.append(b);
    }
    popup.append(grid);
    if(!dateOnly){
    const time=document.createElement('div');time.className='calendar-time';
    const timeLabel=document.createElement('span');timeLabel.textContent='Время';time.append(timeLabel);
    function number(value,max,label,change){
      const n=document.createElement('input');n.type='number';n.min='0';n.max=String(max);n.step='1';
      n.value=pad(value);n.setAttribute('aria-label',label);
      n.oninput=()=>change(n.value===''?0:Number(n.value));
      n.onblur=()=>{const v=Math.max(0,Math.min(max,Math.trunc(Number(n.value)||0)));change(v);n.value=pad(v)};
      return n;
    }
    time.append(number(hours,23,'Часы',v=>hours=v),document.createTextNode(':'),
      number(minutes,59,'Минуты',v=>minutes=v));popup.append(time);
    }
    const footer=document.createElement('div');footer.className='calendar-footer';
    if(!source.required)footer.append(button('Очистить','calendar-secondary',()=>commit('')));
    footer.append(button('Применить','calendar-apply',()=>{
      hours=Math.max(0,Math.min(23,Math.trunc(hours||0)));
      minutes=Math.max(0,Math.min(59,Math.trunc(minutes||0)));
      commit(dateOnly?draft:draft+'T'+pad(hours)+':'+pad(minutes));
    }));popup.append(footer);
  }
  trigger.onclick=()=>{
    if(!popup.hidden){close();return}
    document.querySelectorAll('.calendar-popup:not([hidden])').forEach(p=>p.dispatchEvent(new Event('calendarclose')));
    const value=source.value, initial=value||dateKey(today)+'T'+pad(today.getHours())+':'+pad(today.getMinutes());
    draft=initial.slice(0,10);hours=Number(initial.slice(11,13));minutes=Number(initial.slice(14,16));
    const [y,m]=draft.split('-').map(Number);view=new Date(y,m-1,1);
    draw();popup.hidden=false;trigger.setAttribute('aria-expanded','true');
  };
  popup.addEventListener('calendarclose',()=>close());
  root.addEventListener('keydown',e=>{if(e.key==='Escape'&&!popup.hidden){e.preventDefault();close(true)}});
  document.addEventListener('click',e=>{if(!e.composedPath().includes(root))close()});
  source.addEventListener('change',refreshDisplay);refreshDisplay();
}
document.querySelectorAll('.date-control').forEach(calendarControl);
