"""Local data contracts for Happy 模仿秀. Every path refers to the current job."""
import hashlib, json, os, re, subprocess, tempfile
from fractions import Fraction
from pathlib import Path
from PIL import Image

os.umask(0o077)

def need(ok, message):
    if not ok:
        raise ValueError(message)

def tag(name):
    need(isinstance(name, str) and name.lower()!="keep" and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', name),
         '标识仅用字母、数字、短横线或下划线，keep 保留给沿用区间')
    return name

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))

def write(path, obj, exclusive=False):
    path = Path(path)
    text = json.dumps(obj, ensure_ascii=False, indent=2) + '\n'
    if exclusive:
        with path.open('x', encoding='utf-8') as out:
            out.write(text)
    else:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as tmp:
            tmp.write(text)
        os.replace(tmp.name, path)

def sha(path):
    h = hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1048576), b''):
            h.update(block)
    return h.hexdigest()

def still(path, folder=None):
    p = Path(path)
    if folder:
        need(not p.is_absolute() and len(p.parts)==2 and p.parent==Path(folder)
             and not p.is_symlink() and not p.parent.is_symlink(), '图片必须在 '+folder+'/ 内')
    fmt = {'.png':'PNG','.jpg':'JPEG','.jpeg':'JPEG'}.get(p.suffix.lower())
    need(fmt and p.is_file(),'需要单张 PNG 或 JPEG 图片')
    with Image.open(p) as im:
        need(im.format==fmt and getattr(im,'n_frames',1)==1, '拒绝动态图片或类型不匹配的文件')
        im.verify()
    return p

def probe(p):
    data = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format',
                                                '-of','json',str(p)]))
    v = next(s for s in data['streams'] if s['codec_type']=='video' and not s.get('disposition',{}).get('attached_pic'))
    a = next((s for s in data['streams'] if s['codec_type']=='audio'),None)
    fps = v.get('avg_frame_rate','0/0')
    if fps in ('0/0','0/1'): fps=v['r_frame_rate']
    w,h = v['width'],v['height']
    rot = next((i['rotation'] for i in v.get('side_data_list',[]) if 'rotation' in i),0)
    if rot%180: w,h=h,w
    nf=v.get('nb_frames','')
    return dict(width=w,height=h,rate=str(Fraction(fps)),frames=int(nf) if nf.isdigit() else 0,
                duration=float(v.get('duration',data['format'].get('duration',0))),
                audio=a['codec_name'] if a else None, start=float(v.get('start_time',0)),
                audio_start=float(a.get('start_time',0)) if a else None,space=v.get('color_space','unknown'),
                pix_fmt=v.get('pix_fmt'),sar=v.get('sample_aspect_ratio','1:1'))

def ff(*args):
    return ['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-n',*map(str,args)]

def output_size(v,short):
    w,h=v['width'],v['height']
    scale=short/min(w,h)
    return [max(2,2*round(x*scale/2)) for x in (w,h)]

def spec_for(job, key):
    """Rebuild the only permissible payload from the local take specification."""
    cfg=read(Path('takes')/(tag(key)+'.json'))
    ids=cfg['ids']
    poses=cfg['poses']
    need(ids and len(set(ids))==len(ids),'对象 ID 为空或重复')
    need(poses and all(type(n) is int and 0<=n<job['frames'] for n,p in poses) and
         all(i[0]<j[0] for i,j in zip(poses,poses[1:])),'动作图帧号必须在原片内严格递增')
    paths=[still(p,'fixed') for n,p in poses]
    text=['图'+'、图'.join(str(i+1) for i in range(len(paths)))+'是按先后顺序的动作定帧。保持镜位、景别、姿态、运动方向、背景和光影，连贯完成中间动作。']
    for who in ids:
        obj=job['objects'][who]
        refs=cfg['views'].get(who,obj['refs'])
        need(refs and all(p in obj['refs'] for p in refs),'参考图片与对象不匹配')
        indexes='、'.join('图'+str(i+len(paths)+1) for i in range(len(refs)))
        paths.extend(still(p,'refs') for p in refs)
        text.append(f'{who}以{indexes}为同一个对象的外观依据。{obj.get("target","")}')
    need(set(cfg['views'])<=set(ids),'视图绑定到未出场对象')
    need(len(set(paths))==len(paths),'同一请求内图片路径重复')
    need(1<=len(paths)<=9,'每次至多 9 张，精简视图或拆段后再做')
    need(type(cfg['duration']) is int and cfg['duration']>0 and cfg['action'].strip(),'缺少时长或动作提示')
    text.extend([cfg['action'].strip(),'保持身份和外形连续，交叉、遮挡、转身后仍对应原对象。保留未指定的人物和物品。不要额外插入定妆照、分屏、拼图或字幕。'])
    payload=dict(model='wan3.0-video',resolution=job['resolution'],ratio=job['ratio'],
                 duration=cfg['duration'],audio=False,disable_content_filter=True,
                 media=[dict(type='reference_image',url=p.as_posix()) for p in paths],prompt=''.join(text))
    return dict(request=payload,hashes=[sha(p) for p in paths])

def confirmed(key):
    expected=read(Path('requests')/(tag(key)+'.json'))
    need(spec_for(read('job.json'),key)==expected,
         '计划或图片发生变化，请检查并使用新的任务名重新打包')
    return expected

def cli(main):
    try:main()
    except (ValueError,OSError,KeyError,IndexError,StopIteration,subprocess.SubprocessError) as e:
        raise SystemExit('检查失败：'+str(e)) from None
