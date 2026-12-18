"""Start a job, inspect cut candidates, extract poses, index approved images and pack takes."""
import argparse, os, shutil, subprocess
from common import *
import cv2 as cv
import numpy as np

def scan(source):
    # Adjacent changes are candidates only. A whip pan can be louder than a cut.
    cap=cv.VideoCapture(str(source))
    prev=None
    i=0
    changes=[]
    while True:
        ok,frame=cap.read()
        if not ok:break
        thumb=cv.resize(frame,(96,54),interpolation=cv.INTER_AREA)
        if prev is not None:changes.append(float(cv.absdiff(prev,thumb).mean()))
        i+=1
        prev=thumb
    cap.release()
    need(i>0,'无法解码源视频')
    out=[]
    for j,d in enumerate(changes):
        if d<14:continue
        near=changes[max(j-6,0):j+7]
        if d==max(changes[max(j-2,0):j+3]) and (d>2.2*max(1,np.median(near)) or d>=44):
            out.append(j+1)
    return i,[0]+out+[i]

def init(a):
    source=Path(a.video).resolve(strict=True)
    meta=probe(source)
    need(a.size>0 and a.size%2==0,'短边必须为正偶数')
    need(meta['sar'] in ('1:1','N/A'),'非方形像素，先按显示比例转为方形像素工作片')
    refs=[]
    for item in a.replace:
        need(len(item)>1 and item[0].strip(),'每个 --replace 应提供原片对象和一张以上替换参考图')
        refs.append((item[0], [still(f).resolve() for f in item[1:]]))
    need(len(set(x for x,_ in refs))==len(refs),'原片对象描述重复，请补充时间与位置')
    # Decode timestamps, since nominal and average rates alone do not prove CFR.
    stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','V:0',
        '-show_frames','-show_entries','frame=best_effort_timestamp_time','-of','json',str(source)]))
    pts=[float(f['best_effort_timestamp_time']) for f in stream['frames'] if 'best_effort_timestamp_time' in f]
    rate=Fraction(meta['rate'])
    need(pts and rate>0 and max(abs(t-pts[0]-i/float(rate)) for i,t in enumerate(pts))<max(.002,.15/float(rate)),
         '帧时间不均匀，请先规范为等时长 CFR 工作片并保留源文件')
    n,cuts=scan(source)
    need(len(pts)==n, '源视频解码帧数与时间戳数量不同')
    folder=Path(a.out).resolve()
    folder.mkdir(parents=True,exist_ok=False)
    os.chdir(folder)
    for name in ['refs','poses','fixed','takes','requests','private','raw','review','out']:
        Path(name).mkdir()
    Path('.gitignore').write_text('*\n')
    cast={}
    for index,(label,files) in enumerate(refs,1):
        key=f'T{index:02d}'
        paths=[]
        for j,path in enumerate(files,1):
            new=f'refs/{key}-{j:02d}{path.suffix.lower()}'
            shutil.copyfile(path,new)
            paths.append(new)
        cast[key]=dict(source=label,target='',refs=paths)
    w,h=output_size(meta,a.size)
    ratio=a.ratio or {(16,9):'16:9',(9,16):'9:16',(1,1):'1:1'}.get(
        (Fraction(w,h).numerator,Fraction(w,h).denominator),'adaptive')
    meta['frames']=n
    job=dict(source=str(source),source_hash=sha(source),**meta,objects=cast,
             size=[w,h],resolution=a.resolution or str(a.size)+'P',ratio=ratio)
    write('job.json',job)
    write('review/cuts.json',dict(candidate_boundaries=cuts,spans='[a,b), 0-based'))
    print('工作目录',folder,'帧数',n,'帧率',rate,'候选分界',cuts,'对象',list(cast))

