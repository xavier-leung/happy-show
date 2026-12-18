"""Portable Codex installation and offline checks. Does not upload files or invoke a model."""
import argparse, sys, os, shutil, subprocess, tempfile, venv
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
HOME=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').expanduser()
VENV=Path(os.environ.get('HAPPY_SHOW_VENV') or HOME/'envs/happy-show').expanduser()
VP=VENV/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
FILES=['SKILL.md','agents/openai.yaml','references/setup.md','references/run.md',
       'references/direction.md','scripts/common.py','scripts/prepare.py',
       'scripts/finish.py','scripts/wan.py','scripts/setup.py']

def install():
    dest=HOME/'skills'/'happy-show'
    if dest.is_symlink():raise SystemExit('目标是符号链接，未覆盖')
    if dest.exists():
        if all((dest/f).is_file() and (dest/f).read_bytes()==(ROOT/f).read_bytes() for f in FILES):
            print('已安装同一版本',dest)
            return
        raise SystemExit('已存在不同版本。先核对内容并备份，未覆盖。')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix='.happy-stage-') as td:
        stage=Path(td)/'happy-show'
        for f in FILES:
            (stage/f).parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(ROOT/f,stage/f)
        if dest.exists() or dest.is_symlink():raise SystemExit('目标已变化，停止安装')
        stage.rename(dest)
    print('已安装',dest)

def dependencies():
    if not VP.is_file():
        if VENV.exists() and any(VENV.iterdir()): raise SystemExit('虚拟环境目录非空且无解释器')
        venv.create(VENV,with_pip=True)
    if not (VENV/'pyvenv.cfg').is_file(): raise SystemExit('仅在独立虚拟环境安装依赖')
    subprocess.run([str(VP),'-m','pip','install','numpy>=1.23','opencv-python-headless>=4.7','Pillow>=9.5'],check=True)

def interpreter():
    # Only the optional last candidate is tied to another locally installed program.
    # It supplies Python libraries, never a video backend.
    candidates=[os.environ.get('HAPPY_SHOW_PYTHON'),str(VP),sys.executable,
                str(Path.home()/'.local/share/rea-video/venv/bin/python')]
    for path in dict.fromkeys(candidates):
        if not path: continue
        exe=Path(path).expanduser()
        if not exe.is_absolute() or not exe.is_file():continue
        try:
            r=subprocess.run([str(exe),'-c','import sys,cv2,numpy,PIL;sys.exit(sys.version_info<(3,9))'],
                             capture_output=True,timeout=30)
        except (OSError,subprocess.TimeoutExpired):continue
        if r.returncode==0:return str(exe)

def check():
    print('Python',sys.version.split()[0])
    tools={k:bool(shutil.which(k)) for k in ['ffmpeg','ffprobe','curl']}
    if tools['ffmpeg']:
        r=subprocess.run(['ffmpeg','-hide_banner','-encoders'],capture_output=True)
        tools['libx264']=b'libx264' in r.stdout
    print('工具',tools)
    available=interpreter()
    if available: print('可用解释器',available)
    if not available: print('缺少图像依赖。可以运行 setup.py --deps 安装到独立环境。')
    key=bool(os.environ.get('AIVEYRA_AUTHORIZATION','').strip())
    location=Path(os.environ.get('HAPPY_SHOW_ENV') or Path.home()/'.config/aiveyra/wan3.env').expanduser()
    print('鉴权来源', '进程环境' if key else '已找到本机配置文件' if location.is_file() else '未配置，仍可本地预览')
    print('正式生成需要可用的文件上传服务。')
    print('本检查不会验证远端权限、发起付费请求或下载素材。')
    return available and all(tools.values())

def main():
    if sys.version_info<(3,9):raise SystemExit('需要 Python 3.9 或更高版本')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--install',action='store_true',help='安装到当前用户的 Codex 技能目录')
    p.add_argument('--deps',action='store_true',help='联网安装 Python 依赖到独立环境')
    p.add_argument('--check',action='store_true',help='检查本地工具，依赖缺失时返回非零')
    p.add_argument('--python',action='store_true',help='输出已具备依赖的 Python 路径')
    a=p.parse_args()
    if a.python:
        path=interpreter()
        if path is None:raise SystemExit('找不到可用解释器，请运行 setup.py --deps')
        print(path)
        return
    if a.install:install()
    if a.deps:dependencies()
    if not check() and a.check:raise SystemExit(2)
if __name__=='__main__':main()
