"""Find possible motion anchors, conform individual generated takes and check the result."""
from common import *
import argparse, csv, html
import numpy as np
import cv2 as cv

def small(im):
    need(im is not None,'图像无法解码')
    rgb=cv.resize(im,(112,64),interpolation=cv.INTER_AREA).astype('float32')
    y=rgb@np.float32([.11,.59,.30])
    return np.stack([y,rgb[:,:,0]-rgb[:,:,2],np.diff(y,axis=1,append=y[:,-1:]),
                     np.diff(y,axis=0,append=y[-1:])],axis=2)

def raw(k):return Path('raw')/(tag(k)+'.mp4')

def proxy(k):
    cap=cv.VideoCapture(str(raw(k)))
    arr=[]
    while True:
        ok,x=cap.read()
        if not ok:break
        arr.append(small(x))
    cap.release()
    need(len(arr)>0,'找不到有效直出 '+k)
    return np.array(arr)

def match(args):
    for k in args.keys:
        y=proxy(k)
        poses=read('takes/'+k+'.json')['poses']
        report={}
        for frame,path in poses:
            target=small(cv.imdecode(np.fromfile(path,dtype=np.uint8),cv.IMREAD_COLOR))
            cost=(np.minimum(abs(y-target),np.float32([55,38,27,27]))@np.float32([1,.4,.46,.46])).mean((1,2))
            rows=[]
            for _ in range(3):
                i=int(cost.argmin())
                if not np.isfinite(cost[i]):break
                rows.append([i,round(float(cost[i]),2)])
                cost[max(i-9,0):i+10]=np.inf
            report[frame]=rows
            print(k,frame,rows)
        write('review/'+k+'-match.json',report)

def sample(k,start,end,points):
    # Pin exact action anchors. Within each interval prefer regular motion and avoid near duplicates.
    need(points and points[0][0]==start and points[-1][0]==end-1,'首尾节点需准确覆盖剪入区间')
    y=proxy(k)[:,3:-3,3:-3,0]
    need(all(type(a) is int and type(b) is int and 0<=b<len(y) for a,b in points),'节点无效或直出帧越界')
    seq=[points[0][1]]
    for (a,u),(b,v) in zip(points,points[1:]):
        count=b-a
        need(count>0 and v-u>=count,'节点顺序错误或直出帧不足。扩展可用范围、换直出或重拆分段')
        delta=abs(np.diff(y[u:v+1],axis=0)).mean((1,2))
        rhythm=np.r_[0,np.cumsum(np.clip((delta-.45)/max(1,np.median(delta)),0,2.5)**.7)]
        ix=np.arange(len(rhythm));step=(v-u)/count
        choices=np.arange(1,min(len(ix),int(np.ceil(step))+4))[:,None]
        prior=ix[None,:]-choices
        speed=(rhythm[-1]/count)
        penalty=(rhythm[None,:]-rhythm[prior]-speed)**2+.06*(choices-step)**2
        penalty+=3*(rhythm[None,:]-rhythm[prior]<.15)
        penalty[prior<0]=np.inf
        score=np.full(len(ix),np.inf);score[0]=0
        links=[]
        for f in range(1,count+1):
            total=score[prior]+penalty
            links.append(ix-total.argmin(axis=0)-1)
            score=total.min(axis=0)+.32*(ix-f*step)**2
        path=[v-u]
        for prev in reversed(links):path.append(int(prev[path[-1]]))
        need(path[-1]==0,'未找到单调选帧路径')
        seq.extend(u+j for j in reversed(path[:-1]))
    return seq

def plan(job,items):
    need(isinstance(items,list) and items,'需要剪辑计划数组')
    cur=0
    spans=[]
    for row in items:
        a,b=row['span']
        need(type(a) is int and type(b) is int and a==cur<b<=job['frames'],'剪辑表有空档、重叠或越界')
        cur=b
        k=row['take']
        if k!='keep':tag(k)
        if k=='keep':
            need(row.get('reason','').strip() and not ('frames' in row or 'points' in row),
                 '沿用原片须确认无待替换对象并写明原因')
            ids=list(range(a,b));fps=Fraction(job['rate'])
        else:
            info=probe(raw(k))
            fps=Fraction(info['rate'])
            need(('frames' in row)!=('points' in row),'每条直出只选 points 或 frames 之一')
            ids=row['frames'] if 'frames' in row else sample(k,a,b,row['points'])
            need(len(ids)==b-a and all(type(i) is int and i>=0 for i in ids) and
                all(x<y for x,y in zip(ids,ids[1:])),'选帧数量不符或未严格递增')
            need(not info['frames'] or ids[-1]<info['frames'],'直出帧越界')
        speed=(ids[-1]-ids[0]+1)/float(fps)*float(Fraction(job['rate']))/(b-a)
        spans.append(dict(span=[a,b],take=k,frames=ids,rate=str(fps),speed=round(speed,4),
                          note=row.get('note',row.get('reason','')),points=row.get('points',[])))
        print(k,a,b,'输入',ids[0],ids[-1],'选用',len(ids),'平均倍速',round(speed,3))
    need(cur==job['frames'],'未覆盖完整时间线')
    return spans

