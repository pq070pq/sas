/* Brings the home banner to life: the flag waves, the jets fly past and a light runs over the SAS letters.
   The layers were cut from this exact picture, so nothing runs over any other banner.
   Paused when out of sight; the still picture remains for reduced motion. */
(function(){
  'use strict';
  const SOURCE='saspro-home-banner-20270101',BASE='/assets/banner-',VERSION='-20270107.webp?v=1',WIDTH=1600;
  const PLATE=[40,20,760,350],FLAG=[71,63,368,284],SAS=[1088,336,404,216],JETS_AT=[430,30];
  const JETS=[[589,35,41,25],[549,46,42,26],[629,47,41,25],[507,61,41,25],[668,63,42,25],[473,78,38,24],[706,82,41,25],[447,92,37,23],[740,99,40,23],[546,105,41,24],[618,107,39,24],[582,124,41,24]];
  const SMOKE=['255,255,255','150,235,190','255,255,255','255,214,130','255,255,255','255,170,160','140,235,220','255,255,255','190,225,255','255,214,130','255,255,255','150,235,190'];
  const GLINTS=[[1097,523,.05],[1212,428,.3],[1290,415,.48],[1417,340,.74],[1478,428,.93]];
  const CYCLE=10500,FLIGHT=9000,SHINE=1500,SHINES=[3300,8900],FRAME=1000/32,DIR=[.85,-.53];
  const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
  const load=name=>new Promise((ok,no)=>{const i=new Image();i.onload=()=>ok(i);i.onerror=no;i.src=BASE+name+VERSION;});

  async function start(){
    const hero=document.querySelector('.terminal-hero-banner'),img=hero?.querySelector('img');
    if(!hero||!img||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
    const ours=()=>(img.currentSrc||img.src).includes(SOURCE);
    if(!ours())return;
    let plate,flag,jets,sas;
    try{[plate,flag,jets,sas]=await Promise.all(['plate','flag','jets','sas'].map(load));}catch{return;}
    const canvas=document.createElement('canvas');canvas.className='sas-banner-alive';canvas.setAttribute('aria-hidden','true');
    const g=canvas.getContext('2d'),cloth=document.createElement('canvas'),cg=cloth.getContext('2d'),light=document.createElement('canvas'),lg=light.getContext('2d');
    if(!g||!cg||!lg)return;
    hero.append(canvas);
    let k=0,visible=false,raf=0,last=0,clock=0;

    function fit(){
      const a=hero.getBoundingClientRect(),b=img.getBoundingClientRect();if(!b.width)return;
      const d=Math.min(2,devicePixelRatio||1);k=Math.min(1,b.width*d/WIDTH);
      Object.assign(canvas.style,{left:b.left-a.left+'px',top:b.top-a.top+'px',width:b.width+'px',height:b.height+'px'});
      canvas.width=Math.round(WIDTH*k);canvas.height=Math.round(WIDTH*k*b.height/b.width);
      cloth.width=Math.ceil((FLAG[2]+24)*k);cloth.height=Math.ceil((FLAG[3]+44)*k);
      light.width=Math.ceil(SAS[2]*k);light.height=Math.ceil(SAS[3]*k);
    }

    // The cloth is fixed at the pole; waves grow towards the free edge and shade with their slope.
    function wave(t){
      // Whole device pixels per strip, so no seams show between them.
      const W=Math.round(FLAG[2]*k),H=FLAG[3]*k,step=2,shade=cg.createLinearGradient(0,0,W,0);
      cg.globalCompositeOperation='source-over';cg.clearRect(0,0,cloth.width,cloth.height);
      for(let x=0;x<W;x+=step){
        const u=x/W,a=u*6.6-t*.0042,b=u*11.5-t*.0063+1.1,grow=Math.pow(u,1.15),w=Math.min(step,W-x);
        cg.drawImage(flag,x/W*FLAG[2],0,w/W*FLAG[2],FLAG[3],x,(22+grow*(10*Math.sin(a)+3.2*Math.sin(b)))*k,w,H);
      }
      for(let q=0;q<=40;q++){
        const u=q/40,slope=Math.cos(u*6.6-t*.0042)*.75+Math.cos(u*11.5-t*.0063+1.1)*.25,power=clamp(u*3,0,1);
        shade.addColorStop(u,slope>0?'rgba(190,255,190,'+.15*slope*power+')':'rgba(0,18,4,'+.34*-slope*power+')');
      }
      cg.globalCompositeOperation='source-atop';cg.fillStyle=shade;cg.fillRect(0,0,W,cloth.height);
      g.drawImage(cloth,FLAG[0]*k,(FLAG[1]-22)*k);
    }

    function fly(t){
      if(t>FLIGHT)return;
      const p=t/FLIGHT,far=-330+620*(p+.045*Math.sin(p*6.283)),seen=clamp(p/.1,0,1)*clamp((1-p)/.08,0,1);
      g.save();g.scale(k,k);
      // Only the open sky: not the towers, not the man, not across the picture's dividing line.
      g.beginPath();g.moveTo(66,0);g.lineTo(845,0);g.lineTo(735,305);g.lineTo(66,305);g.closePath();g.clip();
      JETS.forEach((j,i)=>{
        const bob=Math.sin(t/620+i*1.7)*2.2,x=j[0]+j[2]/2+DIR[0]*far+bob*.5,y=j[1]+j[3]/2+DIR[1]*far+bob;
        const long=150+12*Math.sin(t/300+i),ex=x-DIR[0]*long,ey=y-DIR[1]*long,nx=-DIR[1],ny=DIR[0];
        const s=g.createLinearGradient(x,y,ex,ey),c=SMOKE[i];
        s.addColorStop(0,'rgba('+c+',0)');s.addColorStop(.1,'rgba('+c+','+.8*seen+')');s.addColorStop(.55,'rgba('+c+','+.34*seen+')');s.addColorStop(1,'rgba('+c+',0)');
        g.fillStyle=s;g.beginPath();g.moveTo(x-nx,y-ny);g.lineTo(x+nx,y+ny);
        for(let q=1;q<=6;q++){const f=q/6,r=1.2+f*6+Math.sin(t/170-q*1.9+i)*1.1*f;g.lineTo(x-DIR[0]*long*f+nx*r,y-DIR[1]*long*f+ny*r);}
        for(let q=6;q>=1;q--){const f=q/6,r=1.2+f*6+Math.sin(t/190-q*1.6+i*2)*1.1*f;g.lineTo(x-DIR[0]*long*f-nx*r,y-DIR[1]*long*f-ny*r);}
        g.closePath();g.fill();
        g.save();g.globalAlpha=seen;g.translate(x,y);g.rotate(.2+Math.sin(t/900+i)*.03);g.scale(1.12,1.12);
        g.drawImage(jets,j[0]-JETS_AT[0],j[1]-JETS_AT[1],j[2],j[3],-j[2]/2,-j[3]/2,j[2],j[3]);g.restore();
      });
      g.restore();
    }

    function glint(x,y,r,alpha){
      g.save();g.translate(x,y);g.fillStyle='rgba(255,255,255,'+alpha+')';g.shadowColor='rgba(110,225,255,.9)';g.shadowBlur=r*k;g.beginPath();
      for(let i=0;i<8;i++){const q=i%2?r*.11:i%4?r*.6:r,a=i*Math.PI/4;g[i?'lineTo':'moveTo'](Math.cos(a)*q,Math.sin(a)*q);}
      g.closePath();g.fill();g.restore();
    }
    function shine(t){
      const at=SHINES.find(s=>t>=s&&t<s+SHINE);if(at===undefined)return;
      const p=(t-at)/SHINE,w=light.width,h=light.height,x=(-.25+1.5*p)*w,band=w*.16;
      lg.globalCompositeOperation='source-over';lg.clearRect(0,0,w,h);
      const s=lg.createLinearGradient(x-band,0,x+band,h*.45);
      s.addColorStop(0,'rgba(120,225,255,0)');s.addColorStop(.35,'rgba(120,225,255,.6)');s.addColorStop(.5,'rgba(255,255,255,1)');s.addColorStop(.65,'rgba(120,225,255,.6)');s.addColorStop(1,'rgba(120,225,255,0)');
      lg.fillStyle=s;lg.fillRect(0,0,w,h);lg.globalCompositeOperation='destination-in';lg.drawImage(sas,0,0,w,h);
      g.save();g.globalCompositeOperation='lighter';g.shadowColor='rgba(90,215,255,1)';g.shadowBlur=22*k;
      g.drawImage(light,SAS[0]*k,SAS[1]*k);g.restore();
      g.save();g.globalCompositeOperation='lighter';g.scale(k,k);
      for(const [gx,gy,when] of GLINTS){const d=Math.abs(-.25+1.5*p-when);if(d<.24){const f=1-d/.24;glint(gx,gy,34*f,f);}}
      g.restore();
    }

    function draw(t){
      g.clearRect(0,0,canvas.width,canvas.height);
      g.drawImage(plate,PLATE[0]*k,PLATE[1]*k,PLATE[2]*k,PLATE[3]*k);
      fly(t%CYCLE);wave(t);shine(t%CYCLE);
    }
    function tick(now){
      raf=0;if(!visible||document.hidden||!ours()){last=0;return;}
      const dt=last?now-last:FRAME;
      if(dt>=FRAME-2){last=now;clock+=Math.min(dt,80);if(k)draw(clock);}
      raf=requestAnimationFrame(tick);
    }
    const wake=()=>{if(!raf&&visible&&!document.hidden&&ours()){last=0;raf=requestAnimationFrame(tick);}};
    new IntersectionObserver(e=>{visible=e[e.length-1].isIntersecting;wake();}).observe(hero);
    new ResizeObserver(()=>{fit();wake();}).observe(img);document.addEventListener('visibilitychange',wake);
    img.addEventListener('load',()=>{fit();if(ours())wake();else g.clearRect(0,0,canvas.width,canvas.height);});
    fit();
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
