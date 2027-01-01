/* Radar results, personal watchlist, insider trades and the weekly summary. Server values only. */
(function(){
  'use strict';
  const $=id=>document.getElementById(id);
  const VIEWS={performance:'سجل الأداء',watchlist:'متابعتي',insiders:'المطلعون',weekly:'ملخص الأسبوع',missed:'الفرص المرفوضة'};
  let view='performance',days=90,missedDays=14,request=0,insider='';
  const count=n=>Number(n||0).toLocaleString('en-US');
  const pct=v=>v===null||v===undefined?'—':'<bdi dir="ltr">'+(v>0?'+':'')+Number(v).toFixed(1)+'%</bdi>';
  const usd=v=>v===null||v===undefined?'غير متوفر':'<bdi dir="ltr">$'+Number(v).toLocaleString('en-US',{maximumFractionDigits:v<10?4:2})+'</bdi>';
  const date=v=>'<bdi dir="ltr">'+escHtml(v||'')+'</bdi>';
  const note=t=>'<p class="ins-note">'+t+'</p>';
  const empty=(title,text)=>'<div class="ins-empty"><b>'+title+'</b><p>'+text+'</p></div>';
  // The server refuses everyone else; this only keeps the entry out of sight.
  const owner=()=>typeof me!=='undefined'&&me?.admin_role==='owner';
  window.sasInsightsAccess=()=>document.querySelectorAll('[data-ins-owner]').forEach(b=>{b.hidden=!owner();});
  const body=()=>$('insightsBody');

  function summary(s){
    if(!s.published)return empty('لا توجد إشارات منشورة في هذه الفترة','تظهر النتائج هنا بعد نشر أول إشارة في القناة.');
    const share=n=>s.decided?(n/s.decided*100):0;
    return '<section class="ins-score"><div class="ins-pair">'+
      '<div class="is-up"><b>'+count(s.target)+'</b><span>حققت هدفًا</span></div>'+
      '<div class="is-down"><b>'+count(s.stop)+'</b><span>ضربت الوقف</span></div></div>'+
      (s.decided?'<div class="ins-bar" role="img" aria-label="حققت هدفًا '+count(s.target)+' وضربت الوقف '+count(s.stop)+'"><i style="width:'+share(s.target)+'%"></i><u style="width:'+share(s.stop)+'%"></u></div>'+
        '<p>حققت هدفًا واحدًا على الأقل: <b>'+Number(s.hit_rate).toFixed(1)+'%</b> من '+count(s.decided)+' إشارة محسومة.</p>':'<p>لا توجد إشارات محسومة بعد.</p>')+
      (s.decided&&s.small_sample?'<p class="ins-warn">العينة صغيرة، فلا تعتمد على النسبة.</p>':'')+
      '<dl><div><dt>منشورة</dt><dd>'+count(s.published)+'</dd></div><div><dt>مفتوحة</dt><dd>'+count(s.open)+'</dd></div>'+
      '<div><dt>انتهت دون نتيجة</dt><dd>'+count(s.no_result)+'</dd></div><div><dt>لم تُحسب</dt><dd>'+count(s.not_counted)+'</dd></div>'+
      '<div><dt>متوسط بُعد الهدف المحقق</dt><dd>'+pct(s.average_target_pct)+'</dd></div><div><dt>متوسط بُعد الوقف</dt><dd>'+pct(s.average_stop_pct)+'</dd></div></dl></section>';
  }
  function signals(rows){
    const text={stop:'ضرب الوقف',open:'ما زالت مفتوحة',no_result:'انتهت دون نتيجة',not_counted:'لم تُحسب لنقص البيانات'};
    return rows.length?'<ul class="ins-rows">'+rows.map(r=>{
      const state=r.group==='target'?'حقق الهدف '+r.target_number+(r.running?' وما زال مفتوحًا':''):text[r.group];
      const tone=r.group==='target'?'is-up':r.group==='stop'?'is-down':'';
      return '<li><div><b dir="ltr">'+escHtml(r.symbol)+'</b><small>'+date(r.session_date)+(r.entry?'، الدخول '+usd(r.entry):'')+'</small></div><div class="'+tone+'"><b>'+(r.level_pct===null?'':pct(r.level_pct))+'</b><small>'+state+'</small></div></li>';
    }).join('')+'</ul>':'';
  }

  async function performance(){
    const d=await api('/api/radar/performance?days='+days);
    return '<div class="ins-range" role="group" aria-label="الفترة">'+[30,90,180].map(n=>'<button type="button" data-ins-days="'+n+'" aria-pressed="'+(n===days)+'">'+n+' يومًا</button>').join('')+'</div>'+
      summary(d.summary)+signals(d.signals||[])+
      note('تشمل كل إشارة نُشرت في القناة، الرابحة والخاسرة. النسبة هي بُعد الهدف أو الوقف عن سعر الدخول، وليست ربحًا أو خسارة فعلية. يُفحص السعر دوريًا في الجلسة الرسمية، فقد تفوتنا حركة قصيرة. النتائج السابقة لا تضمن نتائج قادمة.');
  }
  async function weekly(){
    const d=await api('/api/radar/weekly');
    return '<h3>من '+date(d.from)+' إلى '+date(d.to)+'</h3>'+
      (d.moves.length?'<h4>أقوى ما اجتاز شروط الرادار</h4><ul class="ins-rows">'+d.moves.map(m=>'<li><div><b dir="ltr">'+escHtml(m.symbol)+'</b><small>'+date(m.session_date)+(m.price?'، '+usd(m.price):'')+'</small></div><div class="'+(m.change_pct>=0?'is-up':'is-down')+'"><b>'+pct(m.change_pct)+'</b><small>'+(m.rvol?'حجم نسبي <bdi dir="ltr">'+m.rvol.toFixed(1)+'×</bdi>':'')+'</small></div></li>').join('')+'</ul>':empty('لم يرصد الرادار أسهمًا في هذا الأسبوع','يظهر الملخص هنا بعد أسبوع فيه رصد.'))+
      rejected(d.rejected)+
      '<h4>نتائج الإشارات المنشورة</h4>'+summary(d.summary)+signals(d.signals||[])+
      note('الحركة هي المسجلة وقت الرصد. يُنشر الملخص في القناة كل سبت بعد الظهر.');
  }
  function rejectedRows(rows){
    return '<ul class="ins-rows">'+rows.map(r=>'<li><div><b dir="ltr">'+escHtml(r.symbol)+'</b><small>'+date(r.session_date)+(r.price?'، '+usd(r.price):'')+'</small></div><div><b>'+pct(r.change_pct)+'</b><small>'+escHtml(r.reason)+'</small></div></li>').join('')+'</ul>';
  }
  const rejectedNote='ليست توصية. ظهرت بين الأسهم الصاعدة ولم يعتمدها الرادار، والسعر هو المسجل وقتها.';
  function rejected(rows){
    return Array.isArray(rows)&&rows.length?'<h4>صعدت بقوة ولم تجتز الشروط</h4>'+rejectedRows(rows)+note(rejectedNote):'';
  }
  window.sasRejectedToday=day=>{
    const rows=day?.rejected;
    return Array.isArray(rows)&&rows.length?'<details class="ins-rejected"><summary>صعدت بقوة ولم تجتز الشروط <b>'+count(rows.length)+'</b></summary>'+rejectedRows(rows)+note(rejectedNote)+'</details>':'';
  };
  async function missed(){
    const d=await api('/api/radar/rejections?days='+missedDays),t=d.total;
    const range='<div class="ins-range" role="group" aria-label="الفترة">'+[7,14,30].map(n=>'<button type="button" data-ins-missed="'+n+'" aria-pressed="'+(n===missedDays)+'">'+(n===7?'7 أيام':n+' يومًا')+'</button>').join('')+'</div>';
    const how=note('«صعدت أولًا» تعني أن السعر ارتفع '+d.up_pct+'% قبل أن ينزل '+Math.abs(d.down_pct)+'%، بدءًا من وقت الرفض حتى إغلاق الجلسة. السهم الواحد قد يُرفض لأكثر من سبب. هذه الصفحة تظهر لك فقط، ولا تغيّر عمل الرادار.');
    if(!t.rejected)return range+empty('لم يبدأ القياس بعد','تظهر الأسهم المرفوضة بعد أول جلسة تداول، وتُقاس حركتها بعد الإغلاق.')+how;
    const row=(label,value)=>'<div><dt>'+label+'</dt><dd>'+count(value)+'</dd></div>';
    return range+'<section class="ins-score"><div class="ins-pair"><div class="is-up"><b>'+count(t.up)+'</b><span>صعدت أولًا بعد رفضها</span></div><div class="is-down"><b>'+count(t.down)+'</b><span>هبطت أولًا بعد رفضها</span></div></div>'+
      (d.small_sample?'<p class="ins-warn">العينة صغيرة، فلا تغيّر الشروط بناءً عليها الآن.</p>':'')+
      '<dl>'+row('مرفوضة',t.rejected)+row('لم تتحرك بوضوح',t.flat)+row('بانتظار القياس',t.waiting)+row('تعذر قياسها',t.unavailable)+'</dl></section>'+
      '<h4>أي شرط يضيّع الفرص؟</h4><ul class="ins-rows">'+d.reasons.map(r=>'<li><div><b>'+escHtml(r.label)+'</b><small>رفض '+count(r.rejected)+' وقيس منها '+count(r.measured)+(r.only?'، وكان السبب الوحيد في '+count(r.only):'')+'</small></div><div><small class="is-up"><b>'+count(r.up)+'</b> صعدت</small><small class="is-down"><b>'+count(r.down)+'</b> هبطت</small></div></li>').join('')+'</ul>'+
      (d.missed.length?'<h4>أكبر الفرص الضائعة</h4><ul class="ins-rows">'+d.missed.map(m=>'<li><div><b dir="ltr">'+escHtml(m.symbol)+'</b><small>'+date(m.session_date)+'، '+usd(m.ref_price)+'</small><small>'+m.reasons.map(escHtml).join('، ')+'</small></div><div class="is-up"><b>'+pct(m.high_pct)+'</b><small>عند الإغلاق '+pct(m.end_pct)+'</small></div></li>').join('')+'</ul>':'')+how;
  }
  async function watchlist(){
    const d=await api('/api/watchlist');
    const field=(i,name,label,sent)=>'<label><span>'+label+(sent?' <em>أُرسل</em>':'')+'</span><input type="number" inputmode="decimal" min="0" step="any" dir="ltr" data-ins-level="'+name+'" value="'+(i[name]??'')+'" placeholder="بدون تنبيه"></label>';
    return '<form class="ins-form" data-ins-add><input name="symbol" maxlength="10" autocomplete="off" autocapitalize="characters" dir="ltr" placeholder="NVDA" aria-label="رمز السهم"><button type="submit">إضافة</button></form>'+
      '<p class="ins-status" role="status" id="insStatus">'+(d.bot_blocked?'لم تصلك التنبيهات لأن محادثة البوت مغلقة. افتح البوت في تيليجرام واضغط Start.':'')+'</p>'+
      (d.items.length?d.items.map(i=>'<form class="ins-watch" data-ins-save="'+escHtml(i.symbol)+'"><header><b dir="ltr">'+escHtml(i.symbol)+'</b><button type="button" data-ins-analyze="'+escHtml(i.symbol)+'">تحليل</button><button type="button" data-ins-delete="'+escHtml(i.symbol)+'">حذف</button></header><div>'+
        field(i,'alert_above','نبهني إذا ارتفع إلى',i.above_sent)+field(i,'alert_below','نبهني إذا نزل إلى',i.below_sent)+'</div><button type="submit">حفظ التنبيهات</button></form>').join(''):empty('لم تضف أسهمًا بعد','اكتب رمز السهم واضغط إضافة. نقترح لك أقرب مقاومة ودعم، وتقدر تغيّرهما.'))+
      note('يصلك التنبيه من بوت SAS PRO. السعر يُفحص في الجلسة الرسمية فقط، وقد يتأخر التنبيه دقائق. كل مستوى يُرسل مرة واحدة حتى تحفظه من جديد. ويصلك كل إفصاح رسمي جديد للسهم. الحد '+count(d.limit)+' سهمًا.');
  }
  async function insiders(){
    const form='<form class="ins-form" data-ins-insider><input name="symbol" maxlength="10" autocomplete="off" autocapitalize="characters" dir="ltr" placeholder="NVDA" aria-label="رمز السهم" value="'+escHtml(insider)+'"><button type="submit">عرض</button></form>';
    const info=note('المصدر: نموذج 4 لدى SEC. «خطة مسبقة» تعني أن الصفقة مجدولة من قبل، فدلالتها أضعف. بيع المطلعين قد يكون لأسباب شخصية، وليس توصية.');
    if(!insider)return form+empty('من يشتري ويبيع داخل الشركة؟','اكتب رمز السهم لعرض صفقات المديرين وكبار الملاك خلال آخر 180 يومًا.')+info;
    const d=await api('/api/stocks/'+encodeURIComponent(insider)+'/insiders',{timeoutMs:45000,retries:0});
    if(!d.available)return form+empty('لا تتوفر بيانات لهذا الرمز','قد يكون الرمز غير مسجل لدى SEC أو أن الخدمة لم تستجب. تحقق من الرمز أو أعد المحاولة بعد دقائق.')+info;
    const box=(tone,n,value,label)=>'<div class="'+tone+'"><b>'+count(n)+'</b><span>'+label+(n&&value!==null?'<br>'+usd(value):'')+'</span></div>';
    return form+'<section class="ins-score"><div class="ins-pair">'+box('is-up',d.buys,d.buy_value,'شراء من السوق')+box('is-down',d.sells,d.sell_value,'بيع في السوق')+'</div>'+
      (d.complete?'':'<p class="ins-warn">هذه أحدث النماذج فقط، فالمجموع غير كامل.</p>')+'</section>'+
      (d.transactions.length?'<ul class="ins-rows">'+d.transactions.map(t=>{const url=safeNewsUrl(t.url);return '<li><div><b><bdi>'+escHtml(t.name)+'</bdi></b><small><bdi>'+escHtml(t.role)+'</bdi></small><small>'+date(t.date)+(url?'، <a href="'+escHtml(url)+'" target="_blank" rel="noopener noreferrer">المصدر</a>':'')+'</small></div><div class="'+(t.kind==='buy'?'is-up':t.kind==='sell'?'is-down':'')+'"><b>'+escHtml(t.label)+'</b><small>'+count(t.shares)+' سهم'+(t.price?' بسعر '+usd(t.price):'')+'</small>'+(t.planned?'<small>خطة مسبقة</small>':'')+'</div></li>';}).join('')+'</ul>':empty('لا توجد صفقات معلنة','لم تُقدَّم نماذج 4 لهذا السهم خلال آخر 180 يومًا.'))+info;
  }
  const loaders={performance,watchlist,insiders,weekly,missed};

  async function load(){
    const id=++request,el=body();if(!el)return;
    document.querySelectorAll('[data-ins-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.insView===view)));
    el.setAttribute('aria-busy','true');el.innerHTML='<div class="ins-empty"><p>جارٍ التحميل…</p></div>';
    try{const html=await loaders[view]();if(id===request)el.innerHTML=html;}
    catch(e){if(id===request)el.innerHTML=empty('تعذر التحميل',escHtml(e?.message||'تحقق من الاتصال.'))+'<button type="button" class="ins-retry" data-ins-retry>إعادة المحاولة</button>';}
    finally{if(id===request)el.removeAttribute('aria-busy');}
  }
  function open(next,symbol){
    if(!VIEWS[next]||(next==='missed'&&!owner()))return;
    view=next;if(symbol!==undefined)insider=symbol;
    switchTerminalTab('insights');load();
    window.scrollTo({top:0});
  }
  const clean=v=>String(v||'').trim().toUpperCase().replace(/[^A-Z0-9.\-]/g,'');
  async function act(button,path,options,done){
    if(button)button.disabled=true;
    const say=t=>{const s=$('insStatus');if(s)s.textContent=t;};
    try{const r=await api(path,{timeoutMs:30000,retries:0,...options});if(view==='watchlist'){await load();}say(typeof done==='function'?done(r):done);return r;}
    catch(e){say(e?.message||'تعذر الحفظ. أعد المحاولة.');throw e;}
    finally{if(button)button.disabled=false;}
  }
  const json=data=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const addPath=s=>'/api/watchlist/'+encodeURIComponent(s);

  document.addEventListener('submit',e=>{
    const f=e.target;
    if(f.matches('[data-ins-add]')){e.preventDefault();const s=clean(f.symbol.value);if(s)act(f.querySelector('button'),addPath(s),json({}),r=>r.created?'أُضيف '+s+'.'+(r.alert_above||r.alert_below?' راجع المستويات المقترحة.':' لم نجد دعمًا أو مقاومة مؤكدة، فاكتب المستوى الذي تريده.'):s+' موجود في قائمتك.').catch(()=>{});}
    else if(f.matches('[data-ins-insider]')){e.preventDefault();insider=clean(f.symbol.value);load();}
    else if(f.matches('[data-ins-save]')){
      e.preventDefault();const data={};
      f.querySelectorAll('[data-ins-level]').forEach(i=>{data[i.dataset.insLevel]=i.value===''?null:Number(i.value);});
      act(f.querySelector('[type=submit]'),addPath(f.dataset.insSave),json(data),'حُفظت تنبيهات '+f.dataset.insSave+'.').catch(()=>{});
    }
  });
  document.addEventListener('click',e=>{
    const t=e.target.closest?.('[data-ins-open],[data-ins-view],[data-ins-missed],[data-ins-days],[data-ins-retry],[data-ins-delete],[data-ins-analyze],[data-ins-follow],[data-ins-who]');if(!t)return;
    const d=t.dataset;
    if(d.insOpen)open(d.insOpen);
    else if(d.insView){view=d.insView;load();}
    else if(d.insDays){days=Number(d.insDays);load();}
    else if(d.insMissed){missedDays=Number(d.insMissed);load();}
    else if('insRetry' in d)load();
    else if(d.insDelete)act(t,addPath(d.insDelete),{method:'DELETE'},'حُذف '+d.insDelete+' من قائمتك.').catch(()=>{});
    else if(d.insAnalyze){$('symbolSearch').value=d.insAnalyze;switchTerminalTab('search');analyzeSymbol();}
    else if(d.insWho)open('insiders',d.insWho);
    else if(d.insFollow)act(t,addPath(d.insFollow),json({}),'').then(()=>{t.textContent='في قائمة متابعتك';}).catch(err=>{t.textContent=err?.message||'تعذرت الإضافة';});
  });
  window.sasInsightActions=symbol=>'<div class="ins-actions"><button type="button" data-ins-follow="'+escHtml(symbol)+'">تابع السهم</button><button type="button" data-ins-who="'+escHtml(symbol)+'">صفقات المطلعين</button></div>';
})();
