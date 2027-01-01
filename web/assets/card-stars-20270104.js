/* An arrow circles each market indicator in the colour of its day; other cards get a star.
   The star travels round card edges. One or two at a time, only on cards in view,
   and never while the app is hidden or the person prefers reduced motion. */
(function(){
  'use strict';
  const CARDS='.sas-news-card,.sas-countdown-card,.sas-action-card,.sas-ur-card,.sas-levels,.sas-terminal-metric,.sas-quality-panel,.sas-terminal-hero,#sasRadarCommandCenter,.account-action-card,.perp-mover-card';
  const calm=window.matchMedia('(prefers-reduced-motion: reduce)');
  if(!window.CSS?.supports?.('offset-path','path("M0 0H1")')||!Element.prototype.animate)return;
  const visible=new Set(),running=new Map();
  let turn=0;
  const seen=new IntersectionObserver(entries=>entries.forEach(e=>{if(e.isIntersecting)visible.add(e.target);else visible.delete(e.target);}),{threshold:.55});
  const watched=new WeakSet();

  function outline(w,h,r){
    // Kept a few pixels inside, because most cards clip whatever crosses their edge.
    const g=6,x=w-g,y=h-g;r=Math.max(2,Math.min(r-g/2,(x-g)/2,(y-g)/2));
    return `path("M${g+r} ${g}H${x-r}A${r} ${r} 0 0 1 ${x} ${g+r}V${y-r}A${r} ${r} 0 0 1 ${x-r} ${y}H${g+r}A${r} ${r} 0 0 1 ${g} ${y-r}V${g+r}A${r} ${r} 0 0 1 ${g+r} ${g}Z")`;
  }
  function run(card,fast){
    if(calm.matches||document.hidden||!card.isConnected)return;
    const old=running.get(card);if(old){if(!fast)return;old();}
    const w=card.clientWidth,h=card.clientHeight;if(w<60||h<40)return;
    const style=getComputedStyle(card);
    if(style.position==='static')card.classList.add('sas-star-card');
    const box=document.createElement('span');box.className='sas-star';box.setAttribute('aria-hidden','true');
    const path=outline(w,h,parseFloat(style.borderTopLeftRadius)||0),time=Math.max(fast?1300:3600,(w+h)*(fast?2:5.5));
    const parts=16,moves=[],gap=4*time/(2*(w+h));
    for(let n=0;n<parts;n++){
      const dot=document.createElement('i'),fade=n?.75*(1-n/parts):1;
      dot.style.offsetPath=path;dot.style.opacity='0';box.appendChild(dot);
      moves.push(dot.animate([{offsetDistance:'0%',opacity:0},{opacity:fade,offset:.08},{opacity:fade,offset:.9},{offsetDistance:'100%',opacity:0}],{duration:time,delay:n*gap,easing:fast?'cubic-bezier(.3,.1,.3,1)':'linear'}));
      if(n)dot.style.transform='scale('+(1-n/(parts*1.3)).toFixed(2)+')';
    }
    card.appendChild(box);
    const end=()=>{moves.forEach(m=>m.cancel());box.remove();if(running.get(card)===end)running.delete(card);};
    running.set(card,end);
    moves[parts-1].finished.then(end,()=>{});
  }
  // Rising: green and clockwise. Falling: red and the other way. No change value: no arrow.
  const orbits=new WeakMap();
  const near=new IntersectionObserver(entries=>entries.forEach(e=>e.isIntersecting?orbit(e.target):stop(e.target)),{threshold:.05});
  function stop(card){orbits.get(card)?.remove();orbits.delete(card);}
  function orbit(card){
    const art=card.querySelector('.sas-index-candles'),up=art?.classList.contains('up'),w=card.clientWidth,h=card.clientHeight;
    if(orbits.has(card)||calm.matches||w<60||h<40||!(up||art?.classList.contains('down')))return;
    const box=document.createElement('span');box.className='sas-orbit '+(up?'up':'down');box.setAttribute('aria-hidden','true');
    const path=outline(w,h,parseFloat(getComputedStyle(card).borderTopLeftRadius)||0),time=5200;
    for(let n=0;n<9;n++){
      const part=document.createElement('i');part.style.offsetPath=path;
      if(n){part.style.opacity=(.8*(1-n/9)).toFixed(2);part.style.transform='scale('+(1-n/12).toFixed(2)+')';}
      box.append(part);
      const ends=[{offsetDistance:'0%'},{offsetDistance:'100%'}],move=part.animate(up?ends:ends.reverse(),{duration:time,iterations:Infinity});
      // One shared clock, so a price refresh does not send the arrow back to the start.
      move.currentTime=performance.now()%time+time-(n?n*62+40:0);
    }
    card.append(box);orbits.set(card,box);
  }
  function watchOrbits(){document.querySelectorAll('.sas-index-card').forEach(card=>{if(!watched.has(card)){watched.add(card);near.observe(card);}});}
  const strip=document.getElementById('sasMarketIndicesTrack');
  if(strip)new MutationObserver(watchOrbits).observe(strip,{childList:true});
  function tick(){
    watchOrbits();
    document.querySelectorAll(CARDS).forEach(card=>{if(!watched.has(card)){watched.add(card);seen.observe(card);}});
    for(const card of visible)if(!card.isConnected){visible.delete(card);running.delete(card);}
    if(document.hidden||calm.matches||running.size>=2)return;
    const free=[...visible].filter(card=>!running.has(card)&&card.getClientRects().length);
    if(free.length)run(free[turn++%free.length],false);
  }
  document.addEventListener('pointerdown',event=>{const card=event.target.closest?.(CARDS);if(card)run(card,true);},{passive:true});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)[...running.values()].forEach(end=>end());});
  setInterval(tick,1600);
})();
