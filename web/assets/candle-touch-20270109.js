/* Touching an indicator card sends a wave through its candles, launches the arrow and lights the card.
   Presentation only: no number on the card is changed. Off for reduced motion. */
(function(){
  'use strict';
  const calm=matchMedia('(prefers-reduced-motion:reduce)'),SPRING='cubic-bezier(.3,1.6,.5,1)';
  let resume=0;
  const mood=card=>{const c=card.querySelector('.sas-index-candles');return !c?0:c.classList.contains('up')?-1:c.classList.contains('down')?1:0;};
  const candles=card=>[...card.querySelectorAll('.sas-index-candles svg>g:not(.sas-candle-arrow)')];
  // The second copy of the strip is inert, so the card is found by position, not by event target.
  const cardAt=(track,x,y)=>[...track.querySelectorAll('.sas-index-card')].find(c=>{const b=c.getBoundingClientRect();return x>=b.left&&x<=b.right&&y>=b.top&&y<=b.bottom;});

  function hold(track){
    const lane=track.querySelector('.sas-index-lane')?.getAnimations?.()[0];if(!lane)return;
    lane.pause();clearTimeout(resume);
    resume=setTimeout(()=>{if(lane.playState==='paused')lane.play();},2600);
  }
  function sparks(card,way){
    const box=document.createElement('i');box.className='sas-candle-sparks';
    const art=card.querySelector('.sas-index-candles');art.append(box);
    for(let i=0;i<14;i++){
      const s=document.createElement('b'),far=34+Math.random()*58,side=(Math.random()-.5)*46;box.append(s);
      s.animate([{transform:'translate(0,0) scale(1)',opacity:1},{transform:`translate(${way?side:14+far*.5}px,${way?way*far:side*.5}px) scale(.2)`,opacity:0}],{duration:620+Math.random()*420,delay:150+Math.random()*130,easing:'cubic-bezier(.15,.7,.4,1)',fill:'both'});
    }
    setTimeout(()=>box.remove(),1400);
  }
  function play(card,x){
    const way=mood(card),list=candles(card),b=card.getBoundingClientRect(),lean=((x-b.left)/b.width-.5)*2;
    card.animate([{transform:'perspective(520px) rotateY(0) scale(1)'},{transform:`perspective(520px) rotateY(${lean*13}deg) scale(.965)`,offset:.22},{transform:'perspective(520px) rotateY(0) scale(1)'}],{duration:620,easing:'ease-out'});
    for(const g of list){
      const c=g.getBoundingClientRect(),away=Math.abs(c.left+c.width/2-x);
      g.style.transformBox='fill-box';g.style.transformOrigin='center';
      g.animate([{transform:'none',filter:'brightness(1)'},{transform:`translateY(${(way||-1)*9}px) scaleY(1.55)`,filter:'brightness(1.7)',offset:.35},{transform:'none',filter:'brightness(1)'}],{duration:640,delay:away*3.2,easing:SPRING});
    }
    const arrow=card.querySelector('.sas-candle-arrow path');
    arrow?.animate([{transform:'none',opacity:1},{transform:way?`translateY(${way*-7}px)`:'translateX(-6px)',opacity:1,offset:.2},{transform:way?`translateY(${way*46}px)`:'translateX(34px)',opacity:0,offset:.52},{transform:way?`translateY(${way*-34}px)`:'translateX(-20px)',opacity:0,offset:.53},{transform:'none',opacity:1}],{duration:1150,easing:'ease-in-out'});
    const light=document.createElement('i');light.className='sas-card-light';light.style.setProperty('--touch-x',(x-b.left)+'px');card.append(light);
    light.animate([{opacity:0},{opacity:1,offset:.25},{opacity:0}],{duration:1100,easing:'ease-out',fill:'both'});setTimeout(()=>light.remove(),1200);
    sparks(card,way);
    const circling=[...card.querySelectorAll('.sas-orbit i')].flatMap(x=>x.getAnimations());
    circling.forEach(a=>{a.playbackRate=4;});setTimeout(()=>circling.forEach(a=>{a.playbackRate=1;}),1300);
    try{window.Telegram?.WebApp?.HapticFeedback?.impactOccurred('light');}catch{}
  }
  // First time the strip is seen, each chart builds itself candle by candle.
  function build(track){
    for(const card of track.querySelectorAll('.sas-index-card'))candles(card).forEach((g,i)=>{
      g.style.transformBox='fill-box';g.style.transformOrigin='center';
      g.animate([{transform:'scaleY(0)',opacity:0},{transform:'none',opacity:g.classList.contains('is-against')?.45:1}],{duration:420,delay:i*85,easing:SPRING,fill:'backwards'});
    });
  }
  function start(){
    const track=document.getElementById('sasMarketIndicesTrack');if(!track)return;
    let down=null,shown=false;
    track.addEventListener('pointerdown',e=>{down={x:e.clientX,y:e.clientY};});
    track.addEventListener('pointercancel',()=>{down=null;});
    track.addEventListener('pointerup',e=>{
      const from=down;down=null;
      if(!from||calm.matches||Math.hypot(e.clientX-from.x,e.clientY-from.y)>10)return;
      const card=cardAt(track,e.clientX,e.clientY);if(card){hold(track);play(card,e.clientX);}
    });
    track.addEventListener('keydown',e=>{
      const card=(e.key==='Enter'||e.key===' ')&&e.target.closest?.('.sas-index-card');
      if(card&&!calm.matches){const b=card.getBoundingClientRect();hold(track);play(card,b.left+b.width/2);}
    });
    let seen=false;
    const first=()=>{if(shown||!seen||calm.matches||!track.querySelector('.sas-index-candles'))return;shown=true;build(track);};
    new IntersectionObserver(r=>{seen=r[r.length-1].isIntersecting;first();},{threshold:.4}).observe(track);
    new MutationObserver(first).observe(track,{childList:true});
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