def scale(w,h,space):
    matrix={'bt709':'bt709','bt470bg':'bt601','smpte170m':'bt601'}.get(space,'bt601')
    return (f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:'
            f'in_color_matrix={matrix}:out_color_matrix=bt709:out_range=tv,'
            f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p')

def stream_segment(j,s,pipe):
    w,h=j['size']
    size=w*h*3//2
    f=j['source'] if s['take']=='keep' else raw(s['take'])
    start=s['frames'][0];last=s['frames'][-1]
    vf=f'trim=start_frame={start}:end_frame={last+1},'+scale(w,h,probe(f)['space'])
    dec=subprocess.Popen(ff('-i',f,'-an','-vf',vf,'-vsync',0,'-f','rawvideo','pipe:1'),stdout=subprocess.PIPE)
    try:
        selected=set(s['frames'])
        for i in range(start,last+1):
            buf=dec.stdout.read(size)
            need(len(buf)==size,'直出解码提前结束')
            if i in selected:pipe.write(buf)
        need(not dec.stdout.read(1) and dec.wait()==0,'解码失败')
    finally:
        if dec.poll() is None:dec.kill()
        dec.wait()

def audio_hash(p):
    return subprocess.check_output(ff('-i',p,'-map','0:a:0','-c:a','copy','-f','hash','-hash','sha256','-')).decode().strip()

def report(job,spans,d,compare):
    esc=html.escape
    fps=float(Fraction(job['rate']))
    with (d/'frames.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['成片帧','成片秒','片段','素材标识','素材内帧','素材秒','段内平均倍速'])
        for part,s in enumerate(spans,1):
            for n,i in enumerate(s['frames'],s['span'][0]):
                writer.writerow([n,round(n/fps,6),part,s['take'],i,round(i/float(Fraction(s['rate'])),6),s['speed']])
    doc=['''<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Happy 模仿秀 · 制作记录</title><style>body{background:#11181f;color:#ebf2f7;font:16px/1.8 system-ui;max-width:1120px;margin:4% auto;padding:0 4%}a{color:#96d9ed}video{max-width:100%;max-height:68vh}img{display:block;width:100%;height:140px;object-fit:contain}figure{margin:0}figcaption{font-size:13px}.pics{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:14px}section{border-top:1px solid #567;padding:12px 0}pre{white-space:pre-wrap;word-break:break-all}td,th{padding:5px 12px;border-bottom:1px solid #345;text-align:left;white-space:nowrap}</style><h1>Happy 模仿秀</h1>
<video controls preload="metadata" src="final.mp4"></video>''']
    if compare:doc.append('<p><a href="compare.mp4">上原片、下成片 · 查看同步对比</a></p>')
    doc.append(f'<p>成片 {job["frames"]} 帧，{fps:.5g} 帧/秒。起止帧均包含，素材帧号在每条直出内从 0 计。平均倍速 = 素材所覆盖秒数 ÷ 剪入秒数。<a href="frames.csv">逐帧表</a></p>')
    doc.append('<div style="overflow:auto"><table><tr><th>成片区间（秒）</th><th>成片帧</th><th>任务</th><th>素材帧</th><th>选用</th><th>平均倍速</th></tr>')
    used={}
    for s in spans:
        a,b=s['span'];k=s['take'];ids=s['frames']
        link='沿用原片' if k=='keep' else f'<a href="#job-{k}">{k}</a>'
        doc.append(f'<tr><td>{a/fps:.3f}–{b/fps:.3f}</td><td>{a}–{b-1}</td><td>{link}</td><td>{ids[0]}–{ids[-1]}</td><td>{len(ids)}</td><td>{s["speed"]:.2f}×</td></tr>')
        if k!='keep':used.setdefault(k,[]).append(s)
    doc.append('</table></div>')
    for k,rows in used.items():
        doc.append(f'<section id="job-{k}"><h2>{k}</h2><video controls muted preload="none" src="../../raw/{k}.mp4"></video>')
        for s in rows:doc.append(f'<p>{s["span"][0]}–{s["span"][1]-1}　{esc(s["note"])}</p>')
        p=Path('requests',k+'.json')
        if p.exists():
            req=confirmed(k)['request']
            doc.append('<div class="pics">')
            for idx,m in enumerate(req['media'],1):
                url=esc(Path(m['url']).as_posix())
                doc.append(f'<figure><a href="../../{url}"><img loading="lazy" alt="图{idx}" src="../../{url}"></a><figcaption>图 {idx} · {url}</figcaption></figure>')
            doc.append('</div><p>'+esc(req['prompt'])+'</p><details><summary>请求参数（图片路径相对于任务目录）</summary><pre>'+esc(json.dumps(req,ensure_ascii=False,indent=2))+'</pre></details>')
        doc.append('</section>')
    doc.append('</html>')
    (d/'index.html').write_text('\n'.join(doc),encoding='utf-8')

def render(a):
    j=read('job.json')
    need(sha(j['source'])==j['source_hash'],'原片已经变化')
    if j['audio_start'] is not None:
        need(abs(j['start']-j['audio_start'])<.05,'原片音画起点有偏移，请在独立工作片中保留偏移后再剪')
    spans=plan(j,read(a.edit))
    for k in {s['take'] for s in spans if s['take']!='keep'}:
        if Path('requests',k+'.json').exists(): confirmed(k)
    if a.check:return
    d=Path('out')/tag(a.version)
    d.mkdir(exist_ok=False)
    write(d/'timeline.json',spans)
    w,h=j['size']
    dest=d/'final.mp4'
    codec=['-c:v','libx264','-crf','15','-preset','fast','-color_primaries','bt709','-color_trc','bt709',
           '-colorspace','bt709','-pix_fmt','yuv420p','-movflags','+faststart']
    audio=['-c:a','aac','-b:a','192k'] if a.aac else ['-c:a','copy']
    enc=subprocess.Popen(ff('-f','rawvideo','-pix_fmt','yuv420p','-s',f'{w}x{h}','-framerate',j['rate'],
        '-i','pipe:0','-i',j['source'],'-map','0:v:0','-map','1:a:0?','-map_metadata','-1',*codec,*audio,dest),stdin=subprocess.PIPE)
    try:
        for s in spans:stream_segment(j,s,enc.stdin)
        enc.stdin.close()
        need(enc.wait()==0,'封装失败，请检查音轨兼容性')
    finally:
        if enc.poll() is None:enc.kill()
        enc.wait()
    results={}
    for kind in (['final','compare'] if not a.no_compare else ['final']):
        f=d/(kind+'.mp4')
        if kind=='compare':
            vf='[0:v]setpts=PTS-STARTPTS,'+scale(w,h,j['space'])+'[o];[1:v]setpts=PTS-STARTPTS[f];[o][f]vstack=inputs=2:shortest=1[v]'
            subprocess.run(ff('-i',j['source'],'-i',dest,'-filter_complex',vf,'-map','[v]','-map','1:a:0?',
                *codec,'-c:a','copy','-r',j['rate'],f),check=True)
        meta=probe(f)
        need(meta['frames']==j['frames'] and Fraction(meta['rate'])==Fraction(j['rate']) and
             (meta['width'],meta['height'])==(w,h*(1 if kind=='final' else 2)),'输出帧数、帧率或尺寸不符')
        need(bool(meta['audio'])==bool(j['audio']) and abs(meta['duration']-j['duration'])<=1/float(Fraction(j['rate']))+.003,
             '声轨或时长不符')
        if j['audio'] and not a.aac:
            meta['audio_hash']=audio_hash(f)
            need(meta['audio_hash']==audio_hash(j['source']),'音轨数据哈希不一致')
        subprocess.run(ff('-xerror','-i',f,'-f','null','-'),check=True)
        results[kind]=meta
    write(d/'verified.json',results)
    report(j,spans,d,not a.no_compare)
    print('输出已检查',d.resolve())

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(required=True)
    m=sub.add_parser('match')
    m.add_argument('keys',nargs='+')
    m.set_defaults(func=match)
    e=sub.add_parser('render')
    e.add_argument('edit')
    e.add_argument('--version',default='v1')
    e.add_argument('--check',action='store_true',help='仅计算和校验剪辑表')
    e.add_argument('--no-compare',action='store_true')
    e.add_argument('--aac',action='store_true',help='明确改为 AAC 转码，默认直接复制')
    e.set_defaults(func=render)
    a=p.parse_args()
    a.func(a)
if __name__=='__main__':cli(main)
