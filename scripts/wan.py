"""Image-only Wan3 transport. No network by default. Never retry a paid POST implicitly."""
from common import *
import argparse, shlex, time
from urllib.parse import urlsplit
import copy

API='https://www.aiveyrahub.com/external-api/ai/videos/wan/generations/async'
NEED_UPLOAD='请提供可用的文件上传服务。'

def credential():
    auth=os.environ.get('AIVEYRA_AUTHORIZATION','').strip()
    if not auth:
        cfg=Path(os.environ.get('HAPPY_SHOW_ENV') or Path.home()/'.config/aiveyra/wan3.env').expanduser()
        need(cfg.is_file(),'找不到本机鉴权配置，参见 references/setup.md')
        try:
            for row in cfg.read_text(encoding='utf-8-sig').splitlines():
                name,sep,value=row.strip().removeprefix('export ').partition('=')
                if name.strip()=='AIVEYRA_AUTHORIZATION' and sep:
                    auth=' '.join(shlex.split(value,comments=True))
                    break
        except (ValueError,UnicodeError):
            raise ValueError('本机鉴权文件格式无效') from None
    need(re.fullmatch(r'Basic [A-Za-z0-9+/=._-]+',auth),'需要完整的 Wan3 Basic 鉴权值')
    return auth

def media_url(value):
    need(isinstance(value,str) and not re.search(r'[\x00-\x20]',value),'文件地址无效')
    try:
        parsed=urlsplit(value)
        valid=(parsed.scheme in ('https','http') and parsed.hostname
               and parsed.username is None and parsed.password is None)
    except ValueError:
        valid=False
    need(valid,'文件地址无效')
    return value

def upload_service():
    endpoint=os.environ.get('HAPPY_SHOW_UPLOAD_URL','').strip()
    if not endpoint:raise SystemExit(NEED_UPLOAD)
    need(not re.search(r'[{}\[\]]',endpoint),'文件上传服务地址无效')
    return media_url(endpoint)

def receipt(digest):
    path=Path('private/media')/(digest+'.json')
    need(not path.parent.is_symlink() and not path.is_symlink(),'请检查本地图片回执目录')
    return path

def clean_env():
    return {k:v for k,v in os.environ.items() if k!='AIVEYRA_AUTHORIZATION'}

def request(args,stdin=None):
    r=subprocess.run(['curl','-q','--silent','--connect-timeout','15','--max-time','120',*args],
                     capture_output=True,input=stdin,env=clean_env())
    need(r.returncode==0,'网络操作失败，curl '+str(r.returncode))
    try:return json.loads(r.stdout)
    except (ValueError,UnicodeError):raise ValueError('服务未返回有效 JSON') from None

def service(suffix='',payload=None):
    opts=['-H','@-','-H','Content-Type: application/json']
    if payload is not None:opts+=['--data-binary',json.dumps(payload,ensure_ascii=False)]
    return request(opts+[API+suffix],('Authorization: '+credential()+'\n').encode())

def upload(path,expected):
    file=Path(path)
    data=file.read_bytes()
    need(hashlib.sha256(data).hexdigest()==expected,'图片在打包后已改变')
    index=receipt(expected)
    if index.exists():
        entry=read(index)
        return media_url(entry.get('url') if isinstance(entry,dict) else None)
    endpoint=upload_service()
    index.parent.mkdir(mode=0o700,exist_ok=True)
    r=request(['-F','file=@-;filename=still'+file.suffix.lower(),endpoint],data)
    need(isinstance(r,dict),'文件上传服务响应无效')
    value=r.get('url') or r.get('data')
    url=media_url(value.get('url') if isinstance(value,dict) else value)
    write(index,dict(url=url))
    return url

def output_url(obj):
    if isinstance(obj,str) and obj.startswith('https://'):return obj
    if isinstance(obj,list):return next((url for i in obj if (url:=output_url(i))),None)
    if isinstance(obj,dict):
        for k in ('videoUrl','video_url','videos','video','output','result','results','content','url','data'):
            if k in obj and (url:=output_url(obj[k])):return url

