#!/usr/bin/env python3

from __future__ import annotations
import argparse, collections, datetime, importlib.metadata, importlib.util, json
import os, shutil, stat, subprocess, sys
from pathlib import Path

VERSION = '1.0'
MIB = 1024**2
GIB = 1024**3
SKIP_TAGS = {0xA0000003, 0xA000000C}

def fmt(n):
    return f'{n/MIB:,.2f} MiB ({n/GIB:,.3f} GiB)'

def is_link(p):
    s = p.lstat()
    return stat.S_ISLNK(s.st_mode) or getattr(s, 'st_reparse_tag', 0) in SKIP_TAGS

def inside(p, root):
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False

def walk(root, errors):

    try:
        if is_link(root):
            errors.append(f'Link skipped: {root}')
            return
        if root.is_file():
            yield root, root.stat().st_size
            return
        if not root.is_dir():
            return
        stack = [root]
        while stack:
            folder = stack.pop()
            try:
                with os.scandir(folder) as entries:
                    for e in entries:
                        p = Path(e.path)
                        try:
                            s = e.stat(follow_symlinks=False)
                            if stat.S_ISLNK(s.st_mode) or getattr(s, 'st_reparse_tag', 0) in SKIP_TAGS:
                                continue
                            if stat.S_ISDIR(s.st_mode):
                                stack.append(p)
                            elif stat.S_ISREG(s.st_mode):
                                yield p, s.st_size
                        except OSError as exc:
                            errors.append(f'{p}: {exc}')
            except OSError as exc:
                errors.append(f'{folder}: {exc}')
    except OSError as exc:
        errors.append(f'{root}: {exc}')

def snapshot(root, errors):
    return list(walk(root, errors)) if root.exists() else []

def groups(files, root, level=1):
    data = collections.defaultdict(lambda: [0, 0])
    for p, size in files:
        parts = p.relative_to(root).parts
        k = str(Path(*parts[:level])) if parts else p.name
        data[k][0] += size
        data[k][1] += 1
    return sorted(data.items(), key=lambda v: -v[1][0])

def run(args, timeout=25, env=None):
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout, env=env)

def windows_process_check(root):
    if os.name != 'nt':
        return False, ['Cleanup disabled: Windows process check unavailable.']

    command = "$ErrorActionPreference='Stop'; @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine) | ConvertTo-Json -Compress"
    try:
        r = run(['powershell.exe','-NoProfile','-NonInteractive','-Command',command])
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError('PowerShell process query failed')
        rows = json.loads(r.stdout.lstrip('\ufeff'))
        if isinstance(rows, dict): rows = [rows]
        busy = []

        by_pid = {row.get('ProcessId'): row for row in rows}
        ancestors = set(); pid = os.getpid()
        while pid in by_pid and pid not in ancestors:
            ancestors.add(pid); pid = by_pid[pid].get('ParentProcessId')
        for row in rows:
            if row.get('ProcessId') == os.getpid(): continue
            if row.get('ProcessId') in ancestors and 'stt_audit.py' in (row.get('CommandLine') or '').lower(): continue
            name = (row.get('Name') or '').lower()
            exe = row.get('ExecutablePath') or ''
            cmd = (row.get('CommandLine') or '').lower()
            if name in ('ffmpeg.exe','ffprobe.exe'):
                busy.append(f'{name} PID {row.get("ProcessId")}')
            elif name.startswith('python') or name in ('py.exe','pythonw.exe'):
                if (exe and inside(Path(exe), root)) or any(x in cmd for x in ('stt_plus.py','stt_core.py','stt_plus_fixed','gui.py','stt_audit.py')):
                    busy.append(f'{name} PID {row.get("ProcessId")}')
                elif not cmd or not exe:
                    busy.append(f'{name} PID {row.get("ProcessId")} (cannot rule out STT)')
        return not busy, busy
    except Exception as exc:
        return False, [f'Process check unavailable: {type(exc).__name__}']