def frames(a):
    job=read('job.json')
    nums=a.n
    need(nums==sorted(set(nums)) and nums[0]>=0 and nums[-1]<job['frames'],'抽帧序号超界、重复或非递增')
    need(not a.board or len(nums)==4,'四格拼图需要恰好四帧')
    key=tag(a.key)
    src=job['source']
    need(sha(src)==job['source_hash'],'原视频已变化')
    selector="select='"+'+'.join(f'eq(n,{x})' for x in nums)+"'"
    if a.board:
        w,h=job['width'],job['height']
        w,h=[max(2,round(i*384/max(w,h))*2) for i in (w,h)]
        out='poses/'+key+'.png'
        subprocess.run(ff('-i',src,'-vf',selector+f',scale={w}:{h}:flags=lanczos,tile=2x2',
                          '-frames:v',1,'-update',1,out),check=True)
        still(out)
    else:
        out='poses/'+key+'-%03d.png'
        subprocess.run(ff('-i',src,'-vf',selector,'-vsync',0,'-frames:v',len(nums),out),check=True)
        for i in range(1,len(nums)+1):still(out%i)
    write('poses/'+key+'.json',dict(frames=nums,board=a.board,path=out),True)
    print(out,nums)

def split(a):
    info=read('poses/'+tag(a.key)+'.json')
    need(info['board'],'请使用四格动作图对应的标识')
    # Export panels only. Semantic image changes are done by the image editor.
    p=still(a.image)
    with Image.open(p) as im:w,h=im.size
    bw,bh=w//2,h//2
    need(0<=a.edge<min(bw,bh)//3,'裁边值不合适')
    for k,n in enumerate(info['frames']):
        x,y=bw*(k%2)+a.edge,bh*(k//2)+a.edge
        f=f'fixed/{a.key}-{n:06d}.png'
        subprocess.run(ff('-i',p,'-vf',f'format=rgb24,crop={bw-2*a.edge}:{bh-2*a.edge}:{x}:{y}',
                          '-frames:v',1,'-update',1,f),check=True)
        print(str(n)+'='+f)

def pack(a):
    key=tag(a.key)
    views={}
    for item in a.view or []:
        need(len(item)>1 and item[0] not in views,'--view 需要对象及它的图片')
        views[item[0]]=item[1:]
    poses=[]
    for val in a.pose:
        n,sep,path=val.partition('=')
        need(sep and n.isdigit(),'动作图使用 帧号=fixed/图片名')
        poses.append([int(n),path])
    cfg=dict(ids=a.ids,views=views,poses=poses,duration=a.duration,action=a.action)
    take=Path('takes')/(key+'.json')
    dest=Path('requests')/(key+'.json')
    need(not dest.exists() and not (Path('private')/(key+'.json')).exists(),'该版本已经打包，换新任务名')
    write(take,cfg)
    doc=spec_for(read('job.json'),key)
    write(dest,doc,True)
    print('本地预览，尚未提交',dest)
    for i,m in enumerate(doc['request']['media'],1):print(i,m['url'])
    print(doc['request']['prompt'])

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(required=True)
    start=sub.add_parser('init')
    start.add_argument('video')
    start.add_argument('--out',required=True)
    start.add_argument('--replace',nargs='+',action='append',required=True)
    start.add_argument('--size',type=int,default=720)
    start.add_argument('--resolution')
    start.add_argument('--ratio')
    start.set_defaults(func=init)
    extract=sub.add_parser('frames')
    extract.add_argument('key')
    extract.add_argument('n',type=int,nargs='+')
    extract.add_argument('--board',action='store_true')
    extract.set_defaults(func=frames)
    clip=sub.add_parser('split')
    clip.add_argument('key')
    clip.add_argument('image')
    clip.add_argument('--edge',type=int,default=4)
    clip.set_defaults(func=split)
    shot=sub.add_parser('pack')
    shot.add_argument('key')
    shot.add_argument('--ids',nargs='+',required=True)
    shot.add_argument('--view',nargs='+',action='append')
    shot.add_argument('--pose',nargs='+',required=True)
    shot.add_argument('--duration',type=int,default=5)
    shot.add_argument('--action',required=True)
    shot.set_defaults(func=pack)
    a=p.parse_args()
    a.func(a)
if __name__=='__main__':cli(main)
