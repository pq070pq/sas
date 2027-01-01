/* A falcon of starlight rises from the banner's sunset, crosses the market side and lights the arrow.
   Decoration only: one small canvas, paused when out of sight, off for reduced motion. */
(function(){
  'use strict';
  const REST=3200,FLIGHT=6200,FLASH=1500,CYCLE=FLIGHT+FLASH+REST,FRAME=1000/40;
  // Fractions of the picture. The path starts at the sun and stays clear of the flag on the left.
  const PATH=[[.315,.63],[.345,.34],[.44,.20],[.63,.30],[.74,.36],[.84,.16],[.893,.445]];
  const GOLD='255,205,110',WHITE='255,246,220',CYAN='120,215,255';
  const mix=(a,b,t)=>a+(b-a)*t,clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
  const cubic=(p,t)=>{const u=1-t;return [0,1].map(i=>u*u*u*p[0][i]+3*u*u*t*p[1][i]+3*u*t*t*p[2][i]+t*t*t*p[3][i]);};
  const along=t=>t<.66?cubic(PATH.slice(0,4),t/.66):cubic(PATH.slice(3),(t-.66)/.34);

  function start(){
    const hero=document.querySelector('.terminal-hero-banner'),img=hero?.querySelector('img');
    if(!hero||!img||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
    const canvas=document.createElement('canvas');canvas.className='sas-falcon';canvas.setAttribute('aria-hidden','true');
    hero.append(canvas);
    const g=canvas.getContext('2d');if(!g){canvas.remove();return;}
    let w=0,h=0,visible=false,raf=0,last=0,clock=0,dust=[],burst=false;

    function fit(){
      const a=hero.getBoundingClientRect(),b=img.getBoundingClientRect(),d=Math.min(2,devicePixelRatio||1);
      w=b.width;h=b.height;if(!w||!h)return;
      Object.assign(canvas.style,{left:b.left-a.left+'px',top:b.top-a.top+'px',width:w+'px',height:h+'px'});
      canvas.width=Math.round(w*d);canvas.height=Math.round(h*d);g.setTransform(d,0,0,d,0,0);
    }
    function glow(x,y,r,color,alpha){
      if(alpha<=0||r<=0)return;
      const s=g.createRadialGradient(x,y,0,x,y,r);
      s.addColorStop(0,'rgba('+color+','+alpha+')');s.addColorStop(.35,'rgba('+color+','+alpha*.35+')');s.addColorStop(1,'rgba('+color+',0)');
      g.fillStyle=s;g.fillRect(x-r,y-r,r*2,r*2);
    }
    function star(x,y,r,color,alpha,turn){
      if(alpha<=0||r<=0)return;
      g.save();g.translate(x,y);g.rotate(turn||0);g.fillStyle='rgba('+color+','+alpha+')';g.beginPath();
      for(let i=0;i<8;i++){const q=i%2?r*.16:r,a=i*Math.PI/4;g[i?'lineTo':'moveTo'](Math.cos(a)*q,Math.sin(a)*q);}
      g.closePath();g.fill();g.restore();
    }
    // Seen from above, beak at +x. ``span`` opens and folds the wings; the far wing is shortened for depth.
    function falcon(x,y,size,angle,span,alpha){
      const tips=[];
      const paint=(a,b,c)=>{const s=g.createRadialGradient(.05,0,.05,0,0,1.05);s.addColorStop(0,a);s.addColorStop(.55,b);s.addColorStop(1,c);return s;};
      const fill=paint('#b8651a','#f0a63a','#ffe9ad');
      g.save();g.globalAlpha=alpha;g.globalCompositeOperation='source-over';
      g.translate(x,y);g.rotate(angle);g.scale(size,size);g.lineJoin=g.lineCap='round';
      g.shadowColor='rgba(255,190,80,.95)';g.shadowBlur=size*.28;
      for(const side of [-1,1]){
        const k=side*span*(side<0?.8:1),sweep=(1-span)*.42,at=(u,v)=>[u-sweep*v*v,v*k];
        const curve=(c,e)=>g.quadraticCurveTo(...at(...c),...at(...e));
        g.beginPath();g.moveTo(...at(.20,.04));
        curve([.30,.24],[.21,.42]);curve([.10,.74],[-.34,1.06]);
        // Long outer feathers, then the softer inner edge.
        curve([-.12,.86],[-.22,.80]);curve([-.07,.72],[-.20,.62]);curve([-.05,.56],[-.19,.45]);curve([-.07,.40],[-.20,.28]);curve([-.11,.20],[-.19,.06]);
        g.closePath();g.fillStyle=fill;g.fill();g.shadowBlur=0;
        g.strokeStyle='rgba(255,248,222,.95)';g.lineWidth=.03;g.stroke();
        g.strokeStyle='rgba(120,58,10,.6)';g.lineWidth=.022;
        for(const [a,b] of [[[.14,.44],[-.17,.60]],[[.04,.64],[-.17,.77]],[[.17,.30],[-.16,.44]],[[.15,.16],[-.16,.27]]]){g.beginPath();g.moveTo(...at(...a));g.lineTo(...at(...b));g.stroke();}
        for(const q of [[-.34,1.06],[-.20,.62]]){const [u,v]=at(...q),c=Math.cos(angle),n=Math.sin(angle);tips.push([x+(u*c-v*n)*size,y+(u*n+v*c)*size]);}
      }
      // Tail fan, body, then the dark hood and beak that make it a falcon.
      g.beginPath();g.moveTo(-.16,-.06);g.lineTo(-.62,-.17);g.quadraticCurveTo(-.70,0,-.62,.17);g.lineTo(-.16,.06);g.closePath();g.fillStyle=fill;g.fill();
      g.strokeStyle='rgba(255,248,222,.9)';g.lineWidth=.026;g.stroke();
      g.strokeStyle='rgba(120,58,10,.7)';g.lineWidth=.03;for(const u of [-.38,-.50]){const v=-u*.25;g.beginPath();g.moveTo(u,-v);g.quadraticCurveTo(u-.05,0,u,v);g.stroke();}
      g.beginPath();g.moveTo(.50,0);g.bezierCurveTo(.42,-.13,.10,-.17,-.24,0);g.bezierCurveTo(.10,.17,.42,.13,.50,0);g.closePath();
      const body=g.createLinearGradient(-.24,0,.5,0);body.addColorStop(0,'#d98a2b');body.addColorStop(.6,'#ffdf98');body.addColorStop(1,'#fff6da');g.fillStyle=body;g.fill();
      g.beginPath();g.moveTo(.50,0);g.bezierCurveTo(.46,-.085,.36,-.10,.28,-.06);g.quadraticCurveTo(.33,0,.28,.06);g.bezierCurveTo(.36,.10,.46,.085,.50,0);g.fillStyle='#5b2c0a';g.fill();
      g.beginPath();g.moveTo(.47,-.035);g.lineTo(.575,0);g.lineTo(.47,.035);g.closePath();g.fillStyle='#ffe08a';g.fill();
      g.restore();
      return tips;
    }
    function shed(x,y,speed,count,spread,color){
      for(let i=0;i<count;i++){const a=Math.random()*6.283,v=speed*(.3+Math.random());
        dust.push({x:x+(Math.random()-.5)*spread,y:y+(Math.random()-.5)*spread,vx:Math.cos(a)*v,vy:Math.sin(a)*v,age:0,life:700+Math.random()*900,r:w*(.0022+Math.random()*.0052),color:Math.random()<.22?CYAN:color,spin:Math.random()*3});}
      if(dust.length>150)dust.splice(0,dust.length-150);
    }

    function draw(now,dt){
      g.clearRect(0,0,w,h);g.globalCompositeOperation='lighter';
      const t=now%CYCLE,flying=t<FLIGHT,size=w*.072;
      if(flying){
        burst=false;
        const raw=t/FLIGHT,p=raw*raw*(3-2*raw)*.35+raw*.65,[px,py]=along(p),[qx,qy]=along(Math.min(1,p+.012));
        const x=px*w,y=py*h,angle=clamp(Math.atan2((qy-py)*h,(qx-px)*w),-1.2,1.1);
        const born=clamp(raw/.3,0,1),gone=clamp((1-raw)/.07,0,1),grow=mix(.1,1,born*born)*mix(.35,1,gone);
        // Strong beats while climbing, a glide, then a stoop with folded wings into the arrow.
        const beat=Math.sin(t/1000*2*Math.PI*1.5),span=p<.6?mix(.48,1,(beat+1)/2):p<.86?mix(.9,1,(beat+1)/2):mix(1,.45,(p-.86)/.14);
        if(born<1)glow(.315*w,.63*h,w*.13*(1-born*.4),GOLD,.55*Math.sin(born*Math.PI));
        glow(x,y,size*1.7*grow,GOLD,.42*born*gone);
        const tips=falcon(x,y,size*grow,angle,span,clamp(born*2,0,1));
        tips.forEach((q,i)=>star(q[0],q[1],w*(i%2?.008:.014)*grow,WHITE,(.65+.35*Math.sin(t/110+i*2))*born*gone,t/900));
        if(born>.3&&Math.random()<dt/26){const back=size*.6*grow;shed(x-Math.cos(angle)*back,y-Math.sin(angle)*back,w*.016,2,size*.35,GOLD);}
      }else if(t<FLIGHT+FLASH){
        const k=(t-FLIGHT)/FLASH,[ex,ey]=PATH[PATH.length-1],x=ex*w,y=ey*h,fade=(1-k)*(1-k);
        if(!burst){burst=true;shed(x,y,w*.11,34,2,WHITE);}
        glow(x,y,w*mix(.05,.17,Math.sqrt(k)),WHITE,.75*fade);
        star(x,y,w*mix(.03,.12,Math.sqrt(k)),WHITE,fade,k*.5);star(x,y,w*mix(.02,.07,Math.sqrt(k)),CYAN,fade*.8,Math.PI/4+k*.5);
        g.strokeStyle='rgba('+CYAN+','+.55*fade+')';g.lineWidth=1.2;g.beginPath();g.arc(x,y,w*.15*Math.sqrt(k),0,7);g.stroke();
      }
      dust=dust.filter(d=>(d.age+=dt)<d.life);
      for(const d of dust){const k=d.age/d.life;d.x+=d.vx*dt/1000;d.y+=(d.vy+h*.05*k)*dt/1000;star(d.x,d.y,d.r*(1+.5*Math.sin(d.age/90)),d.color,(1-k)*.95,d.spin+d.age/700);}
    }
    function tick(now){
      raf=0;if(!visible||document.hidden){last=0;return;}
      const dt=last?now-last:FRAME;
      if(dt>=FRAME-2){last=now;const step=Math.min(dt,80);clock+=step;if(w&&h)draw(clock,step);}
      raf=requestAnimationFrame(tick);
    }
    const wake=()=>{if(!raf&&visible&&!document.hidden){last=0;raf=requestAnimationFrame(tick);}};
    new IntersectionObserver(e=>{visible=e[e.length-1].isIntersecting;wake();}).observe(hero);
    new ResizeObserver(fit).observe(img);img.addEventListener('load',fit);document.addEventListener('visibilitychange',wake);
    fit();
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
