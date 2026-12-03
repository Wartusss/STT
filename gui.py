
from __future__ import annotations
import json, math, os, queue, re, shutil, subprocess, sys, tempfile, threading, uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parent
CONFIG=ROOT/'stt_settings.json'
FORMATS=('md','html','txt','srt','json','docx','xlsx','vtt','csv','ass')
MODELS=('preset','tiny','base','small','medium','large-v3','large-v3-turbo')
DEFAULT={'input':'input','output':'transcripts','preset':'accurate','language':'auto','model':'preset','device':'auto','compute':'auto','batch':'0','diarize':'preset','speakers':'','recursive':False,'resume':True,'offline':False,'vocab':False,'formats':'md,html,txt,srt,json,docx','source':'system','live_model':'small','live_device':'cuda','live_chunk':'8','live_overlap':'0.75','live_beam':'3','live_language_window':'5','live_duration':'0','system_device':'','mic_device':'','final':True,'theme':'light','locale':'en','locale_revision':1}

def load_config(path=CONFIG):
    try:
        obj=json.loads(path.read_text(encoding='utf-8'))
        cfg={**DEFAULT,**{k:v for k,v in obj.items() if k in DEFAULT and type(v) is type(DEFAULT[k])}}
        if obj.get('locale_revision')!=1 or cfg['locale'] not in ('en','uk'): cfg['locale']='en'
        cfg['locale_revision']=1
        if cfg['theme'] not in ('light','dark'): cfg['theme']='light'
        return cfg
    except (OSError,ValueError,AttributeError): return DEFAULT.copy()

def build_command(v,mode,input_path=None,stop_file=None):
    exe=[sys.executable,'-u',str(ROOT/'stt_plus.py')]
    if mode=='doctor': return exe+['--doctor']
    if mode=='devices': return exe+['--list-devices']
    if mode=='audit': return [sys.executable,'-u',str(ROOT/'stt_audit.py'),'--audit-only']
    if not v['formats']: raise ValueError('Select at least one export format')
    if int(v['batch'])<0: raise ValueError('Batch size must be zero or positive')
    if not v['output'].strip(): raise ValueError('Select an output folder')
    cmd=exe+[str(input_path or v['input']),'--output-dir',v['output'],'--preset',v['preset'],'--device',v['device'],'--compute-type',v['compute'],'--batch-size',str(int(v['batch'])),'--format',v['formats'],'--progress']
    if v['model']!='preset': cmd+=['--model',v['model']]
    if v['language'] not in ('auto','multilingual'): cmd+=['--language',v['language']]
    if v['language']=='multilingual': cmd+=['--multilingual']
    if v['diarize']!='preset': cmd+=['--diarize' if v['diarize']=='on' else '--no-diarize']
    if v['speakers'].strip():
        if int(v['speakers'])<1: raise ValueError('Speaker count must be positive')
        cmd+=['--speakers',str(int(v['speakers']))]
    for key,flag in [('recursive','--recursive'),('resume','--resume'),('offline','--offline')]:
        if v[key]: cmd.append(flag)
    if v['vocab']: cmd+=['--vocabulary',str(ROOT/'vocabulary.json')]
    if mode=='live':
        chunk=float(v['live_chunk']); overlap=float(v['live_overlap']); beam=int(v['live_beam']); langwindow=float(v['live_language_window']); duration=float(v['live_duration'])
        if not (all(math.isfinite(x) for x in (chunk,overlap,langwindow,duration)) and chunk>=2 and 0<=overlap<chunk/2 and 1<=beam<=10 and (langwindow==0 or langwindow>=2) and duration>=0): raise ValueError('Invalid LIVE chunk / overlap / beam / duration')
        if stop_file is None: raise ValueError('LIVE requires a stop file')
        cmd+=['--live','--live-source',v['source'],'--live-model',v['live_model'],'--live-device',v['live_device'],'--live-chunk',str(chunk),'--live-overlap',str(overlap),'--live-beam',str(beam),'--live-language-window',str(langwindow),'--live-duration',str(duration),'--stop-file',str(stop_file)]
        for key,flag in [('system_device','--system-device'),('mic_device','--mic-device')]:
            if v[key].strip():
                index=int(v[key])
                if index<0: raise ValueError('Audio device ID must be zero or positive')
                cmd += [flag,str(index)]
        if not v['final']: cmd.append('--no-final')
    return cmd

