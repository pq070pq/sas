/* Support, resistance and target ladder, plus buttons that open an AI assistant with a ready question.
   Every number comes from the server; nothing is estimated here. No API key is used or stored. */
(function(){
  'use strict';
  const num=v=>{const n=Number(v);return v!==null&&v!==''&&Number.isFinite(n)&&n>0?n:null;};
  const list=(...v)=>[...new Set(v.flat().map(num).filter(Boolean))];
  const usd=n=>'$'+money(n);
  const memory=new Map();
  let prompt='';

  function read(quote,tech,levels){
    const t=tech||{},l=levels||{};
    return {
      price:num(quote?.price)||num(t.price)||num(l.close),
      supports:list(t.support_levels||[],l.support_levels||[],t.support),
      resistances:list(t.resistance_levels||[],l.resistance_levels||[],t.resistance),
      targets:list(t.targets||[],t.target1),stop:num(t.exit)||num(t.stop)
    };
  }

  function question(symbol,d,ok){
    const names=(label,values)=>label+': '+(values.length?values.map(usd).join('، '):'غير متوفر');
    return ['حلّل سهم '+symbol+' في السوق الأمريكي بالعربية وباختصار.',
      d.price?'السعر: '+usd(d.price):'',
      names('الدعوم',d.supports),names('المقاومات',d.resistances),
      ok?names('الأهداف',d.targets):'',ok&&d.stop?'الوقف: '+usd(d.stop):'',
      'اشرح هذه المستويات وأهم المخاطر وآخر الأخبار مع مصادرها. استخدم أرقامي كما هي ولا تخترع أسعارًا أو أهدافًا أو نسب نجاح. إذا نقصت معلومة فقل: غير متوفر. لا تعطني توصية شراء أو بيع.'
    ].filter(Boolean).join('\n');
  }

  function card(symbol,d,mode,rr){
    const price=d.price,ok=mode==='ready';
    // A level the live price has already crossed is no longer support or resistance.
    d.supports=d.supports.filter(x=>!price||x<price).sort((a,b)=>b-a).slice(0,3);
    d.targets=ok?d.targets.filter(x=>!price||x>price).sort((a,b)=>a-b).slice(0,3):[];
    d.resistances=list(d.resistances,d.targets).filter(x=>!price||x>price).sort((a,b)=>a-b).slice(0,4);
    d.stop=ok&&d.stop&&(!price||d.stop<price)?d.stop:null;
    prompt=question(symbol,d,ok);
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
      '<li class="is-price"><span>'+(mode==='early'?'آخر إغلاق':'السعر الحالي')+'</span><b>'+(price?usd(price):'غير متوفر')+'</b></li>'+
      (down.length?down.join(''):none('لا يوجد دعم مؤكد تحت السعر'))+'</ol>'+
      (note?'<p>'+note+'</p>':'')+
      '<p>محسوبة من قمم وقيعان فعلية سابقة، وليست توصية شراء أو بيع.</p></section>';
  }

  function ask(){
    return '<section class="sas-ask" id="sasAskAi" aria-label="اسأل الذكاء الاصطناعي"><h3>اسأل الذكاء الاصطناعي</h3>'+
      '<p>يفتح خارج التطبيق بحسابك، والسؤال جاهز بأرقام السهم.</p><div>'+
      '<button type="button" data-ask="google">بحث Google الذكي</button><button type="button" data-ask="chatgpt">ChatGPT</button><button type="button" data-ask="gemini">Gemini</button></div>'+
      '<p class="sas-ask-status" role="status"></p><details><summary>عرض السؤال</summary><textarea readonly rows="8" dir="rtl" aria-label="نص السؤال"></textarea></details>'+
      '<p>قد يخطئ الذكاء الاصطناعي؛ راجع أرقامه مع المستويات أعلاه.</p></section>';
  }

  // Synchronous copy first: it still counts as part of the tap inside Telegram's web view.
  function copy(box){
    const area=box.querySelector('textarea'),details=box.querySelector('details'),open=details.open;
    details.open=true;area.focus({preventScroll:true});area.select();area.setSelectionRange(0,area.value.length);
    let done=false;try{done=document.execCommand('copy');}catch(e){}
    area.blur();details.open=open;
    if(done)return Promise.resolve(true);
    try{return navigator.clipboard.writeText(area.value).then(()=>true,()=>false);}catch(e){return Promise.resolve(false);}
  }
  function open(url){
    const app=window.Telegram?.WebApp;
    if(app?.initData&&app.openLink){try{app.openLink(url,{try_instant_view:false});return;}catch(e){}}
    window.open(url,'_blank','noopener,noreferrer');
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest?.('[data-ask]');if(!button)return;
    const box=button.closest('#sasAskAi'),status=box.querySelector('.sas-ask-status'),text=encodeURIComponent(box.querySelector('textarea').value);
    const kind=button.dataset.ask,copied=copy(box);
    if(kind==='gemini'){
      const ok=await copied;
      if(!ok){box.querySelector('details').open=true;status.textContent='تعذر النسخ تلقائيًا. انسخ السؤال من المربع، ثم افتح Gemini والصقه.';button.dataset.ask='gemini-open';button.textContent='فتح Gemini';return;}
      status.textContent='نُسخ السؤال. الصقه في Gemini ثم أرسله.';
      open('https://gemini.google.com/app');
    }else if(kind==='gemini-open')open('https://gemini.google.com/app');
    else{
      open(kind==='chatgpt'?'https://chatgpt.com/?q='+text:'https://www.google.com/search?udm=50&q='+text);
      status.textContent=await copied?'إذا لم يظهر السؤال مكتوبًا فالصقه، فقد نسخناه لك.':'إذا لم يظهر السؤال مكتوبًا فانسخه من «عرض السؤال».';
    }
  });

  function place(el,html,withAsk){
    el.querySelector('#sasKeyLevels')?.remove();el.querySelector('#sasAskAi')?.remove();
    const hero=el.querySelector('.sas-terminal-hero');
    if(hero)hero.insertAdjacentHTML('afterend',html+(withAsk?ask():''));
    else el.insertAdjacentHTML('afterbegin',html);
    const area=el.querySelector('#sasAskAi textarea');if(area)area.value=prompt;
  }

  window.sasStockLevels={
    async early(el,symbol,signal){
      memory.delete(symbol);
      try{
        const levels=await api('/api/stocks/'+encodeURIComponent(symbol)+'/levels',{timeoutMs:28000,retries:0,signal});
        if(!levels?.available)return;
        memory.clear();memory.set(symbol,levels);
        if(signal?.aborted||!el.querySelector('.stock-analysis-loader'))return;
        place(el,card(symbol,read(null,null,levels),'early'),false);
      }catch(e){/* The full analysis still shows the levels when it arrives. */}
    },
    full(el,symbol,quote,tech,classification,rr){
      const held=Boolean(window.sasQualityFailure?.(classification,tech))||window.__sasQualityDataUnavailable===true;
      place(el,card(symbol,read(quote,tech,memory.get(symbol)),held?'held':'ready',rr),true);
    }
  };
})();
