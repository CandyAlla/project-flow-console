// Pixel art for the office. Consumers own the clock (seconds), task data and input handling.
// Each factory caches only the most recent static background. No timers or input listeners.
// room(canvas, opts) uses project 0 (hills), 1 (harbor) or 2 (skyline), night, decor,
// hour, minute, and roles in cat, dog, bear, rabbit, fox order. Each role has kind,
// count and an optional accessory (star, flower, crown). X/seats are room pixel centers.
// portrait(canvas, id, opts) and mini(canvas, id, opts) share the room's animation data:
// time, reduced, paused, focus, meeting {start}, reaction {id, pose: 'love'|'eat', start},
// transfer {from, to, start}, partyAt. All times use the same clock.
window.createOfficeArt = function createOfficeArt() {
  'use strict';
  const W=632,H=212,X=Object.freeze([78,197,316,435,554]),seats=Object.freeze([112,214,316,418,520]);
  const D='#312c43',white='#fff9e8',pink='#ff8793',gold='#ffcd55',black='#28243d';
  const coats=['#ff9162','#4b9de4','#4bb9a0','#b290e9','#228e99'];
  const furs=['#fff9ee','#f7b45c','#bc714a','#fff8f5','#fa7940'];
  let c,seed=42,project=0,variant=0,night=false,decor=false;
  const rnd=n=>{seed=(seed*1664525+1013904223)>>>0;return Math.floor((seed/4294967296)*n)};
  const pick=xs=>xs[rnd(xs.length)],round=Math.round;
  function r(x,y,w,h,color){c.fillStyle=color;c.fillRect(round(x),round(y),round(w),round(h))}
  function line(x,y,u,v,color,size=1){
    const n=Math.max(1,Math.abs(u-x),Math.abs(v-y));
    for(let i=0;i<=n;i++)r(x+(u-x)*i/n,y+(v-y)*i/n,size,size,color);
  }
  function box(x,y,w,h,fill,edge=D,n=1){
    r(x,y,w,h,edge);r(x+n,y+n,w-n*2,h-n*2,fill);
  }
  function soft(x,y,w,h,k,fill){
    for(let i=0;i<k;i++){
      const d=Math.max(1,round(k-Math.sqrt(k*k-(k-i-.45)**2)));
      r(x+d,y+i,w-2*d,1,fill);r(x+d,y+h-i-1,w-2*d,1,fill);
    }
    r(x,y+k,w,h-2*k,fill);
  }
  function oval(x,y,rx,ry,color){
    for(let i=-ry;i<=ry;i++){
      const w=round(rx*Math.sqrt(1-i*i/((ry+.3)**2)));
      r(x-w,y+i,2*w+1,1,color);
    }
  }
  function poly(color,...p){
    const ys=p.filter((_,i)=>i%2);
    for(let y=Math.min(...ys);y<Math.max(...ys);y++){
      const cuts=[];
      for(let i=0;i<p.length;i+=2){
        const j=(i+2)%p.length;
        if((p[i+1]>y)!==(p[j+1]>y))cuts.push(p[i]+(p[j]-p[i])*(y-p[i+1])/(p[j+1]-p[i+1]));
      }
      cuts.sort((a,b)=>a-b);
      for(let i=0;i<cuts.length;i+=2)r(round(cuts[i]),y,round(cuts[i+1])-round(cuts[i]),1,color);
    }
  }
  function at(x,y,draw,mirror=false){
    c.save();c.translate(round(x),round(y));if(mirror)c.scale(-1,1);draw();c.restore();
  }
  function surface(canvas,w,h,draw){
    if(canvas.width!==w)canvas.width=w;
    if(canvas.height!==h)canvas.height=h;
    on(canvas,draw);
  }
  function on(canvas,draw){
    const prev=c;c=canvas.getContext('2d');c.imageSmoothingEnabled=false;
    try {
      c.clearRect(0,0,canvas.width,canvas.height);
      draw();
    } finally { c=prev; }
  }
  function sprite(rows,colors,x=0,y=0){
    rows.forEach((row,j)=>[...row].forEach((k,i)=>{if(colors[k])r(x+i,y+j,1,1,colors[k])}));
  }
  const heartMap=['..###...###..','.#rrr#.#rrr#.','#rwwrr#rrrrr#','#rwrrrrrrrrr#','#rrrrrrrrrrr#','#rrrrrrrrrrr#','.#rrrrrrrrs#.','..#rrrrrrs#..','...#rrrrs#...','....#rrs#....','.....#s#.....','......#......'];
  function heart(x,y){sprite(heartMap,{'#':D,r:'#ff6b85',w:white,s:'#d94569'},x-6,y-6)}
  function cookie(x,y){
    oval(x,y,7,7,D);oval(x,y,6,6,'#c57949');oval(x,y-1,6,5,'#ffcb74');
    r(x-3,y-5,4,1,white);
    for(const [u,v] of [[-4,-2],[1,-4],[-1,0],[3,1],[-3,3]])r(x+u,y+v,2,2,'#74423b');
  }
  function glint(x,y,color,n=2){r(x-n,y,2*n+1,1,color);r(x,y-n,1,2*n+1,color)}
  function paw(x,y,ink,fill){
    [[-5,-2],[-2,-5],[2,-5],[5,-2]].forEach(([dx,dy])=>{oval(x+dx,y+dy,2,2,ink);oval(x+dx,y+dy,1,1,fill)});
    soft(x-5,y,11,7,3,ink);soft(x-3,y-2,7,6,2,ink);soft(x-4,y+1,9,5,2,fill);soft(x-2,y-1,5,5,2,fill);
    r(x-1,y+5,3,2,ink);
  }
  const icons={
    paw:()=>paw(8,8,D,'#ff9364'),
    bus(){
      soft(1,2,14,12,3,D);soft(2,3,12,10,2,gold);box(3,4,10,5,'#9ee9ee');r(7,5,1,3,D);
      r(3,12,3,3,D);r(10,12,3,3,D);r(3,10,2,2,white);r(11,10,2,2,white);r(6,10,4,1,D);
    },
    folder(){box(1,2,7,9,gold);box(1,4,14,10,gold);r(2,4,5,1,gold);r(2,6,12,1,D);r(2,7,12,1,'#ffef9e')},
    snack:()=>cookie(8,8),heart:()=>heart(7,8),
    logo(){
      soft(1,2,30,28,7,black);soft(3,4,26,24,5,'#7ee0b4');r(6,26,20,2,'#44ad88');
      poly(D,5,21,5,8,8,8,13,12,19,12,24,8,27,8,27,21,24,24,8,24);
      poly(white,7,20,7,10,12,14,20,14,25,10,25,20,23,22,9,22);
      r(11,16,2,3,D);r(19,16,2,3,D);r(15,19,2,1,D);
      r(8,19,2,1,pink);r(22,19,2,1,pink);r(14,14,4,1,'#b7b8cb');
    },
    weather(opts){
      if(!opts.night){
        for(let i=0;i<8;i++)line(8+6*Math.cos(i*.785),8+6*Math.sin(i*.785),8+7*Math.cos(i*.785),8+7*Math.sin(i*.785),D);
        oval(8,8,5,5,D);oval(8,8,4,4,gold);r(6,6,3,1,white);
      }else{
        oval(7,8,6,6,D);oval(7,8,5,5,gold);oval(10,5,5,5,D);oval(11,4,5,5,'#fff9e6');glint(12,4,'#975d41');
      }
    },
    fox(){
      poly(D,0,1,3,1,6,4,10,4,13,1,16,1,16,10,9,15,7,15,0,10);
      poly('#fb8043',1,3,5,6,11,6,15,3,15,10,8,14,1,10);
      r(4,7,2,2,D);r(10,7,2,2,D);r(3,10,10,1,white);r(5,11,6,1,white);r(7,10,2,2,D);
    },
    star:()=>star(8,8),
    flower:()=>flower(8,8),
    crown:()=>crown(8,10)
  };
  function icon(canvas,name,opts={}){
    const n=name==='logo'?32:16;
    surface(canvas,n,n,()=>{if(Object.hasOwn(icons,name))icons[name](opts)});
  }
  function star(x,y){
    at(x,y,()=>{
      poly(D,-7,-2,-2,-3,0,-7,3,-3,8,-2,5,2,5,7,0,5,-4,7,-4,2);
      poly(gold,-5,-1,-1,-2,0,-4,2,-2,6,-1,3,1,4,5,0,3,-3,5,-2,1);
      r(-2,-1,3,2,white);r(0,2,2,1,'#f58944');
    });
  }
  function flower(x,y){
    for(const radius of [3,2])for(let j=0;j<5;j++){
      const a=j*2*Math.PI/5;
      oval(x+round(Math.sin(a)*4),y-round(Math.cos(a)*4),radius,radius,radius===3?D:pink);
    }
    oval(x,y,3,3,D);oval(x,y,2,2,gold);r(x-1,y-1,2,1,white);
  }
  function crown(x,y){
    at(x,y,()=>{
      poly(D,-8,-8,-3,-5,0,-10,4,-5,8,-8,7,3,-7,3);
      poly(gold,-6,-5,-3,-3,0,-7,3,-3,6,-5,5,1,-5,1);
      r(-5,0,10,1,'#ec9038');r(-5,-2,2,1,white);r(3,-2,2,1,white);
      r(-1,-4,3,4,'#bd353d');r(-1,-4,2,2,'#ff8a98');
    });
  }

  // All five pets share a skeleton. Their ears, markings, work gear and poses are drawn individually.
  function animal(id,x,base,time,pose='idle',walking=false,accessory){
    const coat=coats[id];
    const fur=furs[id],shade=['#ced1db','#d78044','#8d4a3e','#ead3de','#c14d33'][id];
    const inner=['#ffaaaa','#ad5639','#eea07a','#ffa4b7','#ffa673'][id];
    const active=pose==='work',happy=pose==='love'||pose==='party',eating=pose==='eat';
    const beat=Math.floor(time*(walking?8:active?6:2)+id);
    const hop=walking?(beat%2)*2:happy?round(Math.abs(Math.sin(time*7))*4):0;
    const bob=round(Math.sin(time*(active?5:2.8)+id*2)*(active?1.2:.8));
    const tilt=happy?round(Math.sin(time*6)*2):eating?1:0;
    at(x,base-hop,()=>{
      if(id===4)at(0,bob,()=>{
        poly(D,-8,-2,-20,0,-29,-5,-31,-18,-28,-28,-23,-21,-12,-19,-6,-9);
        poly(fur,-10,-4,-20,-2,-27,-6,-29,-18,-27,-24,-24,-19,-15,-17,-9,-8);
        poly(white,-29,-15,-27,-24,-24,-19,-19,-18,-24,-15,-22,-12,-27,-13,-28,-10);
        r(-21,-6,8,2,shade);
      });
      for(const side of [-1,1]){
        const lift=walking?(beat%2===(side===1?0:1)?3:0):0;
        soft(side*8-6,-6-lift,12,9,3,D);soft(side*8-4,-5-lift,8,6,2,shade);
      }
      soft(-16,-25,33,25,8,D);soft(-14,-23,29,21,7,coat);
      r(-12,-7,25,3,'#40234738');r(-2,-13,5,9,'#fff5d5');r(0,-10,2,2,D);
      if(id===4){poly(D,-4,-13,4,-13,3,-12,0,-4,-3,-12);r(-1,-11,3,5,gold)}
      at(tilt,bob+(eating?beat%2:0),()=>{
        for(const side of [-1,1])at(0,0,()=>{
          if(id===0){
            poly(D,-21,-29,-21,-49,-18,-52,-14,-52,-3,-41,-6,-29);
            poly(fur,-19,-31,-19,-48,-17,-50,-15,-50,-5,-40,-5,-32);
            poly(inner,-17,-35,-17,-47,-10,-39);
          }else if(id===1){
            poly(D,-22,-35,-22,-52,-20,-56,-15,-56,-6,-44,-6,-35);
            poly(fur,-20,-39,-20,-52,-18,-54,-16,-54,-8,-43,-8,-38);
            poly('#e57b60',-18,-43,-18,-52,-12,-44);
          }else if(id===2){
            oval(-15,-41,8,8,D);oval(-15,-41,6,6,fur);oval(-15,-41,4,4,'#f3b580');
          }else if(id===3){
            const twitch=(beat%11===0||happy)?3:0;
            at(-twitch,-1,()=>{
              soft(-15,-60,13,28,6,D);soft(-13,-58,9,24,4,fur);soft(-11,-55,5,20,2,inner);r(-10,-53,2,8,'#ffd3d6');
            });
          }else{
            poly(D,-22,-28,-24,-51,-22,-58,-18,-58,-3,-41,-2,-28);
            poly(fur,-20,-31,-22,-49,-17,-53,-5,-39,-4,-31);
            poly('#753d40',-19,-33,-20,-49,-11,-38);
            poly('#ffbd93',-18,-36,-18,-45,-13,-39);
          }
        },side===1);
        soft(-22,-43,45,33,14,D);soft(-23,-33,47,21,9,D);
        soft(-20,-41,41,29,12,shade);soft(-21,-32,43,18,8,shade);
        soft(-20,-41,41,26,11,fur);soft(-21,-32,43,16,8,fur);
        r(-14,-16,29,2,shade);r(-12,-17,25,2,fur);
        if(id===0){
          poly('#afb3c6',-8,-41,9,-41,8,-36,6,-33,4,-33,3,-37,2,-37,1,-32,-1,-32,-3,-37,-4,-37,-5,-34,-7,-34);
          for(const side of [-1,1])at(0,0,()=>{
            poly('#afb3c6',-20,-32,-14,-30,-14,-29,-21,-28);
            r(-23,-23,6,1,D);r(-22,-19,5,1,D);
          },side===1);
        }else if(id===1){
          soft(-6,-41,13,22,6,'#ffefcf');soft(-12,-29,25,15,7,'#ffefcf');
          for(const side of [-1,1])at(0,0,()=>{
            soft(-25,-41,12,23,5,D);soft(-23,-39,9,19,4,'#a55740');r(-22,-36,3,8,'#c87549');
          },side===1);
          soft(-24,-49,49,22,10,D);soft(-21,-44,43,18,7,fur);
          r(-22,-39,45,13,fur);soft(-7,-44,15,19,6,'#ffefcf');
          r(-17,-47,35,2,'#649ddf');r(-20,-45,5,3,'#6096dc');r(16,-45,5,3,'#6096dc');
          for(const side of [-1,1])at(0,0,()=>{
            r(-24,-41,5,15,D);r(-22,-40,2,7,'#7bd5f1');
            soft(-28,-36,11,17,4,D);soft(-26,-34,7,13,2,'#5383ce');r(-25,-32,3,8,'#84e2ec');
            r(-22,-31,2,9,'#375992');r(-14,-34,5,2,'#9a4c38');
          },side===1);
        }else if(id===2){
          oval(0,-20,10,6,'#ffd4a2');r(-10,-38,4,2,'#f6ae76');r(7,-38,4,2,'#f6ae76');
          for(const xx of [-10,10]){
            soft(xx-9,-34,19,15,5,D);soft(xx-7,-32,15,11,4,'#f2b480');
            r(xx-5,-31,3,1,white);
          }
          r(-3,-30,6,2,D);
        }else if(id===4){
          for(const side of [-1,1])at(0,0,()=>{
            poly(D,-20,-29,-26,-28,-23,-23,-26,-22,-20,-17,-5,-16,-5,-28);
            poly(white,-23,-26,-13,-25,-4,-20,0,-27,1,-14,-12,-14,-22,-21,-19,-22);
            poly('#fff5df',-15,-35,-9,-37,-7,-35,-13,-33);
          },side===1);
          r(-6,-23,12,9,white);r(-10,-19,20,4,white);
        }else{
          soft(6,-46,8,8,2,D);soft(15,-48,9,11,2,D);soft(8,-44,5,5,1,pink);soft(17,-46,5,7,1,pink);
          soft(12,-45,6,6,2,D);r(13,-44,4,4,gold);
        }
        if(accessory==='crown')crown(0,-42);
        if(accessory==='flower')flower(-16,-39);
        if(accessory==='star')star(-16,-39);
        const blink=pose==='rest'||((time+id*.8+1.6)%4.4<.145);
        for(const side of [-1,1]){
          const xx=side*10,yy=id===2?-27:-28;
          if(happy||eating){
            r(xx-3,yy+1,2,2,D);r(xx-2,yy-1,5,2,D);r(xx+2,yy+1,2,2,D);
          }else if(blink)r(xx-3,yy+1,7,2,D);
          else{
            soft(xx-2,yy-3,5,8,2,black);r(xx-1,yy-2,2,2,'#fff');r(xx,yy+2,2,1,'#6b5364');
          }
          r(side*15-2,-22+(id===2?2:0),5,2,id===2?'#ff9780':'#ffa09a');
        }
        if(id===2){oval(0,-21,8,5,'#ffd4a2');soft(-3,-24,7,4,1,D)}
        else if(id===4){soft(-3,-26,7,4,2,D);r(-1,-23,3,2,D);r(-2,-26,3,1,'#946668')}
        else if(id===3){r(-2,-24,5,2,'#e47088');r(0,-22,1,2,D)}
        else{r(-2,-25,5,2,D);r(-1,-23,3,1,D)}
        if(happy||eating||pose==='talk'&&beat%2){soft(-4,-21,9,6,2,D);r(-2,-18,5,3,pink)}
        else{r(-4,-21,1,2,D);r(-3,-20,3,1,D);r(0,-21,1,2,D);r(1,-20,3,1,D);r(4,-21,1,2,D)}
      });
      for(const side of [-1,1]){
        const lift=(active||eating)&&beat%2===(side===1?1:0)?3:0;
        const px=side*(eating?7:12),py=(happy?-17:eating?-14:-8)-lift;
        soft(px-6,py-4,13,10,4,D);soft(px-4,py-2,9,6,3,fur);r(px-2,py+2,1,2,shade);r(px+1,py+2,1,2,shade);
      }
      if(eating)cookie(0,-16+(beat%2));
    });
  }
  // Layer the landscape, room and desks separately so the only moving parts are the sprites.
  function layer(draw){
    const canvas=document.createElement('canvas');canvas.width=W;canvas.height=H;on(canvas,draw);return canvas;
  }
  const wood='#884b3c',oak='#b96642',rust='#693c3c',honey='#ffcf80';
  function cloud(x,y,w,shade,lit){
    soft(x,y,w,5,2,shade);
    for(let j=0;j<6;j++){
      const rx=rnd(6)+4;
      oval(x+rx+rnd(w-rx*2),y-rnd(4),rx,rnd(5)+3,lit);
    }
    r(x+3,y,w-6,2,lit);r(x-6,y+3,4,1,shade);r(x+w+3,y+2,6,1,shade);
  }
  function bush(x,y,n,a,b,d){
    oval(x,y,n,round(n*.86),d);
    for(let j=0;j<14;j++){
      const u=x+rnd(n*2)-n,v=y-rnd(n)+1;
      oval(u,v,round(n*.37),round(n*.34),b);r(u-1,v-round(n*.32),3,1,a);
    }
    for(let i=0;i<n*2;i++)r(x+rnd(2*n)-n,y+rnd(n)-n/2,2,1,pick([a,b,d]));
  }
  function tower(x,y){
    at(x,y,()=>{
      poly('#edab66',-10,0,-6,-26,6,-26,11,0);
      poly('#fff1bc',-10,0,-6,-26,2,-26,3,0);
      r(-8,-23,16,3,'#bb6756');r(-9,-11,18,2,'#cd8154');
      r(-4,-7,5,8,'#825061');r(-2,-18,4,5,'#69465c');r(-1,-17,2,3,gold);
      poly('#b64949',-11,-24,0,-36,12,-24);poly('#fd7850',-10,-24,0,-36,4,-24);
      r(-10,-24,21,1,'#9e524b');r(-5,-29,4,1,'#ffa869');
    });
  }
  function landscape(){
    seed=84+variant;
    const sky=night?['#353a78','#454e9e','#6969b0','#9a78b4','#ed989a']:
      project===2?['#8874c7','#ac98e2','#dfbee6','#fdd2d6','#ffe8c4']:
      project===1?['#ff9f81','#ffb588','#ffcb93','#ffdd9f','#fff0b1']:['#54bada','#73ceeb','#8ddff1','#afecfc','#d6f9f8'];
    sky.forEach((color,i)=>r(90,i*13,455,60,color));
    if(night){
      for(let i=0;i<89;i++)r(rnd(430)+100,9+rnd(42),1,1,white);
    }
    for(const [x,y,w] of [[100,33,49],[140,43,54],[165,26,40],[198,48,48],[248,34,33],[323,24,48],[350,41,60],[383,18,36],[414,33,48],[486,27,46],[459,44,46]]){
      cloud(x,y,w,night?'#606296':project===2?'#dca4de':project?'#ffb693':'#c1eaf1',night?'#646aa7':project===2?'#ffefea':project?'#ffeab9':'#fffcf0');
    }
    for(let i=0;i<18;i++)r(104+rnd(410),28+rnd(19),rnd(16)+5,1,'#fffbec88');
    if(night){
      oval(258,33,11,11,'#ffee9c');oval(262,29,10,10,sky[2]);
      glint(275,38,white,2);
    }else if(project===1){
      oval(213,40,13,13,'#ffeabb');oval(213,40,11,11,'#fff8cc');
      r(205,38,23,1,'#ffd381');r(197,43,23,2,'#ffd381');
    }
    for(let j=0;j<3;j++){
      const base=project===2?['#ad92c5','#9684be','#846ea7']:project?['#bc87a0','#9888a5','#7786a3']:['#83c9ce','#5fb6bd','#4ba8a1'];
      let y=0;
      for(let x=98;x<=533;x++){
        y=round(50+j*7+6*Math.sin(x*.065+j)+4*Math.sin(x*.12)+2*Math.sin(x*.21+j)+rnd(2));
        r(x,y,1,90-y,base[j]);
      }
    }
    if(project===2){
      // Skyline, rail viaduct, and a rooftop observatory.
      for(let i=0;i<2;i++){
        for(let x=98;x<533;){
          const w=7+rnd(12),h=9+rnd(i?16:23),y=72+i*4-h;
          const hue=pick(i?['#615780','#686497','#956998']:['#ac7aaf','#a791c4','#c283a2']);
          r(x,y,w,h,hue);r(x,y,w,2,'#e49dae');r(x+w-3,y+1,3,h-1,'#554e8166');
          r(x+3,y-2,4,2,hue);
          for(let j=0;j<w-4;j+=4)for(let k=4;k<h-2;k+=4)
            r(x+j+1,y+k,2,2,pick([hue,'#ffc38d','#ffe3ab','#a6d9de']));
          x+=w+1;
        }
      }
      oval(376,45,14,13,'#654576');oval(376,45,12,11,'#82cad2');
      r(365,46,23,22,'#dfc4ae');r(361,44,31,3,'#604771');
      r(371,36,4,2,white);r(374,48,4,17,'#925176');
      line(380,37,390,28,'#654576',4);line(388,27,393,32,'#654576',2);
      r(98,68,434,12,'#554972');r(98,70,434,2,'#c27686');
      for(let j=0;j<25;j++)oval(101+j*18,82,6,8,'#9f84af');
    }else if(project===1){
      r(100,54,432,34,'#51b2c3');r(100,61,432,27,'#42c7c5');r(100,70,432,16,'#7bd7cd');
      for(let i=0;i<150;i++)r(103+rnd(425),54+rnd(25),rnd(6)+1,1,pick(['#218fa9','#b4ffef','#83dfd4']));
      for(let i=0;i<30;i++)r(195+rnd(33),54+rnd(18),rnd(6)+1,1,'#ffecac');
      at(66,7,()=>{
        poly('#b56253',312,56,333,52,356,42,466,39,466,69,323,66);
        poly('#408d7d',311,57,351,40,466,38,466,49,355,52);
        r(338,24,10,28,white);r(338,31,10,6,'#ec5350');r(338,44,10,6,'#ec5350');
        box(337,19,12,7,gold,rust);poly(rust,335,19,343,12,351,19);
        r(335,26,16,2,rust);
        for(let i=0;i<13;i++)bush(326+i*10,55-rnd(7),6,'#b7d871','#609c6b','#25635d');
      });
    }else{
      for(let x=99;x<=533;x++){
        const y=round(63+4*Math.sin(x/14+2)+4*Math.cos(x/42));
        r(x,y,1,30,'#96ce68');r(x,y-2,1,2,'#c7e573');
        if(rnd(4)===0)r(x,y+rnd(9),3,1,'#70b363');
      }
      for(const x of [137,153,174,225,244,332,421,450,477,500]){
        const y=round(63+4*Math.sin(x/14+2)+4*Math.cos(x/42));
        box(x-5,y-7,12,8,'#ffe8a7','#a86549');
        r(x-2,y-4,3,5,'#7a6862');r(x+2,y-5,2,2,'#7ca9be');
        poly('#d25444',x-8,y-7,x,y-14,x+9,y-7);r(x-6,y-8,10,1,'#ff9d5a');
      }
      tower(369,69);
      for(let i=0;i<40;i++){
        const x=102+rnd(421);
        if(Math.abs(x-369)<13)continue;
        const y=66+rnd(13);
        r(x-1,y-10,2,17,'#616844');oval(x,y-9,4,9,'#46976c');oval(x-1,y-11,3,7,'#83bf5d');r(x-3,y-14,2,5,'#c0e272');
      }
    }
    for(let i=0;i<24;i++){
      const x=i%2?102+rnd(50):489+rnd(46);
      bush(x,56+rnd(30),rnd(9)+5,'#c4eb73','#6cbc62','#368967');
    }
    for(let i=0;i<28;i++){
      const colors=project===2?['#ffe4d9','#f590ac','#b65986']:['#d4eb74','#8ec954','#429962'];
      bush(100+i*16,79+rnd(7),7,...colors);
    }
    if(night)r(100,44,434,48,'#232a6f88');
  }
  function sceneryMotion(time){
    c.save();c.beginPath();c.rect(104,8,423,75);c.clip();
    if(project===2){
      const x=round(time*19%523)+8;
      at(x,59,()=>{
        for(let j=0;j<3;j++){
          const u=j*29;
          soft(u,0,28,9,3,'#4d466e');r(u+2,1,24,6,'#ff9279');r(u+3,1,22,1,'#ffebbf');
          for(let k=0;k<4;k++)r(u+4+k*5,3,4,3,'#afe3ee');
        }
        r(85,4,3,2,white);
      });
    }else if(project===1){
      if(night){
        poly('#fff7b842',403,28,403,31,332,46+6*Math.sin(time),332,29+6*Math.sin(time));
        r(404,27,10,5,'#fff59f');
      }
      at(230+round((time*3)%140),63+Math.sin(time*2),()=>{
        poly('#87494c',-10,0,10,0,6,4,-7,4);r(-1,-14,1,14,D);poly(white,0,-13,8,-1,0,-1);poly('#f87564',-3,-9,-3,-1,-8,-1);r(-12,5,23,1,'#cdfff3');
      });
    }else{
      for(let i=0;i<4;i++){
        const a=time*.47+i*Math.PI/2,dx=Math.cos(a),dy=Math.sin(a);
        for(let j=4;j<=17;j++)line(369+dx*j,45+dy*j,369+dx*j-dy*3,45+dy*j+dx*3,j%4!==0?'#fff3ce':'#e3b878');
        line(369,45,369+dx*18,45+dy*18,'#914d49',2);
      }
      oval(369,45,3,3,'#9e5143');oval(369,45,1,1,white);
    }
    for(let i=0;i<3;i++){
      const x=109+((time*6+79+i*9)%407),y=31+i*4+3*Math.sin(time*.58+i);
      const flap=round(Math.sin(time*5+i)*1.35);
      line(x,y,x-3,y-1+flap,'#52677a');line(x,y,x+3,y-1+flap,'#52677a');
    }
    if(night)for(let i=0;i<18;i++)if(Math.sin(time*2+i*4)>.62)glint(113+i*23,14+(i*7)%27,white,1);
    c.restore();
  }
  function plank(x,y,w,h){
    box(x,y,w,h,'#b96c46',rust);r(x+1,y+1,w-2,2,'#f5b462');r(x+1,y+h-2,w-2,1,'#8e4841');
    for(let j=0;j<w/12;j++)r(x+2+rnd(w-8),y+3+rnd(h-4),rnd(5)+1,1,pick(['#e18a4d','#a4543d']));
  }
  function leaf(x,y,flip=false,light=false){
    at(x,y,()=>{
      poly('#215c50',-2,0,0,-3,5,-5,8,-5,7,0,3,3,0,3);
      poly(light?'#a2d565':'#62b567',-1,0,3,-3,7,-4,6,-1,2,2);
      r(2,-2,3,1,light?'#dded85':'#94d558');
    },flip);
  }
  function vine(x,y,length){
    for(let i=0;i<length;i+=4){
      const u=x+round(2*Math.sin(i*.21));r(u,y+i,1,6,'#335d45');
      leaf(u,y+i+1,i%8===0,i%12===0);
    }
  }
  function pot(x,y,n,shade='#e4764f'){
    at(x,y,()=>{
      const h=round(n*.86);
      for(let j=0;j<n*1.3;j++){
        const u=rnd(n*2)-n,v=-h-rnd(n*2);
        line(0,-3,u,v,'#2e7653',1);leaf(u,v,u<0,j%3===0);
      }
      poly(rust,-n,-h,n,-h,n-2,0,-n+2,0);
      poly(shade,1-n,2-h,n-1,2-h,n-3,-1,3-n,-1);
      box(-n-1,-h-2,2*n+2,5,shade,rust);r(-n+1,-h-1,n,1,'#ffd898');r(3-n,-h+3,2,h-4,'#fff5ae80');
    });
  }
  function books(x,y,count){
    for(let i=0;i<count;i++){
      const w=rnd(4)+4,h=10+rnd(11);
      box(x,y-h,w,h,pick(['#73c4bb','#db6251','#ecb050','#ede0b1','#758fbd','#80a361']),rust);
      r(x+1,y-h+2,w-2,1,white);r(x+1,y-4,w-2,1,'#ffebad');r(x+1,y-h+3,1,h-7,'#fff5c95c');x+=w;
    }
  }
  function lamp(x,y){
    at(x,y,()=>{
      r(-1,-y,3,y,rust);r(-2,-y,1,y,'#924b39');
      soft(-5,-5,11,10,3,D);r(-3,-3,7,6,'#b76942');
      oval(0,13,6,6,D);oval(0,13,5,5,'#ffe989');
      poly(D,-15,10,-7,0,7,0,16,10,16,15,-15,15);
      poly('#e48a34',-13,10,-6,2,6,2,14,10,14,13,-13,13);
      poly('#ffca51',-12,10,-6,2,3,2,9,10);
      line(-9,9,-4,3,'#ffee8a',2);r(-13,11,27,2,'#ffed90');
      r(-3,15,7,2,'#fffacc');
      if(night)poly('#ffdf7127',-13,15,13,15,60,135,-60,135);
    });
  }
  function photo(x,y,w,h){
    box(x,y,w,h,'#845045',rust,2);box(x+2,y+2,w-4,h-4,'#fff1c5','#efa35c',2);
    r(x+6,y+6,w-12,h-12,'#75cada');oval(x+w-12,y+11,3,3,gold);
    poly('#458c83',x+6,y+h-8,x+13,y+11,x+24,y+h-7);
    poly('#95bb5a',x+6,y+h-6,x+6,y+h-10,x+w-6,y+15,x+w-6,y+h-6);
  }
  function officeArt(){
    seed=569+project*783+variant;
    r(0,0,W,114,['#ffdfaa','#f0b58b','#e6c0d6'][project]);
    for(let x=1;x<W;x+=9){
      r(x,0,2,98,['#ffe9bb','#ffc399','#f6cfe5'][project]);r(x+2,0,1,98,'#cc85392b');
    }
    r(0,90,W,25,'#b87252');
    for(let x=0;x<W;x+=13){r(x,92,1,21,'#7d4c40');r(x+1,92,1,21,'#e4a063')}
    plank(0,87,W,6);plank(0,108,W,7);
    // Timber floor and reflected window light.
    for(let j=0;j<9;j++){
      const y=115+j*12;
      for(let x=-rnd(48);x<W;){
        const w=46+rnd(51);
        r(x,y,w,12,pick(['#e79857','#edad68','#eaa061','#f5b76b','#f1aa61']));
        r(x,y,w,1,'#bd704c');r(x,y,1,12,'#c77a4f');r(x+1,y+1,w-1,1,'#ffce7c');
        for(let k=0;k<7;k++)r(x+2+rnd(w-13),y+3+rnd(8),3+rnd(9),1,pick(['#ffcd7d','#d68857','#ffc070']));
        if(rnd(4)===0){const a=x+rnd(w-16)+4;oval(a,y+6,5,2,'#d48853');r(a-2,y+5,6,1,'#f2aa5b')}
        x+=w;
      }
    }
    c.clearRect(103,10,426,71);
    for(const x of [99,525])plank(x,5,8,83);
    for(const x of [171,313,455]){
      r(x,8,6,75,rust);r(x+1,8,4,73,'#c47749');r(x+1,8,1,73,honey);
    }
    r(107,14,418,3,'#61485577');r(107,16,418,2,'#7a61552b');
    plank(96,80,440,8);r(98,87,436,3,'#6a395b55');
    for(const x of [107,177,319,461]){
      const w=x===107||x===461?64:136;
      poly('#fffde82e',x+3,17,x+22,17,x,53,x,24);
      poly('#fffde82b',x+w-20,17,x+w-12,17,x+w-45,80,x+w-53,80);
    }
    if(!night){
      for(const x of [141,287,386,506])poly('#ffed982e',x,88,x+36,88,x-21,212,x-87,212);
    }
    // Book case, corkboard and a little travel print.
    box(-4,33,48,83,'#94533e',rust,2);r(1,36,39,77,'#754337');
    for(let j=0;j<3;j++){
      books(0,56+j*24,6);plank(-2,56+j*24,47,6);
    }
    plank(-3,30,50,7);pot(33,30,8);
    box(51,26,43,37,oak,rust,2);box(54,29,37,31,'#d08452','#f9b260',2);
    for(let i=0;i<5;i++){
      const x=58+(i%3)*10,y=34+Math.floor(i/3)*12+rnd(4);
      r(x+1,y+1,8,9,'#9d5741');r(x,y,8,9,[white,'#fada72','#8ad5bf','#eb8885',white][i]);
      r(x+3,y-1,2,2,'#c44947');r(x+1,y+3,5,1,'#96645480');r(x+1,y+5,3,1,'#96645480');
    }
    photo(540,23,34,32);
    plank(585,45,51,6);books(588,45,4);pot(620,45,8,'#63bab1');
    plank(579,81,56,6);books(601,81,5);pot(591,81,8);
    for(let i=0;i<4;i++)r(7+i*6,118,5,4,rust);
    // Crossbeams, corner braces and hanging greenery.
    for(let x=0;x<W;x+=64)plank(x,0,65,10);
    plank(-1,8,W+2,7);r(0,15,W,3,'#8c454738');
    for(const side of [false,true])at(side?W:0,0,()=>{
      plank(0,0,9,121);line(8,48,43,13,rust,7);line(8,47,43,12,oak,5);line(8,47,43,12,'#f1a458',1);
      for(let i=0;i<4;i++)vine(9+i*7,6,10+rnd(22));
      for(let i=0;i<3;i++)vine(96+i*8,4,13+rnd(36));
      bush(103,9,13,'#9ccb53','#549849','#367355');
      vine(25,27,18);vine(84,1,20);
    },side);
    for(const x of [137,495])lamp(x,24);
    // Clock on the middle mullion.
    oval(316,22,13,13,rust);oval(316,22,11,11,'#dd8c45');oval(316,22,10,10,D);oval(316,22,9,9,white);
    for(let i=0;i<12;i++)r(316+Math.cos(i*.5236)*8,22+Math.sin(i*.5236)*8,1,1,'#8b564b');
    for(const x of [119,277,414,509])pot(x,80,7,pick(['#ed824c','#74b09e','#f7ba4a']));
    books(181,80,4);books(324,80,3);books(468,80,3);
    for(const x of [17,614]){
      oval(x,153,22,5,'#87444a60');pot(x,151,15,'#cc6243');r(x-11,144,23,2,'#ffcc76');
    }
    if(decor){
      // A string of festival lights and a golden cup on the sill.
      for(const origin of [139,316]){
        for(let i=0;i<177;i++)r(origin+i,15+12*Math.sin(Math.PI*i/177),2,1,'#693c3c');
        for(let i=18;i<168;i+=17){
          const x=origin+i,y=round(15+12*Math.sin(Math.PI*i/177));
          r(x-1,y,3,4,D);oval(x,y+5,3,3,D);oval(x,y+5,2,2,pick([gold,'#ff8090','#65deb6',white]));
          r(x-1,y+4,1,1,white);
        }
      }
      at(218,79,()=>{
        box(-7,-3,15,5,'#bc6d46',D);r(-1,-10,3,8,D);r(0,-9,1,7,gold);
        soft(-10,-18,21,9,4,D);soft(-9,-17,19,6,3,gold);soft(-8,-16,17,4,2,'#bc6d46');
        soft(-7,-20,15,15,5,D);soft(-6,-19,13,13,4,gold);r(-7,-20,15,2,D);r(-4,-17,2,6,white);
        r(-2,-2,5,2,gold);
      });
    }
    if(night){
      r(0,0,W,H,'#24196361');
      for(const x of [137,495]){
        poly('#ffb4502e',x-12,37,x+12,37,x+62,131,x-62,131);
        poly('#ffe37325',x-12,37,x+12,37,x+42,122,x-42,122);
        r(x-13,35,27,2,'#fff899');oval(x,39,4,3,'#fff6ae');
      }
    }
  }

  let outside,inside,desks;
  function prepare(opts){
    const p=opts.project===1||opts.project===2?opts.project:0;
    const v=opts.variant||0;
    if(outside&&project===p&&variant===v&&night===!!opts.night&&decor===!!opts.decor)return;
    variant=v;
    project=p;night=!!opts.night;decor=!!opts.decor;
    outside=layer(landscape);inside=layer(officeArt);desks=layer(furniture);
  }
  function mug(x,y,color){
    box(x+4,y-9,6,7,'#fed68c',D,2);soft(x-6,y-11,13,13,3,D);soft(x-4,y-9,9,9,2,color);
    r(x-4,y-9,9,2,'#884c4b');r(x-3,y-6,2,4,'#fff8cd');
  }
  function furniture(){
    seed=789+variant;
    for(let i=0;i<X.length;i++){
      at(X[i],0,()=>{
        oval(0,165,56,7,'#92434255');r(-45,154,90,10,'#69414833');
        for(const x of [-46,35]){
          box(x,136,12,31,'#a8553a',D,2);r(x+2,140,3,25,'#e58b4d');r(x+1,163,10,2,'#78403a');
        }
        box(-43,135,86,19,'#8f4941',D,2);
        r(-41,147,82,4,'#bb6343');
        box(12,141,28,24,'#bd643f',rust,2);
        for(let j=0;j<2;j++){box(14,144+j*9,24,9,'#de8851',rust);r(22,146+j*9,9,3,rust);r(23,146+j*9,7,1,honey)}
        box(-50,121,100,23,'#dc8344',D,2);
        r(-52,126,104,15,D);r(-50,127,100,12,'#974937');
        r(-48,123,96,13,'#ffd281');r(-50,127,100,9,'#f9bc69');r(-49,136,98,2,'#ffe398');
        for(let j=0;j<26;j++)r(rnd(94)-48,124+rnd(11),2+rnd(4),1,pick(['#f8af61','#e39251','#ffdb94']));
        r(-48,139,96,2,'#b35e3b');r(-46,139,2,2,rust);r(44,139,2,2,rust);
        // Mechanical keyboard, monitor foot and shell.
        soft(-24,129,43,7,2,D);r(-22,130,39,4,'#eee1d2');
        for(let j=0;j<3;j++)for(let k=0;k<10;k++)r(-21+k*4,130+j*2,3,1,j===2?'#807386':'#8b8999');
        r(-9,134,14,1,'#fcf2d6');r(-21,130,3,1,pink);
        soft(17,126,26,6,2,D);r(19,127,22,3,'#b79b97');r(25,122,10,6,D);r(27,122,6,5,'#e4c8a3');
        soft(13,99,35,27,4,D);soft(15,101,31,23,3,'#c9b5a3');r(16,102,27,20,'#ffeed1');r(44,103,2,18,'#b39791');
        soft(17,103,25,17,2,D);r(19,105,21,13,'#2d3859');r(37,121,4,2,'#5acc9a');r(19,121,7,1,'#be9377');
        // Personal desk accessories.
        if(i===0){
          for(let j=0;j<3;j++){box(-45+j,126-j*3,18,6,['#ff7b67','#58b6be','#f5a249'][j],D);r(-43+j,127-j*3,14,3,white)}
          r(-40,116,13,6,white);r(-38,118,8,1,'#c4937d');
          r(-41,112,4,5,'#ed6853');r(-40,108,2,5,D);
        }else if(i===1)mug(-37,128,'#57cabe');
        else if(i===2){
          box(-44,120,17,13,white,D);r(-41,124,10,1,'#9a8684');r(-41,127,8,1,'#9a8684');
          line(-37,122,-45,130,D,3);oval(-34,118,7,7,D);oval(-34,118,5,5,'#8fd8e8');r(-35,114,4,2,white);
        }else if(i===3){pot(-36,130,7,'#d393cd');oval(-38,111,4,4,pink);oval(-38,111,2,2,gold)}
        else{
          // The director's brass bell and appointment diary.
          box(-46,125,21,7,'#64bdbc',D);r(-44,126,16,3,white);r(-41,128,3,4,'#e96764');
          oval(-36,122,8,7,D);oval(-36,122,6,5,gold);r(-44,122,17,3,D);r(-37,113,3,5,D);
          r(-39,112,7,3,D);r(-38,113,5,1,gold);r(-40,119,3,2,white);
        }
        if(decor)star(30,98);
      });
    }
    // A soft rug at the front edge, trailing plants in both corners.
    const rug=variant?[25,39,55,79].map(l=>'hsl('+(variant%360)+' 40% '+l+'%)')
      :project===2?['#4d4565','#775699','#a77fb5','#f8b4bd']:project?['#854357','#bd6353','#e98153','#ffc47c']:['#306255','#448e79','#65ac8d','#cbde8b'];
    soft(22,176,W-44,49,9,rug[0]);soft(24,178,W-48,48,8,rug[1]);soft(27,181,W-54,43,7,rug[3]);soft(29,183,W-58,42,6,rug[2]);
    for(let x=38;x<=W-35;x+=16){
      glint(x,206,rug[3],2);r(x+7,205,2,2,rug[1]);r(x,179,2,1,rug[0]);
    }
    for(const x of [137,256,375,494]){
      for(const [dx,dy] of [[0,0],[-6,-4],[6,-4],[-2,-7],[2,-7]])oval(x+dx,197+dy,dx||dy?2:4,dx||dy?2:3,rug[1]);
    }
    if(night)r(0,138,W,H-138,'#2a1e5940');
    for(const side of [false,true])at(side?W:0,0,()=>{
      for(let j=0;j<30;j++){
        const x=rnd(40),y=177+round(.64*x)+rnd(34);
        line(8,214,x,y,'#216356',2);leaf(x,y,rnd(2),j%4===0);
      }
      for(let j=0;j<8;j++){
        const x=rnd(31),y=183+round(.83*x)+rnd(13);
        oval(x,y,4,3,j%2?'#fff4bd':'#ff8978');r(x-1,y-1,3,3,gold);
      }
    },side);
  }
  function monitor(i,time,working){
    const x=X[i]+19,k=Math.floor(time*3);
    const palette=['#7bdecb','#f4a777','#9a9fee','#91cee7'];
    at(x,105,()=>{
      if(i===0){
        for(let j=0;j<3;j++){r(1,1+j*4,3,3,j===2?gold:'#86e3b3');r(6,j*4+2,11+(j%2)*3,1,'#dde9eb')}
      }else if(i===1){
        for(let j=0;j<5;j++){r(1+(j%3)*2,j*2+1,j%2?7:4,1,palette[j%4]);r(10+j%3*2,j*2+1,j%2?4:7,1,palette[(j+2)%4])}
      }else if(i===2){
        line(6,3,2,6,pink);line(2,6,6,9,pink);line(15,3,19,6,gold);line(19,6,15,9,gold);line(12,1,9,11,'#92f8dd');
      }else if(i===3){
        for(let j=0;j<5;j++){const h=(j*3+(working?k:2))%9+2;r(1+4*j,12-h,3,h,palette[j%4])}
      }else{
        r(1,1,18,2,palette[1]);r(2,5,4,2,palette[2]);r(7,5,11,2,palette[0]);
        r(2,9,9,2,palette[3]);r(12,9,6,2,palette[2]);
      }
      if(working&&k%2)r(16,11,4,1,white);
    });
  }

  // All transient times, including transfer.start and reaction.start, are in the same timebase.
  function frame(opts){
    const now=Number.isFinite(opts.time)?opts.time:0;
    const still=opts.reduced||opts.paused;
    const time=still?0:now;
    const elapsed=event=>event?now-event.start:Infinity;
    const flight=elapsed(opts.transfer);
    const transfer=!still&&flight>=0&&flight<1.65&&Number.isInteger(X[opts.transfer.from])&&
      Number.isInteger(X[opts.transfer.to])?opts.transfer:null;
    const party=Number.isFinite(opts.partyAt)?now-opts.partyAt:Infinity;
    const age=elapsed(opts.reaction);
    const reaction=age>=0&&age<1.9?opts.reaction:null;
    const roles=X.map((_,id)=>{
      const {kind='idle',accessory,count=0}=opts.roles?.[id]||{};
      const working=!opts.paused&&kind==='working';
      const responding=reaction?.id===id;
      const celebrating=!still&&party>=0&&party<3;
      // Stagger quiet moments so an empty office still feels inhabited.
      const rest=kind==='archived'||kind==='done'||(kind==='idle'&&(time+id*4+8)%20<4);
      const pose=responding?reaction.pose:opts.meeting?(opts.focus===id?'talk':'idle'):
        celebrating?'party':working?'work':rest?'rest':'idle';
      return {id,kind,working,pose,accessory,count,responding,celebrating};
    });
    return {time,still,now,roles,transfer,party,reaction};
  }
  function actor(role,time){
    const {id,pose,accessory}=role;
    const x=X[id]-6;
    soft(x-25,103,50,38,10,D);soft(x-23,105,46,32,9,'#6f7184');r(x-20,109,41,22,'#575a71');
    animal(id,x,130,time,pose,false,accessory);
  }
  const digits=[
    '111101101101111','010110010010111','111001111100111','111001111001111','101101111001001',
    '111100111001111','111100111101111','111001001001001','111101111101111','111101111001111'
  ];
  function counter(x,y,n){
    const label=n>99?'99+':String(Math.floor(n));
    const w=label.length*5+4;
    soft(x-round(w/2),y-4,w,9,3,D);
    for(let i=0;i<label.length;i++){
      const bitmap=digits[label[i]]||'000010111010000';
      for(let k=0;k<15;k++)if(bitmap[k]==='1')r(x-round(w/2)+2+i*5+k%3,y-2+Math.floor(k/3),1,1,white);
    }
  }
  function badge(role,time){
    const {id,kind,working,count}=role;
    const bounce=round(Math.sin(time*4+id)*1.5);
    const x=X[id]+30,y=82+bounce;
    if(kind==='working'&&working){
      at(x,y,()=>{
        poly(D,-7,-4,8,-4,0,5);poly('#7cf9ad',-5,-3,6,-3,0,3);r(-4,-3,9,1,white);
      });
    }else if(kind==='waiting'||kind==='blocked'||kind==='external'){
      // A placard behind the monitor, with a different symbol for every blocking state.
      box(x-2,y+4,5,17,honey,D);
      soft(x-11,y-10,23,19,4,D);
      soft(x-9,y-8,19,15,3,kind==='waiting'?gold:kind==='external'?'#88d7f2':'#ff7d81');
      if(kind==='waiting'){r(x-1,y-6,3,7,D);r(x-1,y+3,3,2,D)}
      else if(kind==='external'){
        line(x-5,y+3,x+4,y-5,D,2);r(x-2,y-5,8,2,D);r(x+4,y-5,2,8,D);
      }else{
        line(x-5,y-5,x+3,y+3,D,3);line(x-5,y+3,x+3,y-5,D,3);
      }
    }else if(kind==='queued'){
      box(x-6,y-8,13,17,white,D,2);
      for(let i=0;i<4;i++){r(x-4+i,y-5+i,9-2*i,1,gold);r(x-4+i,y+5-i,9-2*i,1,'#f59a50')}
      r(x-8,y-9,17,3,D);r(x-8,y+6,17,3,D);r(x,y-2,1,5,'#f59a50');
    }else if(kind==='retry'){
      oval(x,y,9,9,D);oval(x,y,7,7,gold);
      oval(x,y,5,5,D);oval(x,y,3,3,gold);
      r(x-6,y-5,5,6,gold);poly(D,x-7,y-5,x,y-5,x,y+1);
    }else if(kind==='done'){
      oval(x,y,9,9,D);oval(x,y,7,7,'#8bf0ac');
      line(x-5,y-1,x-2,y+2,D,2);line(x-2,y+2,x+3,y-4,D,2);
    }else if(kind==='archived'){
      box(x-8,y-4,17,12,'#deb77d',D,2);
      box(x-10,y-7,21,6,'#ffe2a1',D,2);
      r(x-3,y,7,3,white);r(x-1,y+1,3,1,D);
    }else if(role.pose==='rest'){
      at(x,y,()=>{
        r(-5,-4,9,2,D);line(2,-3,-5,4,D,2);r(-5,4,9,2,D);
        r(6,-9,5,1,D);line(10,-9,6,-4,D);r(6,-4,5,1,D);
      });
    }else if(kind==='idle'&&id===1){
      r(x,y-6,2,10,D);r(x+1,y-6,5,3,D);oval(x-2,y+3,3,2,D);
    }
    if(count>1&&Number.isFinite(count))counter(x+11,y-10,count);
  }
  function effects(role,scene){
    const {time,reaction,now,still}=scene;
    const {id,working,responding,celebrating}=role;
    const x=X[id]-6;
    monitor(id,time,working);
    if(id===1)for(let j=0;j<2;j++)for(let k=0;k<8;k++)r(x-34+j*5+round(Math.sin(k*.7+time*3)),115-k,1,1,'#fff6cfbb');
    if(responding){
      const progress=still?0:(now-reaction.start)/1.9;
      heart(x+24,76-round(progress*17));
      if(progress>.23)glint(x-23,79,white);
    }else if(!celebrating){
      badge(role,time);
      const rate=role.count>1?10:6;
      for(const side of [-1,1]){
        const py=working?(Math.floor(time*rate+id)%2===(side===1?1:0)?119:123):119;
        const px=x+side*11;
        soft(px-6,py,13,9,4,D);soft(px-4,py+1,9,6,3,furs[id]);
        r(px-2,py+5,1,2,'#8d665a');r(px+2,py+5,1,2,'#8d665a');
      }
    }
  }
  function drawTransfer({time,transfer,roles}){
    const {from,to,start}=transfer;
    const f=(time-start)/1.65,k=f*f*(3-2*f);
    const x=X[from]+(X[to]-X[from])*k,y=168+5*Math.sin(Math.PI*f);
    oval(x,y+1,24,4,'#63334555');
    at(x,y,()=>{
      animal(from,0,-2,time,'work',true,roles[from].accessory);
      const bounce=Math.floor(time*8)%2;
      at(0,-bounce,()=>{
        box(-12,-18,25,15,white,D,2);line(-10,-16,0,-10,oak);line(0,-10,10,-16,oak);
        soft(-3,-13,7,5,2,'#f26155');
      });
    });
    for(let j=0;j<3;j++)glint(x+(from<to?-1:1)*(24+j*4),y-2-(j*7+Math.floor(time*10))%12,white,1);
  }
  function drawMeeting({time,roles,still},start){
    const f=still||!Number.isFinite(start)?1:Math.max(0,Math.min(1,(time-start)/.9));
    r(0,0,W,H,'#28243d73');
    for(const {id,pose,accessory,responding} of roles){
      const x=X[id]+(seats[id]-X[id])*f;
      oval(x,150,26,4,'#3221395e');
      animal(id,x,140,time,pose,f<1,accessory);
      if(responding)heart(x+23,96+Math.sin(time*5)*2);
    }
    at(0,round((1-f)*79),()=>{
      soft(58,140,W-116,34,13,D);soft(60,141,W-120,31,12,'#9f5042');
      soft(58,135,W-116,32,13,D);soft(60,137,W-120,28,12,'#ffd484');soft(62,140,W-124,22,10,'#f9ba6c');
      r(79,162,W-158,2,'#df7f46');
      for(const {id,responding} of roles){
        const x=seats[id];box(x-13,143,26,16,white,wood);
        for(let k=0;k<3;k++)r(x-10,146+k*4,k===1?12:18,2,k===0?'#e48552':'#9ba3bd');
        line(x+11,155,x+15,145,D,3);line(x+12,154,x+16,145,'#508dc5');
        mug(x-25,151,coats[id]);
        if(!responding&&f===1)for(const dx of [-11,11]){
          soft(x+dx-5,128,11,10,4,D);soft(x+dx-3,130,7,6,2,furs[id]);
        }
      }
      for(const x of [159,465]){
        oval(x,153,13,7,D);oval(x,152,12,6,white);cookie(x-4,149);cookie(x+4,147);
      }
    });
  }
  function room(canvas,opts={}){
    prepare(opts);
    const scene=frame(opts),{time,roles,transfer,party}=scene;
    surface(canvas,W,H,()=>{
      c.drawImage(outside,0,0);sceneryMotion(time);c.drawImage(inside,0,0);
      const minute=opts.minute??20, hour=(opts.hour??(night?21:14))+minute/60;
      line(316,22,316+Math.sin(hour*Math.PI/6)*4,22-Math.cos(hour*Math.PI/6)*4,D,2);
      line(316,22,316+Math.sin(minute*Math.PI/30)*7,22-Math.cos(minute*Math.PI/30)*7,D);r(315,21,3,3,'#ca5943');
      if(!opts.meeting)for(const role of roles)if(transfer?.from!==role.id)actor(role,time);
      c.drawImage(desks,0,0);
      if(opts.meeting){drawMeeting(scene,opts.meeting.start);return}
      for(const role of roles)if(transfer?.from!==role.id)effects(role,scene);
      if(transfer)drawTransfer(scene);
      for(let i=0;i<24;i++){
        const x=(i*67+time*4)%(W-32)+15,y=19+(i*37+time*2)%140;
        if(Math.sin(time*2+i*21)>.38)glint(x,y,'#fff9c3da',i%3?0:1);
      }
      if(!scene.still&&party>=0&&party<3){
        for(let i=0;i<140;i++){
          const f=party*.55-i%8*.08;
          if(f<0)continue;
          r((i*57+Math.sin(time*5+i)*12+W)%W,H*f*f,2+i%3,2,[gold,'#fc6578','#75f6cb',white,'#7b89fc'][i%5]);
        }
      }
    });
  }
  function portrait(canvas,id,opts={}){
    const {time,roles}=frame(opts),role=roles[id];
    surface(canvas,64,64,()=>{
      glint(7,15,white,3);glint(56,7,white,2);
      animal(id,32,65,time,role.pose,false,role.accessory);
    });
  }
  function mini(canvas,id,opts={}){
    const {time,roles}=frame(opts),role=roles[id];
    surface(canvas,70,70,()=>{
      oval(35,64,26,4,'#27253e33');
      animal(id,35,65,time,role.pose,false,role.accessory);
      if(role.responding)heart(59,10);
      else if(role.kind==='waiting'||role.kind==='blocked'||role.kind==='external'){
        at(58-X[id]-30,13-82,()=>badge({...role,count:0},time));
      }
    });
  }
  // The header keeps all five desks on one row. Render the original sprites at
  // native pixel resolution, compressing only the legs under the tabletops.
  let stripFrame;
  function stripInterior(w,h,cell,wide){
    const wall=document.createElement('canvas'),view=document.createElement('canvas');
    const sill=round(h*.55),floor=h-23,panes=[];
    surface(wall,w,h,()=>{
      seed=743+variant;
      r(0,sill,w,h-sill,project===2?'#a26565':'#a45942');
      for(let x=0;x<w;x+=14){
        r(x,sill,2,floor-sill,rust);r(x+2,sill,2,floor-sill,'#e78e56');
      }
      for(let y=floor;y<h;y+=8){
        r(0,y,w,8,pick(['#f6b56d','#efa061','#eea665']));r(0,y,w,1,'#af6144');
        for(let x=-rnd(30);x<w;x+=42+rnd(35)){
          r(x,y,1,8,'#cc714a');r(x+2,y+1,32,1,'#ffd28d');
          r(x+7,y+5,8,1,'#e89051');r(x+22,y+4,14,1,'#ffcd80');
        }
      }
      plank(0,floor-5,w,6);
      for(let j=0;j<X.length;j++){
        const x=round(cell*j),end=round(cell*(j+1));
        // Alternate open sky with the project's landmark, clear of the large nameplates.
        const sw=Math.min(234,round(cell*1.12));
        const landmark=[369,409,376][project];
        const sx=j%2?landmark-round(sw*(wide ? .52 : .79)):105+j*3;
        panes.push({sx,sw,x,width:end-x});
        plank(x-3,0,7,sill+2);
        r(x+4,4,2,sill-4,'#43254546');
        poly('#fffbd226',x+12,5,x+27,5,x+6,sill-6,x+6,18);
        poly('#fffbd230',end-15,5,end-9,5,end-38,sill,end-44,sill);
      }
      plank(w-5,0,6,sill+2);
      plank(0,sill-1,w,7);r(0,sill+6,w,2,'#74434377');
      plank(0,0,w,6);r(0,6,w,2,'#592a4538');
      for(let j=0;j<=X.length;j++){
        const x=round(cell*j);
        vine(x+4,3,10+rnd(15));vine(x-5,3,9+rnd(8));
        if(cell>139){
          if(j%2)books(x-13,sill,4);
          else pot(x+5,sill,8,'#f5a05a');
          if(wide&&j)lamp(x-19,11);
        }
        if(decor&&j){
          for(let k=8;k<cell-8;k+=11){
            const y=6+round(Math.sin(Math.PI*k/cell)*5);
            r(x-k,y,2,4,rust);oval(x-k+1,y+4,2,2,pick([gold,pink,white,'#8ef8ca']));
          }
        }
      }
      if(night)r(0,0,w,h,'#231b5936');
    });
    return {wall,view,sill,panes,outside};
  }
  function strip(canvas,opts={}){
    prepare(opts);
    const width=Math.max(250,opts.width||canvas.clientWidth||1060),wide=width>=820;
    const h=wide?96:Math.max(118,Math.ceil(44800/width));
    const w=round(width*h/80),cell=w/X.length;
    if(stripFrame?.outside!==outside||stripFrame.wall.width!==w||stripFrame.wall.height!==h){
      stripFrame=stripInterior(w,h,cell,wide);
    }
    const {wall,view,sill,panes}=stripFrame;
    const scene=frame(opts),{time,roles,transfer}=scene;
    const center=i=>round((i+(wide ? .29 : .5))*cell);
    const top=wide?0:Math.max(0,round((h*.8-96)/2));
    surface(view,W,H,()=>{c.drawImage(outside,0,0);sceneryMotion(time)});
    surface(canvas,w,h,()=>{
      for(const p of panes)c.drawImage(view,p.sx,9,p.sw,72,p.x,0,p.width,sill);
      c.drawImage(wall,0,0);
      for(const role of roles){
        const x=X[role.id];
        at(center(role.id)-x,top-61,()=>{
          actor(role,time);
          c.drawImage(desks,x-52,90,104,53,x-52,90,104,53);
          c.drawImage(desks,x-52,143,104,28,x-52,143,104,13);
          effects(role,scene);
        });
      }
      if(transfer){
        const f=(time-transfer.start)/1.65,k=f*f*(3-2*f);
        const x=center(transfer.from)*(1-k)+center(transfer.to)*k;
        at(x,19-10*Math.sin(Math.PI*f),()=>{
          box(-10,-6,21,13,white,D,2);line(-8,-4,0,1,oak);line(0,1,8,-4,oak);
          soft(-2,-1,5,4,1,'#f46755');glint(-14,2,gold);
        },transfer.to<transfer.from);
      }
    });
  }
  return {W,H,X,seats,room,portrait,mini,icon,strip};
};
