(function(){
 'use strict';
 const rootId='sasUnifiedRadarRoot';
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const num=v=>{const n=Number(v);return Number.isFinite(n)?n:null;};
 const price=v=>{const n=num(v);return n!==null&&n>0?'$'+n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:4}):'—';};
 const pct=v=>{const n=num(v);return n===null?'—':(n>0?'+':'')+n.toFixed(2)+'%';};
 const when=v=>{
  if(!v)return 'وقت التحديث غير متاح';
  // Only reformat values that carry a zone; anything else is shown exactly as received.
  const d=/^\d{4}-\d\d-\d\dT.*(Z|[+-]\d\d:?\d\d)$/.test(String(v))?new Date(v):null;
  return d&&!isNaN(d)?new Intl.DateTimeFormat('ar-SA-u-ca-gregory-nu-latn',{timeZone:'Asia/Riyadh',day:'numeric',month:'short',hour:'numeric',minute:'2-digit',hour12:true}).format(d):String(v);
 };
 const score=x=>num(x.quality_score??x.opening_opportunity_score??x.classification?.score);
 const category=x=>{
  const raw=String(x.momentum_section||x.section||x.classification?.momentum_section||x.classification?.momentum_label||x.radar_checks?.momentum_label||'').toLowerCase();
  if(raw.includes('breakout')||raw.includes('اختراق'))return 'breakout';
  if(raw.includes('accumulation')||raw.includes('تجميع'))return 'accumulation';
  if(raw.includes('reversal')||raw.includes('ارتداد'))return 'reversal';
  if(raw.includes('short')||raw.includes('ضغط'))return 'short';
  if(raw.includes('scalp')||raw.includes('مضارب'))return 'intraday';
  return 'momentum';
 };
 const labels={all:'الكل',momentum:'زخم',breakout:'اختراق',reversal:'ارتداد',accumulation:'تجميع',short:'ضغط شورت',intraday:'مضاربة'};
 const state=()=>typeof terminalState!=='undefined'?terminalState:null;
 const dayLabel=day=>{
  if(!day?.session_date)return 'أسهم اليوم';
  const date=new Intl.DateTimeFormat('ar-SA-u-ca-gregory-nu-latn',{timeZone:'UTC',weekday:'long',day:'numeric',month:'long'}).format(new Date(day.session_date+'T00:00:00Z'));
  return (day.is_today?'أسهم اليوم، ':'أسهم آخر جلسة، ')+date;
 };
 function rows(){
  const s=state(); if(!s)return [];
  const map=new Map(),day=s.radarDay;
  // The day's recorded stocks are the base; a live scan replaces any entry it has newer data for.
  (Array.isArray(day?.stocks)?day.stocks:[]).forEach(x=>{const symbol=String(x?.symbol||'').trim().toUpperCase();if(symbol)map.set(symbol,{...x,symbol,_uiDay:true,_uiPast:day.is_today!==true,_uiPreliminary:x.opportunity_status!=='confirmed'});});
  [...(Array.isArray(s.radar)?s.radar:[]),...(Array.isArray(s.preliminaryRadar)?s.preliminaryRadar:[])].forEach(x=>{
   if(!x||typeof x!=='object')return;
   const symbol=String(x.symbol||x.ticker||'').trim().toUpperCase();if(!symbol)return;
   const confirmed=(x.opportunity_status||x.classification?.opportunity_status)==='confirmed'||x.radar_tier==='confirmed';
   const old=map.get(symbol);
   const oldConfirmed=old&&((old.opportunity_status||old.classification?.opportunity_status)==='confirmed'||old.radar_tier==='confirmed');
   if(!old||old._uiDay||(confirmed&&!oldConfirmed))map.set(symbol,{...x,symbol,_uiPreliminary:!confirmed});
  });
  return [...map.values()];
 }
 function render(){
  const root=document.getElementById(rootId);if(!root)return;
  const all=rows(),query=String(root.querySelector('#sasUnifiedRadarSearch')?.value||'').trim().toUpperCase();
  const active=root.dataset.filter||'all',sort=root.dataset.sort||'score';
  let items=all.filter(x=>(active==='all'||category(x)===active)&&(!query||String(x.symbol).includes(query)));
  items.sort((a,b)=>sort==='change'?(num(b.live_change_pct??b.change_pct)||-Infinity)-(num(a.live_change_pct??a.change_pct)||-Infinity):sort==='volume'?(num(b.volume)||0)-(num(a.volume)||0):(score(b)||0)-(score(a)||0));
  const list=root.querySelector('#sasUnifiedRadarList');if(!list)return;
  const turned=root.querySelector('#sasRadarRejected'),turnedHtml=window.sasRejectedToday?.(state()?.radarDay)||'';
  // Rebuild only on change, so an open list does not close on refresh.
  if(turned&&turned.dataset.html!==turnedHtml){turned.dataset.html=turnedHtml;turned.innerHTML=turnedHtml;}
  root.querySelector('#sasUnifiedRadarCount').textContent=items.length===1?'سهم واحد':items.length===2?'سهمان':items.length>=3&&items.length<=10?items.length+' أسهم':items.length+' سهمًا';
  window.sasRadarCommandRefresh?.();
  const day=state()?.radarDay,title=root.querySelector('#sasRadarDayTitle'),label=dayLabel(day);
  if(title)title.textContent=label;
  root.querySelector('#sasUnifiedRadarTotal').textContent=all.length.toLocaleString('ar-SA',{hour12:true});
  document.querySelectorAll('[data-sas-radar-filter]').forEach(b=>{const on=b.dataset.sasRadarFilter===active;b.classList.toggle('is-active',on);b.setAttribute('aria-pressed',String(on));});
  const s=state(),last=s?.radarLifecycle||{active:[],history:[]};
  root.querySelector('#sasUnifiedRadarLifecycle').textContent='فرص متابعة: '+(last.active||[]).length+' • سجل سابق: '+(last.history||[]).length;
  if(!items.length){list.innerHTML='<div class="sas-ur-empty"><b>'+(all.length?'لا توجد نتائج مطابقة للفلاتر':'لم يرصد الرادار أسهمًا بعد')+'</b><p>'+(all.length?'غيّر الاستراتيجية أو كلمة البحث لعرض بقية الأسهم.':'تظهر هنا تلقائيًا أسهم كل يوم عندما يرصدها الرادار.')+'</p></div>';return;}
  const cards=items.map(x=>{
   const sym=esc(x.symbol),move=num(x.live_change_pct??x.change_pct),confirmed=!x._uiPreliminary;
   const entry=x.targets?.entry??x.entry_price??x.targets?.entry_price;
   const stop=x.targets?.exit??x.targets?.stop??x.stop_loss;
   const target=Array.isArray(x.targets?.targets)?x.targets.targets[0]:(x.targets?.target??x.target_price);
   const source=esc(x.live_price_source||x.data_source||'مصدر السعر غير محدد');
   const updated=esc(when(x.live_price_at||x.quote_updated_at||x.scan_at));
   const hasTime=Boolean(x.live_price_at||x.quote_updated_at||x.scan_at);
   const tags=[labels[category(x)]||'زخم',confirmed?'فرصة مؤكدة':x._uiPast?'من جلسة سابقة':'مرشح للمراقبة',x.radar_checks?.rvol?'RVOL متحقق':null].filter(Boolean);
   return '<article class="sas-ur-card"><div class="sas-ur-card-top"><div><span class="sas-ur-symbol">'+sym+'</span><span class="sas-ur-market">'+esc(x.exchange||'US Equity')+'</span></div><span class="sas-ur-status '+(confirmed?'is-confirmed':'is-watch')+'">'+(confirmed?'مؤكدة':x._uiPast?'آخر جلسة':'مراقبة')+'</span></div><div class="sas-ur-price-row"><strong>'+price(x.live_price??x.price)+'</strong><span class="'+(move!==null&&move>=0?'is-up':'is-down')+'">'+pct(move)+'</span></div><div class="sas-ur-meta"><span>'+source+'</span><span>'+(hasTime?'تحديث: '+updated:x.detected_at?'رُصد: '+esc(when(x.detected_at)):updated)+'</span></div><div class="sas-ur-tags">'+tags.map(t=>'<span>'+esc(t)+'</span>').join('')+'</div><div class="sas-ur-levels"><div><small>الدخول</small><b>'+price(entry)+'</b></div><div><small>الوقف</small><b>'+price(stop)+'</b></div><div><small>الهدف الأول</small><b>'+price(target)+'</b></div><div><small>درجة SAS</small><b>'+(score(x)!==null?score(x).toFixed(1):'—')+'</b></div></div>'+(typeof sasLatestFiling==='function'?sasLatestFiling(x.latest_filing):'')+'<div class="sas-ur-actions"><button type="button" data-sas-ur-action="analyze" data-symbol="'+sym+'">تحليل السهم</button><button type="button" class="is-secondary" data-sas-ur-action="copy" data-symbol="'+sym+'">نسخ الرمز</button></div></article>';
  }).join('');
  if(root.dataset.view==='table'){
   list.innerHTML='<div class="sas-ur-table-wrap"><table class="sas-ur-table"><thead><tr><th>السهم</th><th>السعر</th><th>التغير</th><th>الدخول</th><th>الوقف</th><th>الهدف</th><th>الحالة</th><th>تحليل</th></tr></thead><tbody>'+items.map(x=>'<tr><td><b>'+esc(x.symbol)+'</b></td><td>'+price(x.live_price??x.price)+'</td><td>'+pct(x.live_change_pct??x.change_pct)+'</td><td>'+price(x.targets?.entry??x.entry_price)+'</td><td>'+price(x.targets?.exit??x.targets?.stop)+'</td><td>'+price(x.targets?.targets?.[0]??x.targets?.target)+'</td><td>'+(x._uiPreliminary?'مراقبة':'مؤكدة')+'</td><td><button type="button" data-sas-ur-action="analyze" data-symbol="'+esc(x.symbol)+'">فتح</button></td></tr>').join('')+'</tbody></table></div>';
  }else list.innerHTML='<div class="sas-ur-grid">'+cards+'</div>';
 }
 function bind(){
  const root=document.getElementById(rootId);if(!root||root.dataset.bound)return;root.dataset.bound='1';
  document.addEventListener('click',e=>{
   const filter=e.target.closest('[data-sas-radar-filter]');if(filter){root.dataset.filter=filter.dataset.sasRadarFilter;render();return;}
   const view=e.target.closest('[data-sas-ur-view]');if(view){root.dataset.view=view.dataset.sasUrView;root.querySelectorAll('[data-sas-ur-view]').forEach(b=>b.classList.toggle('is-active',b===view));render();return;}
   const action=e.target.closest('[data-sas-ur-action]');if(!action)return;
   const symbol=String(action.dataset.symbol||'').trim().toUpperCase();
   if(action.dataset.sasUrAction==='copy'){
    if(navigator.clipboard?.writeText){navigator.clipboard.writeText(symbol).then(()=>{action.textContent='تم النسخ';setTimeout(()=>action.textContent='نسخ الرمز',1400);}).catch(()=>{action.textContent=symbol;});}
    else{const input=document.createElement('input');input.value=symbol;root.append(input);input.select();try{document.execCommand('copy');action.textContent='تم النسخ';}catch{}input.remove();}
   }else if(action.dataset.sasUrAction==='analyze'){
    const input=document.getElementById('symbolSearch');if(input)input.value=symbol;
    if(typeof switchTerminalTab==='function')switchTerminalTab('search');
    if(typeof analyzeSymbol==='function')analyzeSymbol();
   }
  });
  root.querySelector('#sasUnifiedRadarSearch')?.addEventListener('input',render);
  root.querySelector('#sasUnifiedRadarSort')?.addEventListener('change',e=>{root.dataset.sort=e.target.value;render();});
  document.getElementById('radarScanBtn')?.addEventListener('click',()=>{if(typeof runRadar==='function')runRadar(false);});
  document.getElementById('sasRadarShowResultsBtn')?.addEventListener('click',()=>{document.getElementById('sasUnifiedRadarRoot')?.scrollIntoView({behavior:'smooth',block:'start'});});
 }
 function init(){
  const root=document.getElementById(rootId);if(!root)return;
  bind();render();
  if(typeof window.renderRadar==='function'&&!window.renderRadar.__sasUnifiedWrapped){
   const original=window.renderRadar;
   const wrapped=function(){const result=original.apply(this,arguments);render();return result;};
   wrapped.__sasUnifiedWrapped=true;window.renderRadar=wrapped;
  }
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)render();});
 }
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init,{once:true});else init();
 window.sasUnifiedRadarRows=rows;window.sasRadarDayLabel=dayLabel;window.sasUnifiedRadarRefresh=render;
})();