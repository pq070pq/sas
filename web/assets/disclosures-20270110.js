/* Disclosures tab: answers about one company, each with its sentence and link in the SEC filing. Server values only. */
(function(){
  'use strict';
  const $=id=>document.getElementById(id);
  const MARK={good:'✓',bad:'!',warn:'•',neutral:'–'};
  const GROUPS=[['all','الكل'],['events','أحداث'],['offering','طروحات'],['financial','مالية'],['ownership','ملكية'],['other','أخرى']];
  let busy=null,current=null,group='all',shown=12;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined&&text!==null)n.textContent=text;return n;};
  // Links come from our server, but only SEC pages may open from here.
  const secLink=(url,text)=>{let ok=false;try{const u=new URL(url);ok=u.protocol==='https:'&&u.hostname==='www.sec.gov';}catch{}if(!ok)return null;const a=el('a','dcl-link',text);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;};
  const say=(title,text,retry)=>{const box=el('div','ins-empty');box.append(el('b','',title),el('p','',text));if(retry){const b=el('button','ins-retry','إعادة المحاولة');b.type='button';b.onclick=retry;box.append(b);}$('dclResult').replaceChildren(box);};

  function answer(item){
    const row=el('li','dcl-answer is-'+(MARK[item.tone]?item.tone:'neutral')),mark=el('i','dcl-mark',MARK[item.tone]||'–'),main=el('div');
    mark.setAttribute('aria-hidden','true');
    main.append(el('span','dcl-question',item.question),el('b','',item.answer));
    if(item.detail)main.append(el('p','',item.detail));
    if(item.meaning){const why=el('p','dcl-meaning');why.append(el('strong','','وش يعني؟ '),item.meaning);main.append(why);}
    const proof=item.evidence;
    if(proof?.url){
      const more=el('details'),link=secLink(proof.url,'افتح الملف الرسمي في SEC');
      more.append(el('summary','','الدليل: نموذج \u2066'+proof.form+'\u2069، '+proof.filed_text));
      if(proof.quote){const q=el('blockquote','',proof.quote);q.dir='ltr';q.lang='en';more.append(q);}
      if(link)more.append(link);
      main.append(more);
    }
    row.append(mark,main);return row;
  }
  function overall(o){
    const box=el('section','dcl-overall is-'+(['high','caution','clear'].includes(o.level)?o.level:'unknown'));
    box.append(el('b','',o.title),el('p','',o.summary));
    const list=(title,rows)=>{if(!rows?.length)return;const ul=el('ul');ul.append(...rows.map(x=>el('li','',x)));if(title)box.append(el('strong','',title));box.append(ul);};
    list('الأسباب',o.reasons);
    if(o.advice?.length){box.append(el('p','dcl-advice',o.advice[0]));list('',o.advice.slice(1));}
    return box;
  }
  function files(){
    const box=$('dclFiles');if(!box||!current)return;
    const rows=current.filings.filter(x=>group==='all'||x.group===group),list=el('ul','ins-rows');
    for(const x of rows.slice(0,shown)){
      const li=el('li'),a=el('div'),b=el('div'),link=secLink(x.url,'فتح');
      a.append(el('b','',x.label),el('small','',x.date));b.append(el('small','','نموذج \u2066'+x.form+'\u2069'));if(link)b.append(link);
      li.append(a,b);list.append(li);
    }
    box.replaceChildren(rows.length?list:el('p','ins-note','لا توجد ملفات من هذا النوع ضمن آخر '+current.filings.length+' ملف.'));
    if(rows.length>shown){const b=el('button','ins-retry dcl-more','عرض المزيد');b.type='button';b.onclick=()=>{shown+=20;files();};box.append(b);}
    document.querySelectorAll('[data-dcl-group]').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.dclGroup===group)));
  }
  async function insiders(symbol){
    const list=$('dclAnswers');
    try{
      const d=await api('/api/stocks/'+encodeURIComponent(symbol)+'/insiders',{timeoutMs:45000,retries:0});
      if(current?.symbol!==symbol||!d.available||!list.isConnected)return;
      const last=d.transactions.find(t=>t.kind!=='other');
      list.append(answer({question:'هل اشترى المطّلعون أو باعوا؟',
        answer:d.buys||d.sells?'عمليات الشراء: '+d.buys+'، وعمليات البيع: '+d.sells:'لم تظهر عمليات شراء أو بيع في السوق',
        detail:'خلال آخر '+d.days+' يومًا'+(d.complete?'.':'، وقد توجد ملفات أخرى لم تُقرأ.')+(last?' آخرها: '+last.label+' في '+last.date+'.':''),
        tone:d.buys&&!d.sells?'good':d.sells&&!d.buys?'warn':'neutral',evidence:last?{url:last.url,form:'4',filed_text:last.filed}:null}));
    }catch{/* The other answers stand on their own. */}
  }
  function render(d){
    current=d;group='all';shown=12;
    const head=el('header','dcl-head'),name=el('div');
    name.append(el('b','',d.name||d.symbol),el('small','','آخر ملف للشركة: '+(d.latest_filing||'غير متوفر')));
    const ticker=el('span','',d.symbol);ticker.dir='ltr';head.append(name,ticker);
    const list=el('ul','dcl-answers');list.id='dclAnswers';list.append(...d.answers.map(answer));
    const parts=[head];
    if(!d.complete)parts.push(el('p','ins-status','تعذرت قراءة بعض الملفات، فقد تكون بعض الأجوبة ناقصة. أعد البحث بعد قليل.'));
    const chips=el('div','dcl-groups');chips.setAttribute('role','group');chips.setAttribute('aria-label','نوع الملف');
    for(const [id,label] of GROUPS){if(id!=='all'&&!d.filings.some(x=>x.group===id))continue;const b=el('button','',label);b.type='button';b.dataset.dclGroup=id;b.onclick=()=>{group=id;shown=12;files();};chips.append(b);}
    const box=el('div');box.id='dclFiles';
    if(d.overall)parts.push(overall(d.overall));
    parts.push(list,el('h4','','ملفات الشركة'),chips,box,
      el('p','ins-note','المصدر: SEC EDGAR، السجل الرسمي لهيئة الأوراق المالية الأمريكية. قرأنا نص '+d.documents_read+' ملف حديث. «لم يظهر» تعني أنه غير موجود فيما قرأناه، ولا تؤكد عدم حدوثه. الخلاصة مستوى حذر مبني على الإفصاحات فقط، وليست توصية بيع أو شراء.'));
    $('dclResult').replaceChildren(...parts);files();void insiders(d.symbol);
  }
  async function search(query){
    query=String(query||'').trim();if(!query)return;
    busy?.abort();const mine=busy=new AbortController(),button=$('dclForm').querySelector('button');
    $('dclQuery').value=query;current=null;button.disabled=true;
    const wait=el('div','dcl-wait');wait.append(el('b','','نقرأ ملفات الشركة من SEC'),el('p','','قد تستغرق أول مرة نصف دقيقة، لأننا نفتح الملفات نفسها.'),el('i'));$('dclResult').replaceChildren(wait);
    try{
      const d=await api('/api/disclosures/company?q='+encodeURIComponent(query),{timeoutMs:55000,retries:0,signal:mine.signal});
      if(busy!==mine)return;
      if(d.symbol){render(d);return;}
      if(!d.choices?.length){say('لم نجد هذه الشركة','اكتب رمز السهم مثل AAPL، أو اسم الشركة بالإنجليزي.');return;}
      const list=el('ul','ins-rows');
      for(const c of d.choices){const li=el('li'),b=el('button','dcl-choice');b.type='button';b.append(el('b','',c.symbol),el('small','',c.name));b.onclick=()=>search(c.symbol);li.append(b);list.append(li);}
      $('dclResult').replaceChildren(el('h4','','اختر الشركة'),list);
    }catch(e){if(busy===mine)say('تعذر قراءة الملفات',e.status?e.message:'انتهت مهلة الاتصال. حاول مرة ثانية؛ الملفات التي قُرئت محفوظة.',()=>search(query));}
    finally{if(busy===mine){busy=null;button.disabled=false;}}
  }
  function start(){
    const form=$('dclForm');if(!form)return;
    form.addEventListener('submit',e=>{e.preventDefault();$('dclQuery').blur();void search($('dclQuery').value);});
    document.querySelectorAll('[data-dcl-example]').forEach(b=>b.addEventListener('click',()=>search(b.dataset.dclExample)));
  }
  window.sasDisclosures=symbol=>{switchTerminalTab('disclosures');void search(symbol);};
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