def launch_legacy():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    from stt_terms import atomic,load,as_lines,parse_lines
    cfg=load_config(); root=tk.Tk(); root.title('Sovereign Transcription Toolkit 7.0.1 · Classic · Local transcription'); root.geometry('1120x800'); root.minsize(780,620)
    root.columnconfigure(0,weight=1); root.rowconfigure(2,weight=1); root.rowconfigure(3,weight=1)
    style=ttk.Style(root); style.theme_use('clam')
    v={k:(tk.BooleanVar(value=x) if isinstance(x,bool) else tk.StringVar(value=x)) for k,x in cfg.items() if k!='locale_revision'}; fmt_vars={x:tk.BooleanVar(value=x in cfg['formats'].split(',')) for x in FORMATS}
    lang=cfg['locale']; tr=lambda uk,en:uk if lang=='uk' else en
    events=queue.Queue(); proc=None; active=None; stop=None; pending=[]; batch_active=False; completed=0; total=0; buttons=[]; last_output=None; live_start=None
    status=tk.StringVar(value=tr('Готово до роботи','Ready')); level_var=tk.DoubleVar(value=0); level_label=tk.StringVar(value='— dBFS'); resources=tk.StringVar(value=''); progress=tk.DoubleVar(value=0); output_label=tk.StringVar(value='')
    def values():
        x={k:a.get() for k,a in v.items()}; x['locale_revision']=1; x['formats']=','.join(k for k,a in fmt_vars.items() if a.get()); return x
    def save(): atomic(CONFIG,values())
    def show_error(e): messagebox.showerror('Sovereign Transcription Toolkit',str(e),parent=root)
    def choose_file():
        f=filedialog.askopenfilenames(parent=root,title=tr('Додати аудіо або відео','Add audio or video'))
        for x in f: add(x)
    def choose_folder():
        f=filedialog.askdirectory(parent=root)
        if f: add(f)
    def add(x):
        if x and x not in pending: pending.append(x); tasks.insert('', 'end', values=(Path(x).name,x,tr('Очікує','Queued')))
    def remove():
        if proc is not None: return
        for iid in tasks.selection():
            x=tasks.item(iid,'values')[1]
            if x in pending: pending.remove(x)
            tasks.delete(iid)
    def choose_output():
        f=filedialog.askdirectory(parent=root)
        if f: v['output'].set(f)
    def open_output():
        try:
            p=(ROOT/Path(v['output'].get())).resolve(); p.mkdir(parents=True,exist_ok=True)
            if os.name=='nt': os.startfile(p)
            else: subprocess.Popen(['xdg-open',str(p)])
        except Exception as e: show_error(e)
    def set_busy(b):
        for widget in buttons: widget.configure(state='disabled' if b else 'normal')
        stop_btn.configure(state='normal' if b and active=='live' else 'disabled')
        cancel_btn.configure(state='normal' if b and batch_active else 'disabled')
    def append(widget,line):
        widget.configure(state='normal'); widget.insert('end',line); widget.see('end'); widget.configure(state='disabled')
    def mark(path,state):
        for iid in tasks.get_children():
            if tasks.item(iid,'values')[1]==path: tasks.set(iid,'state',state)
    def start(mode,path=None):
        nonlocal proc,active,stop,last_output,live_start
        if proc is not None: return False
        try:
            save(); stop=Path(tempfile.gettempdir())/f'stt-stop-{uuid.uuid4().hex}'; stop.unlink(missing_ok=True)
            cmd=build_command(values(),mode,path,stop); active=mode; last_output=None
            proc=subprocess.Popen(cmd,cwd=str(ROOT),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding='utf-8',errors='replace',text=True,env={**os.environ,'PYTHONUTF8':'1','PYTHONUNBUFFERED':'1'})
        except Exception as e: proc=None; active=None; show_error(e); return False
        progress.set(0); status.set(tr('Виконується: ','Running: ')+mode); set_busy(True)
        if mode=='live':
            live_start=__import__('time').monotonic(); level_var.set(0); level_label.set('— dBFS'); output_label.set(''); live_text.configure(state='normal'); live_text.delete('1.0','end'); live_text.configure(state='disabled')
        current=proc
        def read():
            try:
                for line in current.stdout: events.put(('line',line))
            finally: events.put(('done',(current.wait(),mode,path)))
        threading.Thread(target=read,daemon=True).start(); return True
    def start_next():
        nonlocal batch_active,completed
        if pending and batch_active:
            x=pending.pop(0); mark(x,tr('Обробка','Running'))
            if not start('batch',x): mark(x,tr('Помилка запуску','Launch failed')); batch_active=False; set_busy(False)
        else: batch_active=False; set_busy(False); status.set(tr('Чергу завершено','Queue finished'))
    def start_batch():
        nonlocal batch_active,total,completed
        if not pending: add(v['input'].get())
        if not pending: return
        batch_active=True; total=len(pending); completed=0; start_next()
    def stop_live():
        if proc is not None and active=='live' and stop:
            try: stop.touch(); stop_btn.configure(state='disabled'); status.set(tr('Завершення запису та обробка…','Stopping capture and processing…'))
            except OSError as e: show_error(e)
    def cancel_queue():
        nonlocal batch_active
        batch_active=False; cancel_btn.configure(state='disabled'); status.set(tr('Черга зупиниться після поточного файлу','Queue stops after current item'))
    def save_vocab():
        try: atomic(ROOT/'vocabulary.json',parse_lines(vocab_text.get('1.0','end-1c'))); vocab_status.set(tr('Словник збережено','Vocabulary saved'))
        except Exception as e: show_error(e)
    def reload_vocab():
        try: vocab_text.delete('1.0','end'); vocab_text.insert('1.0',as_lines(load(ROOT/'vocabulary.json'))); vocab_status.set(tr('Завантажено','Loaded'))
        except Exception as e: show_error(e)
    def theme():
        dark=v['theme'].get()=='dark'; bg='#161b22' if dark else '#f0f3f8'; panel='#222b38' if dark else '#ffffff'; fg='#e5edf7' if dark else '#17253a'; muted='#98a8bb' if dark else '#53677c'; accent='#235fc9'
        root.configure(bg=bg); style.configure('.',background=bg,foreground=fg,font=('Segoe UI',10)); style.configure('TFrame',background=bg); style.configure('TLabel',background=bg,foreground=fg); style.configure('Header.TLabel',font=('Segoe UI',22,'bold')); style.configure('Muted.TLabel',foreground=muted); style.configure('TButton',padding=(10,6)); style.configure('Accent.TButton',background=accent,foreground='white'); style.map('Accent.TButton',background=[('active','#3273d9'),('disabled','#64748b')]); style.configure('TEntry',fieldbackground=panel,foreground=fg); style.configure('TCombobox',fieldbackground=panel,foreground=fg); style.map('TCombobox',fieldbackground=[('readonly',panel)],foreground=[('readonly',fg)]); style.configure('Treeview',background=panel,fieldbackground=panel,foreground=fg,rowheight=26); style.configure('Treeview.Heading',background=bg,foreground=fg); style.configure('TNotebook',background=bg); style.configure('TNotebook.Tab',padding=(16,9),background=bg,foreground=fg); style.map('TNotebook.Tab',background=[('selected',panel)]); style.configure('TCheckbutton',background=bg,foreground=fg); style.configure('TLabelframe',background=bg,foreground=fg); style.configure('TLabelframe.Label',background=bg,foreground=fg); style.configure('Horizontal.TProgressbar',background=accent,troughcolor=panel)
        for w in (log,live_text,vocab_text): w.configure(bg=panel,fg=fg,insertbackground=fg,selectbackground=accent,relief='flat',padx=10,pady=8)
    def form(parent, fields):
        parent.columnconfigure(1,weight=1)
        for i,(label,key,choices) in enumerate(fields):
            ttk.Label(parent,text=label).grid(row=i,column=0,sticky='w',pady=3,padx=(0,12)); w=ttk.Combobox(parent,textvariable=v[key],values=choices,state='readonly') if choices else ttk.Entry(parent,textvariable=v[key]); w.grid(row=i,column=1,sticky='ew',pady=3)
    def text_panel(parent,editable=False):
        f=ttk.Frame(parent); f.pack(fill='both',expand=True); w=tk.Text(f,wrap='word',font=('Consolas',10),height=5,state='normal' if editable else 'disabled'); w.pack(side='left',fill='both',expand=True); sb=ttk.Scrollbar(f,command=w.yview); sb.pack(side='right',fill='y'); w.configure(yscrollcommand=sb.set); return w
    header=ttk.Frame(root,padding=(18,12)); header.grid(row=0,column=0,sticky='ew'); ttk.Label(header,text='Sovereign · Classic',style='Header.TLabel').pack(side='left'); ttk.Label(header,text=tr('Локальне розпізнавання · Windows / CUDA','Local transcription · Windows / CUDA'),style='Muted.TLabel').pack(side='left',padx=15); ttk.Label(header,textvariable=resources,style='Muted.TLabel').pack(side='right')
    bar=ttk.Frame(root,padding=(18,0,18,10)); bar.grid(row=1,column=0,sticky='ew'); bar.columnconfigure(1,weight=1); ttk.Label(bar,text=tr('Папка результатів','Output folder')).grid(row=0,column=0,padx=(0,10)); ttk.Entry(bar,textvariable=v['output']).grid(row=0,column=1,sticky='ew'); ttk.Button(bar,text='…',command=choose_output).grid(row=0,column=2,padx=5); ttk.Button(bar,text=tr('Відкрити','Open'),command=open_output).grid(row=0,column=3)
    nb=ttk.Notebook(root); nb.grid(row=2,column=0,sticky='nsew',padx=18); tabs=[ttk.Frame(nb,padding=12) for _ in range(4)]
    for tab,title in zip(tabs,[tr('Файли','Files'),'LIVE',tr('Словник','Vocabulary'),tr('Налаштування','Settings')]): nb.add(tab,text=title)
    batch,live,vocabulary,settings=tabs
    batch.columnconfigure(0,weight=3); batch.columnconfigure(1,weight=2); batch.rowconfigure(1,weight=1)
    toolbar=ttk.Frame(batch); toolbar.grid(row=0,column=0,sticky='ew',pady=(0,6))
    for label,fn in [(tr('+ Файли','+ Files'),choose_file),(tr('+ Папка','+ Folder'),choose_folder),(tr('Вилучити','Remove'),remove)]:
        b=ttk.Button(toolbar,text=label,command=fn); b.pack(side='left',padx=(0,5)); buttons.append(b)
    tf=ttk.Frame(batch); tf.grid(row=1,column=0,sticky='nsew'); tasks=ttk.Treeview(tf,columns=('name','path','state'),show='headings',displaycolumns=('name','state'),selectmode='extended',height=5)
    for col,label,width in [('name',tr('Файл / папка','File / folder'),280),('path','Path',100),('state',tr('Стан','Status'),125)]: tasks.heading(col,text=label); tasks.column(col,width=width,stretch=col=='name')
    tasks.pack(side='left',fill='both',expand=True); ts=ttk.Scrollbar(tf,command=tasks.yview); ts.pack(side='right',fill='y'); tasks.configure(yscrollcommand=ts.set)
    bf=ttk.Frame(batch); bf.grid(row=2,column=0,sticky='ew',pady=(8,0)); b=ttk.Button(bf,text=tr('▶ Обробити чергу','▶ Process queue'),command=start_batch,style='Accent.TButton'); b.pack(side='left'); buttons.append(b); cancel_btn=ttk.Button(bf,text=tr('Зупинити чергу','Stop queue'),command=cancel_queue,state='disabled'); cancel_btn.pack(side='left',padx=5)
    options=ttk.LabelFrame(batch,text=tr('Розпізнавання файлів','File transcription'),padding=10); options.grid(row=0,column=1,rowspan=3,sticky='nsew',padx=(15,0))
    form(options,[(tr('Профіль','Preset'),'preset',('fast','balanced','accurate','meeting','conference','evidence')),(tr('Модель','Model'),'model',MODELS),(tr('Мова','Language'),'language',('auto','multilingual','uk','en','ru','pl','de','fr','es')),(tr('Пристрій','Device'),'device',('auto','cuda','cpu')),(tr('Діаризація','Diarization'),'diarize',('preset','on','off')),(tr('Спікери (необов.)','Speakers (optional)'),'speakers',None)])
    for i,(label,key) in enumerate([(tr('Відновлювати кеш','Resume cache'),'resume'),(tr('Вкладені папки','Recursive folders'),'recursive'),(tr('Використовувати словник','Use vocabulary'),'vocab')],6): ttk.Checkbutton(options,text=label,variable=v[key]).grid(row=i,column=0,columnspan=2,sticky='w')
    live.columnconfigure(0,weight=1); live.columnconfigure(1,weight=2); live.rowconfigure(0,weight=1)
    lf=ttk.Frame(live); lf.grid(row=0,column=0,sticky='nsew',padx=(0,14)); form(lf,[(tr('Джерело','Source'),'source',('system','mic','both')),(tr('Модель LIVE','LIVE model'),'live_model',MODELS[1:]),(tr('Пристрій LIVE','LIVE device'),'live_device',('auto','cuda','cpu')),(tr('Блок, с','Chunk, s'),'live_chunk',None),(tr('Перекриття, с','Overlap, s'),'live_overlap',None),('Beam','live_beam',None),(tr('Тривалість, с (0 = без ліміту)','Duration, s (0 = unlimited)'),'live_duration',None),('System ID','system_device',None),('Mic ID','mic_device',None)])
    ttk.Checkbutton(lf,text=tr('Фінальна транскрипція','Final transcription'),variable=v['final']).grid(row=9,column=0,columnspan=2,sticky='w'); ttk.Label(lf,text=tr('Мова, діаризація та фінальна модель — у вкладці «Файли».','Language, diarization and final model: Files tab.'),wraplength=300,style='Muted.TLabel').grid(row=10,column=0,columnspan=2,sticky='w',pady=5)
    lr=ttk.Frame(live); lr.grid(row=0,column=1,sticky='nsew'); ttk.Label(lr,text=tr('Чорновий текст наживо','Live draft'),style='Muted.TLabel').pack(anchor='w'); live_text=text_panel(lr)
    lbar=ttk.Frame(live); lbar.grid(row=1,column=0,columnspan=2,sticky='ew',pady=(8,0)); b=ttk.Button(lbar,text=tr('● Почати LIVE','● Start LIVE'),command=lambda:start('live'),style='Accent.TButton'); b.pack(side='left'); buttons.append(b); stop_btn=ttk.Button(lbar,text=tr('■ Зупинити LIVE','■ Stop LIVE'),command=stop_live,state='disabled'); stop_btn.pack(side='left',padx=6); ttk.Label(lbar,textvariable=output_label,style='Muted.TLabel').pack(side='left',padx=10); ttk.Progressbar(lbar,variable=level_var,maximum=60,length=100).pack(side='right'); ttk.Label(lbar,textvariable=level_label,style='Muted.TLabel').pack(side='right',padx=5)
    ttk.Label(vocabulary,text=tr('Правильний термін = помилковий варіант | інший варіант. Один термін на рядок.','Correct term = incorrect variant | another variant. One term per line.'),wraplength=900).pack(anchor='w',pady=(0,8)); vocab_text=text_panel(vocabulary,True); vb=ttk.Frame(vocabulary); vb.pack(fill='x',pady=(8,0)); ttk.Button(vb,text=tr('Зберегти словник','Save vocabulary'),command=save_vocab,style='Accent.TButton').pack(side='left'); ttk.Button(vb,text=tr('Перезавантажити','Reload'),command=reload_vocab).pack(side='left',padx=5); ttk.Checkbutton(vb,text=tr('Застосовувати при обробці','Use during processing'),variable=v['vocab']).pack(side='left',padx=10); vocab_status=tk.StringVar(); ttk.Label(vb,textvariable=vocab_status).pack(side='left')
    settings.columnconfigure(0,weight=1); settings.columnconfigure(1,weight=1); sf=ttk.LabelFrame(settings,text=tr('Обчислення та інтерфейс','Compute & interface'),padding=10); sf.grid(row=0,column=0,sticky='nsew',padx=(0,10)); form(sf,[(tr('Тип обчислень','Compute type'),'compute',('auto','float16','float32','int8','int8_float16')),(tr('Розмір пакета (0 = авто)','Batch size (0 = auto)'),'batch',None),(tr('Тема','Theme'),'theme',('light','dark')),(tr('Мова GUI (після перезапуску)','GUI language (after restart)'),'locale',('uk','en')),(tr('Вікно визначення мови LIVE, с','LIVE language window, s'),'live_language_window',None)]); ttk.Checkbutton(sf,text=tr('Офлайн (моделі вже завантажені)','Offline (models already cached)'),variable=v['offline']).grid(row=5,column=0,columnspan=2,sticky='w'); ttk.Button(sf,text=tr('Зберегти налаштування','Save settings'),command=lambda:(save(),status.set(tr('Налаштування збережено','Settings saved')))).grid(row=6,column=0,columnspan=2,sticky='ew',pady=5)
    ff=ttk.LabelFrame(settings,text=tr('Формати експорту','Export formats'),padding=10); ff.grid(row=0,column=1,sticky='nsew');
    for i,k in enumerate(FORMATS): ttk.Checkbutton(ff,text=k.upper(),variable=fmt_vars[k]).grid(row=i//3,column=i%3,sticky='w',padx=5,pady=4)
    diag=ttk.Frame(settings); diag.grid(row=1,column=0,columnspan=2,sticky='ew',pady=10)
    for title,mode in [('Doctor','doctor'),(tr('Аудіопристрої','Devices'),'devices'),(tr('Аудит диска (без видалення)','Disk audit (read-only)'),'audit')]:
        b=ttk.Button(diag,text=title,command=lambda m=mode:start(m)); b.pack(side='left',padx=(0,6)); buttons.append(b)
    bottom=ttk.Frame(root,padding=(18,10)); bottom.grid(row=3,column=0,sticky='nsew'); lhead=ttk.Frame(bottom); lhead.pack(fill='x'); ttk.Label(lhead,text=tr('Журнал виконання','Execution log')).pack(side='left'); ttk.Button(lhead,text=tr('Очистити','Clear'),command=lambda:(log.configure(state='normal'),log.delete('1.0','end'),log.configure(state='disabled'))).pack(side='right'); log=text_panel(bottom); footer=ttk.Frame(bottom); footer.pack(fill='x',pady=(8,0)); ttk.Label(footer,textvariable=status).pack(side='left'); ttk.Progressbar(footer,variable=progress,maximum=100,length=220).pack(side='right')
    def refresh_resources():
        try:
            free=shutil.disk_usage(ROOT).free/2**30; label=f'SSD {free:.1f} GiB free'; exe=shutil.which('nvidia-smi')
            if exe:
                p=subprocess.run([exe,'--query-gpu=memory.used,memory.total,utilization.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=4,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));
                if p.returncode==0:
                    used,mem,util=[x.strip() for x in p.stdout.splitlines()[0].split(',')]; label+=f' | GPU {util}% · {int(used)/1024:.1f}/{int(mem)/1024:.1f} GiB'
            events.put(('resources',label))
        except Exception: pass
    def tick_resources(): threading.Thread(target=refresh_resources,daemon=True).start(); root.after(8000,tick_resources)
    def poll():
        nonlocal proc,active,completed,live_start,last_output,batch_active
        try:
            for _ in range(250):
                kind,payload=events.get_nowait()
                if kind=='resources': resources.set(payload); continue
                if kind=='line':
                    append(log,payload)
                    if active=='live' and re.match(r'^\[\d+:\d+:\d+\]',payload): append(live_text,payload)
                    m=re.search(r'ASR\+align\s+([\d.]+)%',payload)
                    if m: progress.set(float(m.group(1)))
                    m=re.search(r'Recorded (\d+:\d+:\d+)',payload)
                    if m: output_label.set(tr('Записано: ','Recorded: ')+m.group(1))
                    m=re.search(r'level (-?[\d.]+) dBFS',payload)
                    if m:
                        db=float(m.group(1)); level_var.set(max(0,min(60,db+60))); level_label.set(f'{db:.1f} dBFS')
                    continue
                code,mode,path=payload; proc=None; active=None; live_start=None; level_var.set(0)
                if stop: stop.unlink(missing_ok=True)
                append(log,f'\nExit code: {code}\n'); progress.set(100 if code==0 else 0); status.set((tr('Завершено','Finished') if code==0 else tr('Помилка — див. журнал','Error — see log'))+f' ({code})')
                if mode=='batch':
                    completed+=1; mark(path,tr('Готово','Done') if code==0 else tr('Помилка','Failed'))
                    if batch_active and pending: start_next(); continue
                    batch_active=False
                set_busy(False)
        except queue.Empty: pass
        root.after(100,poll)
    def close():
        if proc is not None: messagebox.showinfo('Sovereign Transcription Toolkit',tr('Спочатку завершіть активний процес.','Finish the active process first.')); return
        try:
            current=vocab_text.get('1.0','end-1c'); stored=as_lines(load(ROOT/'vocabulary.json'))
            if current!=stored:
                decision=messagebox.askyesnocancel('Sovereign Transcription Toolkit',tr('Зберегти зміни словника?','Save vocabulary changes?'))
                if decision is None: return
                if decision: atomic(ROOT/'vocabulary.json',parse_lines(current))
            save()
        except (OSError,ValueError) as e: show_error(e); return
        root.destroy()
    root.protocol('WM_DELETE_WINDOW',close); v['theme'].trace_add('write',lambda *_:theme()); reload_vocab(); theme(); poll(); tick_resources(); root.mainloop()


def launch():
    try:
        from qt_gui import launch as qt_launch
    except ModuleNotFoundError as exc:
        if exc.name not in ('PySide6','PySide6.QtCore','PySide6.QtGui','PySide6.QtWidgets'): raise
        print('Qt UI is not installed. Run .\\stt.cmd ui to install it. Opening classic UI.', flush=True)
        return launch_legacy()
    return qt_launch()

def main():
    return launch_legacy()
