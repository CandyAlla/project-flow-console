#!/usr/bin/env python3
"""Motion accents on supplied video pixels; output four internal silent shots only."""
from pathlib import Path
import subprocess, json, hashlib, sys
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parent.parent
SOURCE=ROOT/'audio/4431D51E-B491-4F59-8C5D-15F08B96068D/4431D51E-B491-4F59-8C5D-15F08B96068D.mp4'
OUT=ROOT/'video/motion-v8'; STILL=ROOT/'stills/motion-v8'
class Graph:
 def __init__(self,start,end):
  self.parts=[f'[0:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,setsar=1[v0]'];self.label='v0';self.n=0
 def zoom(self,box,start,duration,amount):
  x,y,w,h=box;self.n+=1;n=self.n
  s=f'(1+{amount}*pow(sin(PI*clip((t-{start})/{duration},0,1)),2))'
  self.parts += [f'[{self.label}]split[b{n}][c{n}]',f'[c{n}]crop={w}:{h}:{x}:{y},scale=w=\'2*trunc({w}*{s}/2)\':h=\'2*trunc({h}*{s}/2)\':eval=frame:flags=lanczos[z{n}]',f'[b{n}][z{n}]overlay=x=\'{x+w/2}-overlay_w/2\':y=\'{y+h/2}-overlay_h/2\':enable=\'between(t,{start},{start+duration})\':eof_action=pass[v{n}]'];self.label=f'v{n}'
 def ring(self,x,y,start):
  self.n+=1;n=self.n
  a="if(between(hypot(X-64,Y-64),12+66*T,15+66*T),180*max(0,1-T/0.42),0)"
  self.parts += [f"color=c=black@0:s=128x128:r=30:d=0.433333,format=rgba,geq=r=33:g=92:b=69:a='{a}',setpts=PTS+{start}/TB[r{n}]",f"[{self.label}][r{n}]overlay=x={x-64}:y={y-64}:enable='between(t,{start},{start+0.433333})':eof_action=pass:repeatlast=0[v{n}]"];self.label=f'v{n}'
 def dim(self,box,start,end,opacity):
  self.n+=1;n=self.n;x,y,w,h=box
  self.parts.append(f"[{self.label}]drawbox=x={x}:y={y}:w={w}:h={h}:color=0x222C2B@{opacity}:t=fill:enable='between(t,{start},{end})'[v{n}]");self.label=f'v{n}'
 def done(self):
  self.parts.append(f'[{self.label}]format=yuv420p[out]');return ';\n'.join(self.parts)
def render(which):
 configs={1:(0,207),2:(207,387),3:(387,544),5:(886,1017)}
 start,end=configs[which];g=Graph(start,end);events=[]
 if which==1:
  g.zoom((60,380,500,232),0.8,0.7,0.06);events.append('Original question panel: one 6% soft pulse at 0.8s')
  for t,y in [(0.6,968),(1.2,1056),(1.8,880)]:g.ring(315,y,t)
  g.zoom((64,426,388,160),137/30,0.7,0.08);events.append('10 requests: 8% pulse at original pop SFX')
 elif which==2:
  for global_t,box in [(9,(70,442,148,94)),(9.8,(256,442,148,94)),(10.7,(442,442,148,94)),(11.6,(628,442,114,94))]:
   t=global_t-start/30;g.zoom(box,t,0.5,0.08)
  events.append('Four original step states gently pulse at their existing switch times; no new states')
 elif which==3:
  for global_t,y in [(12.9,880),(13.8,968),(14.7,1056),(15.6,880)]:g.ring(315,y,global_t-start/30)
  g.zoom((64,322,620,266),16.6-start/30,0.7,0.035)
  events.append('Selection click ripples follow existing task changes; question receives 3.5% emphasis')
 else:
  g.zoom((64,325,260,110),0,0.7,0.06)
  g.zoom((76,790,880,610),0.8,2.6,0.018)
  events.append('Existing follow text 6% pulse and brand panel 1.8% slow breath, then settle')
 name=f'shot-{which:02d}-motion';fg=STILL/(name+'-filters.txt');fg.write_text(g.done())
 out=OUT/(name+'.mp4')
 cmd=['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(SOURCE),'-filter_complex_script',str(fg),'-map','[out]','-an','-frames:v',str(end-start),'-r','30','-c:v','libx264','-preset','fast','-crf','18','-threads','3','-pix_fmt','yuv420p','-movflags','+faststart',str(out)]
 subprocess.run(cmd,check=True)
 return dict(file=str(out.relative_to(ROOT)),startFrame=start,endFrame=end,frames=end-start,duration=(end-start)/30,events=events)
if __name__=='__main__':
 OUT.mkdir(parents=True,exist_ok=True);STILL.mkdir(parents=True,exist_ok=True)
 with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(render,[int(v) for v in sys.argv[1:]] or [1,2,3,5]))
 (STILL/'render-report-root.json').write_text(json.dumps({'source':str(SOURCE.relative_to(ROOT)),'source_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),'scope':'Four internal video shots only. Existing burned captions preserved; no audio or full episode rendered.','shots':results},ensure_ascii=False,indent=2)+'\n')
 print(json.dumps(results,indent=2))
