/* Support, resistance and target ladder. Every number comes from the server; nothing is estimated here. */
(function(){
  'use strict';
  const num=v=>{const n=Number(v);return v!==null&&v!==''&&Number.isFinite(n)&&n>0?n:null;};
  const list=(...v)=>[...new Set(v.flat().map(num).filter(Boolean))];
  const usd=n=>'$'+money(n);
  const memory=new Map();

  function read(quote,tech,levels){
    const t=tech||{},l=levels||{};
    return {
      closeOnly:!num(quote?.price)||quote?.is_last_close===true,
      price:num(quote?.price)||num(t.price)||num(l.close),
      supports:list(t.support_levels||[],l.support_levels||[],t.support),
      resistances:list(t.resistance_levels||[],l.resistance_levels||[],t.resistance),
      targets:list(t.targets||[],t.target1),stop:num(t.exit)||num(t.stop)
    };
  }

  function card(d,mode,rr){
    const price=d.price,ok=mode==='ready';
    // A level the live price has already crossed is no longer support or resistance.
    d.supports=d.supports.filter(x=>!price||x<price).sort((a,b)=>b-a).slice(0,3);
    d.targets=ok?d.targets.filter(x=>!price||x>price).sort((a,b)=>a-b).slice(0,3):[];
    d.resistances=list(d.resistances,d.targets).filter(x=>!price||x>price).sort((a,b)=>a-b).slice(0,4);
    d.stop=ok&&d.stop&&(!price||d.stop<price)?d.stop:null;
    const gain=d.targets[0]-price,risk=price-d.stop;
    if((!rr||rr==='—')&&d.targets.length&&d.stop&&gain>0&&risk>0)rr=(gain/risk).toFixed(2);
    const row=(kind,label,value,tag)=>'<li class="'+kind+'"><span>'+label+(tag?' <em>'+tag+'</em>':'')+'</span><small>'+(price?(value>price?'+':'−')+Math.abs((value/price-1)*100).toFixed(1)+'%':'')+'</small><b>'+usd(value)+'</b></li>';
    const up=d.resistances.map((v,i)=>{const t=d.targets.indexOf(v);return row('is-up','مقاومة '+(i+1),v,t<0?'':'هدف '+(t+1));}).reverse();
    const down=d.supports.map((v,i)=>row('is-down','دعم '+(i+1),v,v===d.stop?'وقف':''));
    if(d.stop&&!d.supports.includes(d.stop))down.push(row('is-down','وقف الخسارة',d.stop,''));
    const none=text=>'<li class="is-none">'+text+'</li>';
    const note=mode==='early'?'يجري التحقق من الأهداف والوقف…'
      :mode==='held'?'الأهداف والوقف غير متوفرة: بيانات التقييم الفني غير مكتملة.'
      :!d.targets.length?'الأهداف غير متوفرة: لا توجد مقاومة مؤكدة فوق السعر.'
      :rr&&rr!=='—'?'العائد مقابل المخاطرة للهدف الأول: '+escHtml(rr):'';
    return '<section class="sas-levels" id="sasKeyLevels" aria-label="الدعوم والمقاومات والأهداف"><h3>الدعوم والمقاومات والأهداف</h3><ol>'+
      (up.length?up.join(''):none('لا توجد مقاومة مؤكدة فوق السعر'))+
      '<li class="is-price"><span>'+(d.closeOnly?'آخر إغلاق':'السعر الحالي')+'</span><b>'+(price?usd(price):'غير متوفر')+'</b></li>'+
      (down.length?down.join(''):none('لا يوجد دعم مؤكد تحت السعر'))+'</ol>'+
      (note?'<p>'+note+'</p>':'')+
      '<p>محسوبة من قمم وقيعان فعلية سابقة، وليست توصية شراء أو بيع.</p></section>';
  }

  function place(el,html){
    el.querySelector('#sasKeyLevels')?.remove();
    const hero=el.querySelector('.sas-terminal-hero');
    if(hero)hero.insertAdjacentHTML('afterend',html);
    else el.insertAdjacentHTML('afterbegin',html);
  }

  window.sasStockLevels={
    async early(el,symbol,signal){
      memory.delete(symbol);
      try{
        const levels=await api('/api/stocks/'+encodeURIComponent(symbol)+'/levels',{timeoutMs:28000,retries:0,signal});
        if(!levels?.available)return;
        memory.clear();memory.set(symbol,levels);
        if(signal?.aborted||!el.querySelector('.stock-analysis-loader'))return;
        place(el,card(read(null,null,levels),'early'));
      }catch(e){/* The full analysis still shows the levels when it arrives. */}
    },
    full(el,symbol,quote,tech,classification,rr){
      const held=Boolean(window.sasQualityFailure?.(classification,tech))||window.__sasQualityDataUnavailable===true;
      place(el,card(read(quote,tech,memory.get(symbol)),held?'held':'ready',rr)+(el.querySelector('.ins-actions')?'':window.sasInsightActions?.(symbol)||''));
    }
  };
})();
