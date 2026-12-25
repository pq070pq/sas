(function(){
 'use strict';
 const root=document.getElementById('sasRadarCommandCenter');
 if(!root||root.dataset.hybridReady==='1')return;
 root.dataset.hybridReady='1';
 const visual=root.querySelector('.sas-rcc-visual-column');
 if(!visual)return;
 const flow=document.createElement('section');
 flow.className='sas-hybrid-flow';
 flow.setAttribute('aria-label','مراحل محرك الرادار');
 flow.innerHTML='<div class="sas-hybrid-flow-head"><b>مسار اكتشاف الفرص</b><span>مراحل المحرك الموحد</span></div><div class="sas-hybrid-flow-steps"><div class="sas-hybrid-step"><i>01</i><b>الاكتشاف</b><small>جمع الرموز</small></div><span class="sas-hybrid-connector"></span><div class="sas-hybrid-step"><i>02</i><b>الفرز</b><small>الزخم والسيولة</small></div><span class="sas-hybrid-connector"></span><div class="sas-hybrid-step"><i>03</i><b>التأكيد</b><small>الشروط الفنية</small></div><span class="sas-hybrid-connector"></span><div class="sas-hybrid-step"><i>04</i><b>النتائج</b><small>الفرص المؤهلة</small></div></div>';
 visual.appendChild(flow);
 const count=document.createElement('div');
 count.className='sas-hybrid-live-counts';
 count.innerHTML='<div><small>رموز معروضة</small><b data-count="all">—</b></div><div><small>فرص مؤكدة</small><b data-count="confirmed">—</b></div><div><small>مرشحو المراقبة</small><b data-count="watch">—</b></div>';
 root.querySelector('.sas-rcc-copy')?.appendChild(count);
 const getState=()=>typeof terminalState!=='undefined'?terminalState:null;
 function update(){
  const s=getState();if(!s)return;
  const map=new Map();
  [...(Array.isArray(s.radar)?s.radar:[]),...(Array.isArray(s.preliminaryRadar)?s.preliminaryRadar:[])].forEach(x=>{
   if(!x||typeof x!=='object')return;
   const sym=String(x.symbol||x.ticker||'').trim().toUpperCase();if(!sym)return;
   const confirmed=(x.opportunity_status||x.classification?.opportunity_status)==='confirmed'||x.radar_tier==='confirmed';
   const prev=map.get(sym);if(!prev||confirmed)map.set(sym,confirmed);
  });
  const total=map.size,confirmed=[...map.values()].filter(Boolean).length,watch=total-confirmed;
  const fmt=n=>Number(n).toLocaleString('ar-SA');
  count.querySelector('[data-count="all"]').textContent=fmt(total);
  count.querySelector('[data-count="confirmed"]').textContent=fmt(confirmed);
  count.querySelector('[data-count="watch"]').textContent=fmt(watch);
  const scanning=!!root.querySelector('#radarScanBtn.is-scanning');
  root.classList.toggle('sas-hybrid-scanning',scanning);
  root.dataset.radarState=scanning?'scanning':total?'results':'idle';
 }
 update();
 const observer=new MutationObserver(update);
 observer.observe(root,{subtree:true,attributes:true,attributeFilter:['class','data-state']});
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)update();});
 if(typeof window.sasUnifiedRadarRefresh==='function'){
  const original=window.sasUnifiedRadarRefresh;
  window.sasUnifiedRadarRefresh=function(){const out=original.apply(this,arguments);update();return out;};
 }
 setInterval(update,1800);
})();