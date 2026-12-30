#!/usr/bin/env python3
"""Remove only an unmodified BookScout systemd installation (Ubuntu 2.0-3.4)."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

UNIT="bookscout.service"
BASE=Path("/opt/bookscout")
CONF=Path("/etc/bookscout")
SERVICE=Path("/etc/systemd/system")/UNIT
ENABLE=SERVICE.parent/"multi-user.target.wants"/UNIT
STATE=Path("/var/lib/bookscout")
PRIVATE=Path("/var/lib/private/bookscout")
RUNTIME=Path("/run/bookscout")
LOCK=Path("/run/bookscout-install.lock")
DIGESTS={
    "3c46af32c8b0736f33f8791f6052bb21c498740256bf70c4bb6c7c82062b66dd",
    "071c526482fbe8aafa85af7626c70c11df9893b586a090315e6616594c7d275e",
}
LAUNCH="64d8c1ec180dea954e4ff0672abbe99889f60a13f3c715133cae9e8924a4a8d3"
CODE={"bot.py","downloads.py","launch.py","sources.py","requirements.txt"}
DATA={"catalog.sqlite3"+suffix for suffix in ("","-wal","-shm","-journal")}
STOP_LINKS=("RequiredBy","RequisiteOf","BoundBy","ConsistsOf","PropagatesStopTo",
            "OnFailure","OnSuccess","TriggeredBy","DropInPaths")

def check(ok,why):
    if not ok:
        raise SystemExit("已中止 · "+why)

def ctl(*args):
    return subprocess.run(["/usr/bin/systemctl",*args],check=True,timeout=60,
               stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,text=True,
               env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"}).stdout.strip()

def status():
    keys=("LoadState","Id","FragmentPath","ActiveState","MainPID","NeedDaemonReload",*STOP_LINKS)
    return dict(line.split("=",1) for line in ctl("show","--property="+",".join(keys),UNIT).splitlines() if "=" in line)

def fingerprint(p):
    check(not p.is_symlink() and p.is_file() and p.stat().st_uid==0 and not p.stat().st_mode & 0o022,
          "文件权限或类型异常 "+str(p))
    return hashlib.sha256(p.read_bytes()).hexdigest()

def allowed(p,names):
    if not p.exists():
        return
    check(p.is_dir() and not p.is_symlink(),"不是预期的目录 "+str(p))
    for f in p.iterdir():
        check(f.name in names and not f.is_symlink() and f.is_file(),"发现非预期文件，已保留 "+str(p))

def preflight():
    for path in (BASE,CONF,SERVICE,ENABLE,PRIVATE,STATE,RUNTIME,LOCK):
        check(path.parent.resolve()==path.parent,"上级目录重定向 "+str(path))
        if path not in (ENABLE,STATE):
            check(not path.is_symlink(),"意外的软链接 "+str(path))
    if STATE.is_symlink():
        check(STATE.resolve()==PRIVATE,"状态目录指向其他位置")
    if os.path.lexists(ENABLE):
        check(ENABLE.is_symlink() and ENABLE.resolve()==SERVICE,"开机启动项指向其他服务")
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount=line.split()[4]
        for p in (BASE,CONF,PRIVATE,STATE,RUNTIME,SERVICE,ENABLE):
            check(not (mount==str(p) or mount.startswith(str(p)+"/")),"目录中存在其他挂载 "+str(p))
    check(fingerprint(SERVICE) in DIGESTS,"服务文件不匹配")
    check(fingerprint(BASE/"launch.py")==LAUNCH,"程序与原版不匹配")
    for p in (BASE,CONF):
        if p.exists():
            check(p.stat().st_uid==0 and not p.stat().st_mode & 0o022,"目录权限异常 "+str(p))
    allowed(CONF,{"token","owner"})
    allowed(PRIVATE,DATA)
    if not STATE.is_symlink():
        allowed(STATE,DATA)
    allowed(RUNTIME,{"ready","indexed"})
    for p in BASE.iterdir():
        if re.fullmatch(r"\.backup-(?:2\.[01x]|previous)-[a-z0-9_]{8}",p.name):
            allowed(p,CODE|{UNIT})
        elif p.name in CODE:
            check(p.is_file() and not p.is_symlink(),"程序文件异常")
        else:
            check(p.name in {"venv","shelf","__pycache__"} and p.is_dir() and not p.is_symlink(),
                  "发现额外文件，已保留 "+str(p))
    info=status()
    check(info.get("Id")==UNIT and info.get("LoadState")=="loaded" and
          info.get("FragmentPath")==str(SERVICE) and info.get("NeedDaemonReload")=="no",
          "systemd 加载的服务不匹配")
    check(not any(info.get(k) for k in STOP_LINKS),"发现额外配置或其他服务依赖，未停止服务")

def remove():
    paths=(BASE,CONF,SERVICE,ENABLE,STATE,PRIVATE,RUNTIME)
    only_shelf=(BASE.is_dir() and not BASE.is_symlink() and
                set(BASE.iterdir())=={BASE/"shelf"})
    if not any(os.path.lexists(p) for p in paths[1:]) and (not os.path.lexists(BASE) or only_shelf):
        check(status().get("LoadState")=="not-found","有其他同名服务")
        print("未找到已安装的 BookScout。"+("个人书架已保留。" if only_shelf else ""))
        return
    preflight()
    ctl("stop",UNIT)
    info=status()
    if info.get("ActiveState")=="failed":
        ctl("reset-failed",UNIT)
        info=status()
    check(info.get("ActiveState")=="inactive" and info.get("MainPID")=="0","进程仍在运行，未删除")
    preflight()
    ENABLE.unlink(missing_ok=True)
    if STATE.is_symlink():
        STATE.unlink()
    for folder in (RUNTIME,STATE,PRIVATE,CONF):
        if folder.exists():
            for f in folder.iterdir():
                f.unlink()
            folder.rmdir()
    shelf=BASE/"shelf"
    keep=shelf.exists() and any(shelf.iterdir())
    for p in list(BASE.iterdir()):
        if keep and p==shelf:
            continue
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    if not keep:
        BASE.rmdir()
    SERVICE.unlink()
    ctl("daemon-reload")
    check(status().get("LoadState")=="not-found","systemd 仍有同名服务")
    check(not any(os.path.lexists(p) for p in paths[1:]),"检测到残留，请检查")
    check((keep and set(BASE.iterdir())=={shelf}) or not BASE.exists(),"检测到额外文件")
    print("✅ BookScout 已卸载并核验。")
    if keep:
        print("个人书籍已保留在 "+str(shelf))

def main():
    check(os.geteuid()==0,"需要 sudo")
    fd=os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        remove()
        LOCK.unlink(missing_ok=True)
    finally:
        os.close(fd)

if __name__=="__main__":
    try:
        main()
    except (OSError,RuntimeError,subprocess.SubprocessError) as exc:
        sys.exit("卸载未完成 · "+str(exc))
