(function(){
 'use strict';
 const root=()=>document.getElementById('sasRadarCommandCenter');
 const readRows=()=>{
  try{
   const s=typeof terminalState!=='undefined'?terminalState:null;
   if(!s)return {all:[],confirmed:[],watch:[]};
   // Count exactly what the results list shows.
   if(window.sasUnifiedRadarRows){const all=window.sasUnifiedRadarRows().map(x=>({x,ok:!x._uiPreliminary}));return {all,confirmed:all.filter(v=>v.ok),watch:all.filter(v=>!v.ok),past:s.radarDay?.is_today===false&&all.length>0&&all.every(v=>v.x._uiPast)};}
   const map=new Map();
   [...(Array.isArray(s.radar)?s.radar:[]),...(Array.isArray(s.preliminaryRadar)?s.preliminaryRadar:[])].forEach(x=>{
    if(!x||typeof x!=='object')return;
    const symbol=String(x.symbol||x.ticker||'').trim().toUpperCase();if(!symbol)return;
    const ok=(x.opportunity_status||x.classification?.opportunity_status)==='confirmed'||x.radar_tier==='confirmed';
    const old=map.get(symbol);if(!old||(ok&&!old.ok))map.set(symbol,{x,ok});
   });
   const values=[...map.values()];
   return {all:values,confirmed:values.filter(v=>v.ok),watch:values.filter(v=>!v.ok)};
  }catch(_){return {all:[],confirmed:[],watch:[]};}
 };
 function paint(){
  const el=root();if(!el)return;
  const rows=readRows();
  const count=el.querySelector('#sasRadarCount'),confirmed=el.querySelector('#sasRadarConfirmedCount'),watch=el.querySelector('#sasRadarWatchCount');
  if(count)count.textContent=rows.all.length.toLocaleString('ar-SA');
  const label=el.querySelector('#sasRadarCountLabel');if(label)label.textContent=rows.past?'أسهم آخر جلسة':'أسهم اليوم';
  // A finished session has no live opportunities to confirm or watch.
  if(confirmed)confirmed.textContent=rows.past?'—':rows.confirmed.length.toLocaleString('ar-SA');
  if(watch)watch.textContent=rows.past?'—':rows.watch.length.toLocaleString('ar-SA');
  const status=el.querySelector('#sasRadarCommandState'),panel=el.querySelector('#sasRadarAutoPanel');
  if(status&&panel){const scanning=panel.dataset.state==='scanning';status.textContent=scanning?'جارٍ فحص الأسهم':rows.all.length?'تم تحديث الرصد':'جاهز للرصد';}
 }
 function bind(){
  const el=root();if(!el||el.dataset.commandBound)return;el.dataset.commandBound='1';
  el.addEventListener('click',e=>{
   const btn=e.target.closest('[data-rcc-filter]');if(!btn)return;
   const radar=document.getElementById('sasUnifiedRadarRoot');
   if(radar){radar.dataset.filter=btn.dataset.rccFilter;window.sasUnifiedRadarRefresh?.();}
   if(typeof switchTerminalTab==='function')switchTerminalTab('radar');
   document.querySelectorAll('[data-rcc-filter]').forEach(x=>x.classList.toggle('is-active',x===btn));
  });
  const panel=el.querySelector('#sasRadarAutoPanel');
  if(panel)new MutationObserver(paint).observe(panel,{attributes:true,attributeFilter:['data-state'],childList:true,subtree:true,characterData:true});
  const results=el.querySelector('#dashboardRadar');
  if(results)new MutationObserver(paint).observe(results,{childList:true,subtree:true});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)paint();});
  paint();
 }
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',bind,{once:true});else bind();
 window.sasRadarCommandRefresh=paint;
})();