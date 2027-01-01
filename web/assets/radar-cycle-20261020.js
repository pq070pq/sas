/* SAS PRO radar status text (the single writer) and short-lived candle cache. Scans are scheduled elsewhere. */
(function(){
 'use strict';
 if(window.__sasRadarCycleUI)return;window.__sasRadarCycleUI=true;
 const $=id=>document.getElementById(id);
 const TZ='America/New_York';
 const CACHE_TTL=90*1000;
 const candleCache=new Map();
 window.SASProCandleCache={
   get(key){const item=candleCache.get(String(key));if(!item)return null;if(Date.now()-item.at>CACHE_TTL){candleCache.delete(String(key));return null;}return item.value;},
   set(key,value){if(!key||!value)return; candleCache.set(String(key),{at:Date.now(),value});if(candleCache.size>300){for(const [k,v] of candleCache){if(Date.now()-v.at>CACHE_TTL)candleCache.delete(k);}while(candleCache.size>300)candleCache.delete(candleCache.keys().next().value);}},
   clear(key){if(key==null)candleCache.clear();else candleCache.delete(String(key));}
 };
 const parts=()=>{const a=new Intl.DateTimeFormat('en-US',{timeZone:TZ,weekday:'short',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date());const o={};a.forEach(x=>o[x.type]=x.value);return {day:o.weekday,y:+o.year,mo:+o.month,d:+o.day,h:+o.hour,m:+o.minute};};
 // Same session boundaries as market_status() in app/market_calendar.py.
 function session(){
   const p=parts(),mins=p.h*60+p.m,weekday=['Mon','Tue','Wed','Thu','Fri'].includes(p.day);
   if(window.sasIsMarketHoliday?.(p.y,p.mo,p.d))return {key:'closed',label:'السوق الأمريكي مغلق · عطلة رسمية',closed:true};
   if(p.day==='Sat'||p.day==='Sun'&&mins<1260||p.day==='Fri'&&mins>=1200)return {key:'closed',label:'السوق الأمريكي مغلق · عطلة نهاية الأسبوع',closed:true};
   if(weekday&&mins>=570&&mins<960)return {key:'open',label:'السوق الأمريكي مفتوح',closed:false};
   if(weekday&&mins>=240&&mins<570)return {key:'preopen',label:'جلسة ما قبل الافتتاح',closed:false};
   if(weekday&&mins>=960&&mins<1200)return {key:'after',label:'جلسة ما بعد الإغلاق',closed:false};
   return {key:'night',label:'الفترة الليلية',closed:false};
 }
 window.sasRadarSession=session;
 const clock=new Intl.DateTimeFormat('ar-SA-u-ca-gregory-nu-latn',{timeZone:'Asia/Riyadh',hour:'numeric',minute:'2-digit',hour12:true});
 // Writing only on change stops screen readers from announcing the same status every second.
 const put=(el,text)=>{if(el&&el.textContent!==text)el.textContent=text;};
 function paint(){
   const s=session(),radar=window.sasRadarState?.()||{scanning:false,nextAt:0},panel=$('sasRadarAutoPanel');
   const title=radar.scanning?'الرادار يمسح الآن':s.label;
   const detail=radar.scanning?(s.closed?'مسح يدوي والسوق مغلق؛ قد لا تتوفر أسعار حية':'نبحث عن فرص مطابقة للشروط المعتمدة')
     :s.closed?'يعود المسح التلقائي مع أول جلسة تداول'
     :radar.nextAt>Date.now()?'المسح التالي الساعة '+clock.format(radar.nextAt):'المسح التلقائي يعمل أثناء فتح التطبيق';
   put($('sasRadarAutoTitle'),title);put($('sasRadarAutoDetail'),detail);
   const state=radar.scanning?'scanning':s.closed?'night':s.key;
   if(panel){if(panel.dataset.state!==state)panel.dataset.state=state;if(panel.getAttribute('aria-label')!==title)panel.setAttribute('aria-label',title);}
 }
 window.sasRadarStatusPaint=paint;
 function init(){paint();window.setInterval(paint,1000);}
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init,{once:true});else init();
})();