def legacy_check(root):
    old = root/'ffmpeg'
    shared = root/'ffmpeg-shared'
    if not old.is_dir(): return None, 'No legacy FFmpeg folder.'
    if not shared.is_dir(): return None, 'Shared FFmpeg folder not found.'
    if is_link(old) or is_link(shared): return None, 'FFmpeg path is a link/junction.'

    children = list(old.iterdir())
    if len(children)==1 and children[0].is_dir() and children[0].name.lower().startswith('ffmpeg-') and not is_link(children[0]):
        build = children[0]
    else:
        build = old
    allowed = {'bin','doc','docs','presets','licenses','license','license.txt','copying','copying.txt','readme.txt','readme.md','readme','version','version.txt'}
    if any(p.name.lower() not in allowed for p in build.iterdir()):
        return None, 'Legacy folder has nonstandard contents; manual review needed.'
    bin_old = build/'bin'
    if not (bin_old/'ffmpeg.exe').is_file() or not (bin_old/'ffprobe.exe').is_file():
        return None, 'Legacy folder is not a recognised FFmpeg distribution.'
    if any(p.name.lower() not in {'ffmpeg.exe','ffprobe.exe','ffplay.exe'} for p in bin_old.iterdir()):
        return None, 'Legacy bin contains unexpected files.'

    for d, dirs, files in os.walk(old, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
        if any(is_link(Path(d)/name) for name in dirs+files):
            return None, 'Legacy tree contains links/junctions.'
    candidates = [p.parent for p in shared.rglob('ffmpeg.exe') if inside(p, shared) and not is_link(p)]
    candidates = [p for p in candidates if (p/'ffprobe.exe').is_file() and all(any(p.glob(g)) for g in ('avcodec-*.dll','avformat-*.dll','avutil-*.dll','swresample-*.dll'))]
    if len(candidates)!=1: return None, 'Cannot identify exactly one shared FFmpeg build.'
    active = candidates[0]
    override = os.getenv('STT_FFMPEG_BIN')
    if not override or Path(override).resolve()!=active.resolve():
        return None, 'STT_FFMPEG_BIN does not point to the verified shared build.'

    paths = [os.environ.get('PATH','')]
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER,'Environment'),(winreg.HKEY_LOCAL_MACHINE,r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')):
            with winreg.OpenKey(hive,key) as k:
                try: paths.append(winreg.QueryValueEx(k,'Path')[0])
                except FileNotFoundError: pass
                try:
                    value = winreg.QueryValueEx(k,'STT_FFMPEG_BIN')[0]
                    if value and inside(Path(os.path.expandvars(value)), old): return None, 'Persistent STT_FFMPEG_BIN references legacy folder.'
                except FileNotFoundError: pass
    except Exception:
        return None, 'Could not verify persistent Windows PATH.'
    for path_list in paths:
        for entry in path_list.split(';'):
            entry = os.path.expandvars(entry.strip().strip('"'))
            if entry and inside(Path(entry),old): return None, 'Legacy FFmpeg remains referenced in PATH; retained.'
    env = os.environ.copy(); env['PATH'] = str(active)+os.pathsep+env.get('PATH','')
    a=run([str(active/'ffmpeg.exe'),'-version'], env=env)
    b=run([str(active/'ffprobe.exe'),'-version'], env=env)
    c=run([str(bin_old/'ffmpeg.exe'),'-version'])
    if a.returncode or b.returncode or c.returncode or '--enable-shared' not in a.stdout or '--enable-static' not in c.stdout:
        return None, 'Shared or legacy executable validation failed.'
    return old, f'Validated shared {a.stdout.splitlines()[0]} and obsolete static {c.stdout.splitlines()[0]}.'

def cache_candidates(files, root):

    for p, size in files:
        if p.suffix.lower() != '.pyc' or p.parent.name != '__pycache__': continue
        rel = p.relative_to(root).parts
        if not (rel[0]=='__pycache__' or rel[:3]==('.venv','Lib','site-packages')): continue
        try:
            source=Path(importlib.util.source_from_cache(str(p)))
            if source.is_file() and inside(source,root) and not is_link(source) and inside(p,root) and not is_link(p):
                yield p, size
        except (ValueError,OSError,RuntimeError): continue

def main():
    p=argparse.ArgumentParser(description='Disk usage audit and conservative cache cleanup.')
    mode=p.add_mutually_exclusive_group(); mode.add_argument('--audit-only',action='store_true',help='Never delete anything (default)'); mode.add_argument('--clean',action='store_true',help='Explicitly allow conservative cleanup if no job is running')
    p.add_argument('--keep-legacy-ffmpeg',action='store_true',help='Keep the old FFmpeg even if unreferenced')
    a=p.parse_args()
    root=Path(__file__).resolve().parent
    if not (root/'stt_plus.py').is_file() or not (root/'.venv').is_dir():
        print('Place stt_audit.py in stt_project alongside stt_plus.py and .venv.'); return 2
    report=[]; errors=[]
    def log(s=''):
        print(s); report.append(str(s))
    def section(title): log('\n=== '+title+' ===')
    def show_groups(items, limit=None):
        for name,(size,count) in items[:limit]: log(f'{size/MIB:12,.2f} MiB | {count:7,d} files | {name}')
    def show_files(items, base, limit=25):
        for path,size in sorted(items,key=lambda x:-x[1])[:limit]: log(f'{size/MIB:12,.2f} MiB | {path.relative_to(base)}')
    section(f'STT AUDIT {VERSION} | {datetime.datetime.now().isoformat(timespec="seconds")}')
    log(f'Project: {root}'); log('Sizes are logical bytes; symlinks/junctions excluded, hardlinks may count twice. Files can change during audit.')
    before=snapshot(root,errors); before_size=sum(s for _,s in before)
    section('PROJECT BEFORE'); show_groups(groups(before,root)); log('Total: '+fmt(before_size))
    site=root/'.venv'/'Lib'/'site-packages'
    sf=[(p,s) for p,s in before if p.is_relative_to(site)]
    section('PYTHON PACKAGES (directory sizes)'); show_groups(groups(sf,site),50)
    section('LARGEST PYTORCH FILES'); torch=site/'torch'; show_files([(p,s) for p,s in sf if p.is_relative_to(torch)],torch,30)
    section('PACKAGE VERSIONS');
    for d in sorted(importlib.metadata.distributions(path=[str(site)]),key=lambda d:(d.metadata.get('Name') or '').lower()):
        log(f'{d.metadata.get("Name", "?")} {d.version}')
    section('TRANSCRIPT STORAGE BY EXTENSION')
    tr=root/'transcripts'; tf=[(p,s) for p,s in before if p.is_relative_to(tr)]
    ext=collections.defaultdict(lambda:[0,0])
    for p,s in tf:
        k=p.suffix.lower() or '(none)'; ext[k][0]+=s; ext[k][1]+=1
    show_groups(sorted(ext.items(),key=lambda x:-x[1][0])); log('Resume cache: '+fmt(sum(s for p,s in tf if p.is_relative_to(tr/'.cache')))); log('Largest transcript files:'); show_files(tf,tr,20)
    section('MODEL / EXTERNAL CACHE AUDIT (NOT CLEANED)')
    home=Path.home(); cache=Path(os.getenv('XDG_CACHE_HOME') or home/'.cache')
    hf=Path(os.getenv('HF_HOME') or cache/'huggingface'); hub=Path(os.getenv('HF_HUB_CACHE') or os.getenv('HUGGINGFACE_HUB_CACHE') or hf/'hub')
    torch_cache=Path(os.getenv('TORCH_HOME') or cache/'torch')
    roots=[hf,hub,torch_cache,cache/'whisper',Path(os.getenv('PIP_CACHE_DIR') or Path(os.getenv('LOCALAPPDATA') or home/'AppData'/'Local')/'pip'/'Cache')]
    seen=set()
    for r in roots:
        r=r.expanduser().resolve()
        if r in seen or not r.exists(): continue
        seen.add(r); rf=snapshot(r,errors); log(f'\n{r}: {fmt(sum(s for _,s in rf))}'); show_groups(groups(rf,r),40)
        if r==torch_cache.resolve(): show_files(rf,r,20)
    log('Cache totals may overlap (e.g. HF_HOME includes hub).')
    section('CLEANUP PLAN')
    idle, busy=windows_process_check(root)
    for message in busy: log(message)
    do_clean=idle and a.clean
    if not do_clean: log('AUDIT ONLY: explicit audit-only or active/unknown process state. Nothing will be deleted.')
    pc=list(cache_candidates(before,root)); log(f'Regenerable bytecode: {len(pc)} files, {fmt(sum(s for _,s in pc))}')
    old=None
    try:
        if a.keep_legacy_ffmpeg: reason='Legacy retained by request.'
        elif not do_clean: reason='Legacy deletion not evaluated while audit-only.'
        else: old,reason=legacy_check(root)
        log('Legacy FFmpeg: '+reason)
    except Exception as exc: log(f'Legacy retained: {type(exc).__name__}: {exc}')
    log('Preserved: all audio, transcripts, resume data, models, installed DLLs/packages, external caches and logs.')
    section('CLEANUP RESULTS')
    removed=0; bytes_removed=0
    if do_clean:

        idle2,busy2=windows_process_check(root)
        if not idle2:
            do_clean=False; log('Cleanup cancelled: '+', '.join(busy2))
    if do_clean:
        for p,s in pc:
            try:
                if p.exists() and not is_link(p) and inside(p,root) and Path(importlib.util.source_from_cache(str(p))).is_file():
                    actual=p.stat().st_size; p.unlink(); removed+=1; bytes_removed+=actual
            except (OSError,ValueError) as exc: errors.append(f'Could not remove bytecode {p}: {exc}')
        if old:
            try:
                idle3,busy3=windows_process_check(root)
                if not idle3: log('Legacy deletion cancelled: '+', '.join(busy3))
                else:
                    verified,reason=legacy_check(root)
                    if verified==old:
                        oldsize=sum(s for _,s in snapshot(old,errors)); shutil.rmtree(old); bytes_removed+=oldsize; log('Deleted validated legacy FFmpeg folder.')
                    else: log('Legacy retained on recheck: '+reason)
            except Exception as exc: errors.append(f'Legacy cleanup: {exc}')
    log(f'Deleted bytecode files: {removed}'); log('Successfully removed logical bytes: '+fmt(bytes_removed))
    section('PROJECT AFTER'); after=snapshot(root,errors); after_size=sum(s for _,s in after); show_groups(groups(after,root)); log('Total: '+fmt(after_size)); log('Net change: '+fmt(before_size-after_size))
    section('DISK SPACE'); du=shutil.disk_usage(root); log(f'Project volume free: {fmt(du.free)} / {fmt(du.total)}')
    section('SCAN / CLEANUP ERRORS'); log(f'Count: {len(errors)}');
    for e in errors[:100]: log(e)
    if len(errors)>100: log('Additional errors omitted.')
    log('No tokens, audio contents, transcript contents or process command lines are intentionally included.')
    filename=root/('stt_audit_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.txt')
    filename.write_text('\n'.join(report)+'\n',encoding='utf-8-sig')
    print('\nREPORT:',filename); return 0

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(errors='replace')
    raise SystemExit(main())
