/* Top line: mirrors the market state already computed by the session panel. No requests. */
(function(){
  'use strict';
  const $=id=>document.getElementById(id);
  function paint(){
    const panel=$('sasOpenCountdown'),line=$('sasToplineMarket');if(!panel||!line)return;
    const state=panel.dataset.marketState||'closed';
    line.dataset.state=state;
    $('sasToplineState').textContent=$('sasCountdownStateTitle')?.textContent||'';
    const left=[...($('sasRegularCountdown')?.children||[])].map(x=>x.textContent).join(' و ');
    $('sasToplineNext').textContent=state==='open'?'الجلسة الرسمية جارية':left?'الافتتاح بعد '+left:'';
  }
  function start(){
    $('sasToplineMarket')?.addEventListener('click',()=>{
      if(typeof switchTerminalTab==='function')switchTerminalTab('dashboard');
      $('sasOpenCountdown')?.scrollIntoView({block:'start'});
    });
    paint();setInterval(()=>{if(!document.hidden)paint();},1000);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