def download(url,key):
    need(url and url.startswith('https://') and not re.search(r'[\x00-\x20"\\]',url),'结果地址不合法')
    dest=Path('raw')/(key+'.mp4')
    temp=dest.with_suffix('.part')
    r=subprocess.run(['curl','-q','--silent','--fail','--location','--proto','=https',
        '--proto-redir','=https','--connect-timeout','15','--max-time','240','-o',str(temp),'--config','-'],
        input=('url = "'+url+'"\n').encode(),capture_output=True,env=clean_env())
    need(not r.returncode,'下载失败，请恢复轮询')
    meta=probe(temp)
    need(meta['duration']>0 and meta['width']>0,'结果不能解码')
    need(not dest.exists(),'本地直出已存在，请先核对文件')
    temp.replace(dest)
    return meta

def valid_id(tid):
    need(isinstance(tid,(str,int)) and re.fullmatch(r'[A-Za-z0-9_-]+',str(tid)),'没有可查询的任务编号')
    return str(tid)

def submit(key,doc,state):
    need(not Path('raw',key+'.mp4').exists(),'已有同名直出')
    credential()
    payload=copy.deepcopy(doc['request'])
    for m,digest in zip(payload['media'],doc['hashes']):
        m['url']=upload(m['url'],digest)
    # O_EXCL protects against duplicate charges. A crash after this point requires reconciliation.
    row=dict(state='unconfirmed',request_sha=sha(Path('requests',key+'.json')))
    write(state,row,exclusive=True)
    r=service(payload=payload)
    need(isinstance(r,dict) and str(r.get('code',200))=='200','提交未确认。请核查任务记录，禁止自动重发')
    data=r.get('data',r)
    tid=next((data[name] for name in ('taskId','task_id','id','jobId') if data.get(name)),None) if isinstance(data,dict) else data
    row.update(task=valid_id(tid),state='pending')
    write(state,row)

def run(key,a):
    state=Path('private')/(tag(key)+'.json')
    need(not state.parent.is_symlink() and not Path('raw').is_symlink(),'要求实际任务文件夹')
    doc=confirmed(key)
    if not (a.send or a.resume):
        print(key,'预览',len(doc['hashes']),'张静图',doc['request']['duration'],'秒',
              read(state)['state'] if state.exists() else '尚未提交')
        return
    if not state.exists():
        need(a.send,'本地没有对应任务，恢复操作不创建新任务')
        if any(not receipt(h).is_file() for h in doc['hashes']):
            upload_service()
        submit(key,doc,state)
    row=read(state)
    need(row['request_sha']==sha(Path('requests',key+'.json')),'请求与已提交版本不同')
    if row['state'] in ('failed','unconfirmed','saved'):
        print(key,row['state'])
        need(row['state']=='saved' and Path('raw',key+'.mp4').exists(),'请先核实该任务，未重复提交')
        return
    end=time.monotonic()+a.wait
    while True:
        r=service('/'+valid_id(row['task']))
        if isinstance(r,dict):
            data=r.get('data',r)
            if isinstance(data,dict):
                s=str(next((data[k] for k in ('status','taskStatus','task_status','state') if k in data),'')).lower()
                if s in ('failed','failure','error','cancelled','canceled'):
                    row['state']='failed'
                    write(state,row)
                    raise ValueError(key+' 生成失败，未重发')
                if s in ('completed','succeeded','success','done'):
                    result=download(output_url(data),key)
                    row.update(state='saved',result=result)
                    write(state,row)
                    print(key,'saved',result)
                    return
        if time.monotonic()>=end:
            print(key,'仍在等待，用 --resume 继续，不会再提交')
            return
        time.sleep(min(15,max(0,end-time.monotonic())))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('keys',nargs='+')
    group=p.add_mutually_exclusive_group()
    group.add_argument('--send',action='store_true',help='提交指定的新版本，已记录版本只查询')
    group.add_argument('--resume',action='store_true',help='仅恢复已有任务')
    p.add_argument('--wait',type=int,default=1200,help='每条等待秒数，0 只查一次')
    a=p.parse_args()
    for k in dict.fromkeys(a.keys):run(k,a)
if __name__=='__main__':cli(main)
