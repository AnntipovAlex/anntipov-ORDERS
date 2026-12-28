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
for(const id of ['query','agent','state','planned','excludeAgent']) $(id).onchange=clearSearch;
$('moment').onchange=invalidate;
function line(parent, text, cls='') {
  const d=document.createElement('div');d.className='row '+cls;const s=document.createElement('span');s.textContent=text;d.append(s);parent.append(d);return d;
}
function selected(){return [...$('orders').querySelectorAll('input:checked')].map(e=>e.value)}
$('search').onclick=async()=>{
  clearSearch();error();const version=requestVersion;$('search').disabled=true;
  try{
    const x=await api('search',{agent:$('agent').value,state:$('state').value,planned:$('planned').value,excludeAgent:$('excludeAgent').value});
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
