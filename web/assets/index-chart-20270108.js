/* Interactive chart under the market indicators. Real closes from the server only. */
(function(){
  'use strict';
  const ITEMS=[['S&P 500','SPX','S&P 500'],['NASDAQ','IXIC','ناسداك'],['DOW JONES','DJI','داو جونز'],['VIX','VIX','VIX'],['GOLD','XAU/USD','الذهب'],['BITCOIN','BTC/USD','البيتكوين']];
  const RANGES=[['week','أسبوع'],['month','شهر'],['quarter','3 أشهر'],['year','سنة']];
  const H=210,TOP=14,BOTTOM=26,SIDE=10,NS='http://www.w3.org/2000/svg',cache=new Map();
  let root,plot,symbol='SPX',range='month',data=null,at=null,ticket=0;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  const shape=(tag,attrs)=>{const n=document.createElementNS(NS,tag);for(const k in attrs)n.setAttribute(k,attrs[k]);return n;};
  const money=()=>symbol==='XAU/USD'||symbol==='BTC/USD';
  const num=v=>(money()?'$':'')+Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  const day=(t,opts)=>new Intl.DateTimeFormat('ar-SA-u-ca-gregory-nu-latn',{timeZone:data.intraday?'Asia/Riyadh':'UTC',...opts}).format(new Date(t*1000));
  const fullDate=t=>day(t,data.intraday?{weekday:'long',day:'numeric',month:'long',hour:'numeric',minute:'2-digit',hour12:true}:{weekday:'long',day:'numeric',month:'long',year:'numeric'});

  function build(){
    const host=document.querySelector('#sasHomeIndices .sas-index-ribbon');if(!host||root)return;
    root=el('div','idx-chart');
    const names=el('div','idx-tabs'),spans=el('div','idx-ranges');
    names.setAttribute('role','group');names.setAttribute('aria-label','اختيار المؤشر');spans.setAttribute('role','group');spans.setAttribute('aria-label','اختيار الفترة');
    for(const [,id,label] of ITEMS){const b=el('button','',label);b.type='button';b.dataset.idx=id;b.onclick=()=>choose(id,range);names.append(b);}
    for(const [id,label] of RANGES){const b=el('button','',label);b.type='button';b.dataset.span=id;b.onclick=()=>choose(symbol,id);spans.append(b);}
    const head=el('div','idx-head');head.innerHTML='<div><b class="idx-value" dir="ltr"></b><span class="idx-move"></span></div><small class="idx-when"></small>';
    plot=el('div','idx-plot');plot.tabIndex=0;plot.setAttribute('role','img');
    const foot=el('div','idx-foot');
    root.append(names,head,plot,spans,foot);
    host.querySelector('.sas-index-viewport').after(root);
    const point=e=>{if(!data)return;const box=plot.getBoundingClientRect(),n=data.points.length-1;at=Math.max(0,Math.min(n,Math.round((e.clientX-box.left-SIDE)/(box.width-2*SIDE)*n)));mark();};
    plot.addEventListener('pointerdown',e=>{plot.setPointerCapture?.(e.pointerId);point(e);});
    plot.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||e.buttons)point(e);});
    const clear=()=>{at=null;if(data)mark();};
    for(const type of ['pointerup','pointercancel','pointerleave','blur'])plot.addEventListener(type,clear);
    plot.addEventListener('keydown',e=>{
      if(!data||!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();
      const n=data.points.length-1;at=Math.max(0,Math.min(n,(at??n)+(e.key==='ArrowRight'?1:-1)));mark();
    });
    document.addEventListener('click',e=>{
      const card=e.target.closest?.('.sas-index-card[data-sas-index]'),item=card&&ITEMS.find(x=>x[0]===card.dataset.sasIndex);
      if(item)choose(item[1],range);
    });
    new ResizeObserver(()=>{if(data)draw();}).observe(plot);
    new IntersectionObserver((seen,self)=>{if(seen.some(x=>x.isIntersecting)){self.disconnect();choose(symbol,range);}},{rootMargin:'200px'}).observe(root);
    press();
  }
  function press(){
    root.querySelectorAll('[data-idx]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.idx===symbol)));
    root.querySelectorAll('[data-span]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.span===range)));
  }
  function say(text){data=null;at=null;root.classList.remove('is-loading');plot.replaceChildren(el('p','idx-empty',text));root.querySelector('.idx-value').textContent='';root.querySelector('.idx-move').textContent='';root.querySelector('.idx-when').textContent='';root.querySelector('.idx-foot').textContent='';}

  async function choose(nextSymbol,nextRange){
    symbol=nextSymbol;range=nextRange;press();
    const mine=++ticket,key=symbol+'|'+range,kept=cache.get(key);
    if(kept&&Date.now()-kept.at<300000){data=kept.data;at=null;root.classList.remove('is-loading');draw();return;}
    root.classList.add('is-loading');
    try{
      const reply=await api('/api/market/index-chart?symbol='+encodeURIComponent(symbol)+'&range='+range,{timeoutMs:20000,retries:0});
      if(mine!==ticket)return;
      if(!Array.isArray(reply?.points)||reply.points.length<2){say('لا تتوفر بيانات هذه الفترة من المصدر الآن.');return;}
      cache.set(key,{at:Date.now(),data:reply});data=reply;at=null;root.classList.remove('is-loading');draw();
    }catch(e){if(mine===ticket)say('تعذر تحميل الشارت. اختر الفترة مرة ثانية للمحاولة.');}
  }

  function draw(){
    const p=data.points,w=plot.clientWidth;if(!w)return;
    const values=p.map(x=>x[1]),lo=Math.min(...values),hi=Math.max(...values),pad=(hi-lo)*.08||1,min=lo-pad,max=hi+pad;
    const X=i=>SIDE+i/(p.length-1)*(w-2*SIDE),Y=v=>TOP+(max-v)/(max-min)*(H-TOP-BOTTOM);
    const svg=shape('svg',{viewBox:`0 0 ${w} ${H}`,width:w,height:H,'aria-hidden':'true'});
    const line=p.map((x,i)=>(i?'L':'M')+X(i).toFixed(1)+' '+Y(x[1]).toFixed(1)).join('');
    for(const q of [0,.5,1])svg.append(shape('line',{class:'idx-grid',x1:SIDE,x2:w-SIDE,y1:TOP+q*(H-TOP-BOTTOM),y2:TOP+q*(H-TOP-BOTTOM)}));
    svg.append(shape('path',{class:'idx-area',d:line+`L${X(p.length-1)} ${H-BOTTOM}L${SIDE} ${H-BOTTOM}Z`}),shape('path',{class:'idx-line',d:line}));
    const label={day:'numeric',month:'short'};
    for(const [i,anchor] of [[0,'start'],[Math.floor((p.length-1)/2),'middle'],[p.length-1,'end']]){
      const t=shape('text',{class:'idx-tick',x:X(i),y:H-6,'text-anchor':anchor});t.textContent='\u2067'+day(p[i][0],range==='year'?{month:'short',year:'numeric'}:label)+'\u2069';svg.append(t);
    }
    const rule=shape('line',{class:'idx-rule',y1:TOP-6,y2:H-BOTTOM}),dot=shape('circle',{class:'idx-dot',r:5});svg.append(rule,dot);
    plot.replaceChildren(svg);plot._={X,Y,rule,dot};
    const foot=root.querySelector('.idx-foot');foot.replaceChildren();
    for(const [name,value] of [['أعلى إغلاق',hi],['أدنى إغلاق',lo]]){const s=el('span','',(data.intraday?name.replace('إغلاق','سعر'):name)+' ');const b=el('b','',num(value));b.dir='ltr';s.append(b);foot.append(s);}
    foot.append(el('small','','المصدر: '+(data.source||'غير متوفر')));
    mark();
  }
  function mark(){
    const p=data.points,i=at??p.length-1,[t,v]=p[i],{X,Y,rule,dot}=plot._,change=(v/p[0][1]-1)*100,flat=Math.abs(change)<.005;
    dot.setAttribute('cx',X(i));dot.setAttribute('cy',Y(v));rule.setAttribute('x1',X(i));rule.setAttribute('x2',X(i));rule.style.opacity=at===null?0:1;
    root.querySelector('.idx-value').textContent=num(v);
    const move=root.querySelector('.idx-move');move.className='idx-move '+(flat?'':change>0?'up':'down');
    move.textContent=i===0?'بداية الفترة':flat?'بدون تغير':(change>0?'▲ ارتفاع ':'▼ انخفاض ')+Math.abs(change).toFixed(2)+'% من بداية الفترة';
    root.querySelector('.idx-when').textContent=(at===null?'آخر قراءة: ':'')+fullDate(t);
    plot.setAttribute('aria-label',ITEMS.find(x=>x[1]===symbol)[2]+'، '+num(v)+'، '+move.textContent+'، '+fullDate(t));
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',build,{once:true});else build();
})();
