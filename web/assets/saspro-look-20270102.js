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
  // The banner belongs to the home tab; the top line takes over on the others.
  function view(){
    const page=$('terminalPage'),home=$('tab-dashboard');
    if(page&&home)page.dataset.view=home.classList.contains('active')?'home':'inner';
  }
  // The soft edge is a blurred copy of whichever banner is showing, uploads included.
  function edge(){
    const img=document.querySelector('.terminal-hero-banner>img');
    if(img?.currentSrc)img.parentElement.style.setProperty('--banner','url('+JSON.stringify(img.currentSrc)+')');
  }
  // Telegram's floating buttons only cover the page in full screen.
  function screen(){
    document.documentElement.dataset.tgFull=window.Telegram?.WebApp?.isFullscreen===false?'no':'yes';
  }
  function start(){
    const home=$('tab-dashboard'),img=document.querySelector('.terminal-hero-banner>img');
    if(home)new MutationObserver(view).observe(home,{attributes:true,attributeFilter:['class']});
    img?.addEventListener('load',edge);
    window.Telegram?.WebApp?.onEvent?.('fullscreenChanged',screen);
    view();edge();screen();
    $('sasToplineMarket')?.addEventListener('click',()=>{
      if(typeof switchTerminalTab==='function')switchTerminalTab('dashboard');
      $('sasOpenCountdown')?.scrollIntoView({block:'start'});
    });
    paint();setInterval(()=>{if(!document.hidden)paint();},1000);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
