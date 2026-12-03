#!/usr/bin/env python3

from __future__ import annotations
import argparse, copy, csv, hashlib, json, os, re, sys, tempfile, unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT = ROOT / 'vocabulary.json'
WORD = re.compile(r"[^\W\d_]+(?:[’'ʼ\-][^\W\d_]+)*", re.UNICODE)
FORMATS = 'md,html,txt,srt,json,docx,xlsx'
APOS = str.maketrans({'’':"'", 'ʼ':"'", '‘':"'"})

def norm(s): return ' '.join(unicodedata.normalize('NFC', s).translate(APOS).casefold().split())
def atomic(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(data,f,ensure_ascii=False,indent=2); f.write('\n')
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def validate(entries):
    if not isinstance(entries,list): raise ValueError('Vocabulary must be a JSON array')
    result=[]; owners={}
    for e in entries:
        if not isinstance(e,dict) or not isinstance(e.get('term'),str) or not isinstance(e.get('aliases',[]),list): raise ValueError('Expected {term: string, aliases: [strings]}')
        term=e['term'].strip(); aliases=e.get('aliases',[])
        if not term or '\n' in term or not all(isinstance(a,str) and a.strip() and '\n' not in a for a in aliases): raise ValueError('Empty or invalid term/alias')
        for a in [term,*aliases]:
            n=norm(a)
            if n in owners and owners[n]!=term: raise ValueError(f'Conflicting spelling: {a} -> {owners[n]} / {term}')
            owners[n]=term
        if not any(norm(x['term'])==norm(term) for x in result): result.append({'term':term,'aliases':list(dict.fromkeys(a.strip() for a in aliases if norm(a)!=norm(term)))})
        else: raise ValueError(f'Duplicate term: {term}')
    return result

def load(path):
    path=Path(path)
    if not path.exists():
        if path.resolve()==DEFAULT.resolve(): return []
        raise FileNotFoundError(path)
    return validate(json.loads(path.read_text(encoding='utf-8-sig')))

def parse_lines(text):
    entries=[]
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'): continue
        term, sep, aliases=line.partition('=')
        entries.append({'term':term.strip(),'aliases':[a.strip() for a in aliases.split('|') if a.strip()] if sep else []})
    return validate(entries)

def as_lines(entries): return '\n'.join(e['term']+(' = '+' | '.join(e['aliases']) if e['aliases'] else '') for e in entries)

def with_keywords(entries, keywords):
    entries=copy.deepcopy(entries); seen={norm(a) for e in entries for a in [e['term'],*e['aliases']]}
    for t in re.split(r'[,;\n]',keywords or ''):
        t=t.strip()
        if t and norm(t) not in seen: entries.append({'term':t,'aliases':[]}); seen.add(norm(t))
    return validate(entries)

def make_pattern(s):

    return r'\s+'.join(''.join("[’'ʼ‘]" if c in "’'ʼ‘" else re.escape(c) for c in part) for part in s.split())

def distance(a,b):

    prevprev=None; prev=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        cur=[i]
        for j,y in enumerate(b,1):
            v=min(prev[j]+1,cur[j-1]+1,prev[j-1]+(x!=y))
            if i>1 and j>1 and x==b[j-2] and a[i-2]==y: v=min(v,prevprev[j-2]+1)
            cur.append(v)
        prevprev,prev=prev,cur
    return prev[-1]

class Vocabulary:
    def __init__(self,entries):
        self.entries=validate(entries); self.mapping={norm(a):e['term'] for e in self.entries for a in e['aliases']}; self.canonical={norm(e['term']) for e in self.entries}

        all_terms=[a for e in self.entries for a in [e['term'],*e['aliases']]]
        self.pattern=re.compile(r'(?<!\w)(?:'+'|'.join(make_pattern(a) for a in sorted(all_terms,key=len,reverse=True))+r')(?!\w)',re.I) if all_terms else None
        self.fuzzy=[(norm(e['term']),e['term']) for e in self.entries if len(e['term'])>=5 and WORD.fullmatch(e['term'])]
        self.known=self.canonical|set(self.mapping); self.memo={}
    def hints(self,extra='',limit=600):
        vals=[t.strip() for t in re.split(r'[,;\n]',extra or '') if t.strip()]+[e['term'] for e in self.entries]
        included=[]; seen=set(); omitted=0
        for t in vals:
            if norm(t) in seen: continue
            seen.add(norm(t))
            if len(', '.join(included+[t]))<=limit: included.append(t)
            else: omitted+=1
        return ', '.join(included), omitted
    def replace(self,text):
        changes=[]
        def sub(m):
            old=m.group(); new=self.mapping.get(norm(old))
            if new is None or norm(old) in self.canonical: return old
            changes.append({'before':old,'after':new,'original_offset':m.start()}); return new
        return (self.pattern.sub(sub,text) if self.pattern else text),changes
    def candidate(self,word):
        n=norm(word)
        if n in self.memo: return self.memo[n]
        result=[]
        if len(n)>=5 and n not in self.known:
            for canonical,display in self.fuzzy:
                if abs(len(n)-len(canonical))>2: continue

                if n[0]!=canonical[0]: continue
                d=distance(n,canonical); score=1-d/max(len(n),len(canonical))
                if d<=2 and score>=.75: result.append((score,display))
        result.sort(key=lambda x:(-x[0],x[1])); self.memo[n]=result[:3]; return self.memo[n]
    def correct(self,data):
        out=copy.deepcopy(data); report={'changes':[],'suggestions':[],'policy':'explicit aliases only; fuzzy matches are suggestions; raw words and segments retained'}
        for i,row in enumerate(out['turns']):
            old=row['text']; new,changes=self.replace(old)
            if changes:
                row['text_original']=old; row['text']=new; row['term_corrections']=changes
                report['changes'] += [dict(c,turn=i+1,start=row['start'],speaker=row['speaker']) for c in changes]
            found=[]; seen=set()
            for m in WORD.finditer(new):
                w=m.group(); key=norm(w)
                if key in seen: continue
                seen.add(key); candidates=self.candidate(w)
                if candidates: found.append({'word':w,'candidates':[{'term':term,'score':round(score,3)} for score,term in candidates]})
            if found:
                row['term_suggestions']=found
                row['flags']=list(dict.fromkeys(row.get('flags',[])+['vocabulary-review']))
                report['suggestions'] += [dict(c,turn=i+1,start=row['start'],speaker=row['speaker']) for c in found]
        out['vocabulary']={'entries':self.entries, 'report':report, 'word_timings':'original ASR; corrected text is turn-level only'}

        out['settings']={**out.get('settings',{}),'vocabulary_revision':hashlib.sha256(json.dumps(self.entries,ensure_ascii=False,sort_keys=True).encode()).hexdigest()}
        return out,report

def corrected_export(dest,data,formats,vocab,chapters=False,chapter_gap=30):
    import stt_plus as s
    out,report=vocab.correct(data); target=Path(dest)/'terms_corrected'; target.mkdir(parents=True,exist_ok=True)

    s.export_all_original(target,out,formats,chapters,chapter_gap) if hasattr(s,'export_all_original') else s.export_all(target,out,formats,chapters,chapter_gap)
    atomic(target/'vocabulary_report.json',report)
    with (target/'vocabulary_report.csv').open('w',encoding='utf-8-sig',newline='') as f:
        wr=csv.writer(f); wr.writerow(['type','turn','start_seconds','speaker','original','replacement_or_suggestions'])
        def safe(s):
            s=str(s); return "'"+s if s.startswith(('=','+','-','@','\t','\r')) else s
        for c in report['changes']: wr.writerow(['corrected',c['turn'],c['start'],safe(c['speaker']),safe(c['before']),safe(c['after'])])
        for c in report['suggestions']: wr.writerow(['review',c['turn'],c['start'],safe(c['speaker']),safe(c['word']),safe(' | '.join(x['term'] for x in c['candidates']))])
    print(f'Vocabulary: {len(report["changes"])} corrected, {len(report["suggestions"])} to review -> {target}',flush=True)
    return target

def apply_existing(path,formats,vocab):
    path=Path(path)
    if not path.exists(): raise FileNotFoundError(path)
    files=[path] if path.is_file() else sorted(p for p in path.rglob('transcript.json') if not ({'.cache','terms_corrected'} & set(p.relative_to(path).parts)))
    if path.is_file() and path.parent.name=='terms_corrected': raise ValueError('Choose the original machine transcript, not the corrected copy')
    if path.is_dir() and path.name=='terms_corrected': raise ValueError('Choose the original transcript folder')
    if not files: raise ValueError('No original transcript.json files found')
    for p in files:
        data=json.loads(p.read_text(encoding='utf-8-sig'))
        corrected_export(p.parent,data,formats,vocab,chapter_gap=30)

def run_stt(args,vocab):
    import stt_plus as s
    args=list(args)
    if args and args[0]=='--': args.pop(0)
    parsed=s.parser().parse_args(args)
    if parsed.gui: raise ValueError('Use stt_terms.py edit for vocabulary GUI; run takes STT CLI options')
    hints,omitted=vocab.hints(parsed.hotwords or '')
    if hints: args+=['--hotwords',hints]
    print(f'Vocabulary: {len(vocab.entries)} terms; {omitted} omitted from length-limited Whisper hints',flush=True)
    original=s.export_all; s.export_all_original=original
    def export(dest,data,formats,chapters=False,chapter_gap=30):
        original(dest,data,formats,chapters,chapter_gap)
        if vocab.entries: corrected_export(dest,data,formats,vocab,chapters,chapter_gap)
    s.export_all=export; old=sys.argv
    try:
        sys.argv=[str(ROOT/'stt_plus.py'),*args]; return s.main()
    finally:
        sys.argv=old; s.export_all=original; del s.export_all_original


EXTS={'.txt','.md','.csv','.tsv','.json','.log','.docx','.xlsx','.pdf'}
MAX_BYTES=20*1024*1024

def document_lines(p):
    ext=p.suffix.lower()
    if ext=='.docx':
        from docx import Document
        d=Document(p)
        yield from (x.text for x in d.paragraphs)
        for table in d.tables:
            for row in table.rows: yield ' | '.join(c.text for c in row.cells)
    elif ext=='.xlsx':
        from openpyxl import load_workbook
        wb=load_workbook(p,read_only=True,data_only=True)
        try:
            for ws in wb:
                for row in ws.iter_rows(values_only=True): yield ws.title+': '+' | '.join(str(v) for v in row if v is not None)
        finally: wb.close()
    elif ext=='.pdf':
        from pypdf import PdfReader
        for i,page in enumerate(PdfReader(p).pages,1): yield f'Page {i}: '+(page.extract_text() or '')
    else:
        raw=p.read_bytes()
        for enc in ('utf-8-sig','utf-16' if raw[:2] in (b'\xff\xfe',b'\xfe\xff') else 'cp1251'):
            try: text=raw.decode(enc); break
            except UnicodeError: continue
        else: text=raw.decode('utf-8',errors='replace')
        yield from text.splitlines()

def search(folder,query,limit=30,max_files=2000):
    root=Path(folder).expanduser().resolve(); q=norm(query)
    if not root.is_dir(): raise ValueError('Choose an accessible local folder')
    if not q: raise ValueError('Enter search text')
    matches=[]; skipped=[]; scanned=0; stopped=False
    for current,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[d for d in dirs if not d.startswith('.') and d not in {'__pycache__','terms_corrected'} and not (Path(current)/d).is_symlink()]
        for name in files:
            p=Path(current)/name
            if name.startswith(('~$','.')) or p.suffix.lower() not in EXTS or p.is_symlink(): continue
            if scanned>=max_files or len(matches)>=limit: stopped=True; break
            scanned+=1
            try:
                if p.stat().st_size>MAX_BYTES: skipped.append((str(p),'over 20 MiB')); continue
                for i,line in enumerate(document_lines(p),1):

                    display=' '.join(unicodedata.normalize('NFC',line).split()); n=norm(display); at=n.find(q)
                    if at>=0:
                        m=re.search(make_pattern(query.strip()),display,re.I)
                        if m: at=m.start(); end=m.end()
                        else: end=at+len(q)
                        snippet=display[max(0,at-90):end+130]
                        matches.append({'file':str(p),'line_or_record':i,'context':snippet})
                        if len(matches)>=limit: stopped=True; break
            except Exception as e: skipped.append((str(p),str(e)))
        if stopped: break
    return {'query':query,'matches':matches,'scanned':scanned,'skipped':skipped,'limit_reached':stopped}

def search_text(result):
    lines=[f'Files examined: {result["scanned"]}; matches: {len(result["matches"])}'+(' (limit reached; results may be incomplete)' if result['limit_reached'] else '')]
    for r in result['matches']: lines += [f'{r["file"]} [{r["line_or_record"]}]',r['context'],'']
    for p,e in result['skipped'][:20]: lines.append(f'Skipped: {p} — {e}')
    if len(result['skipped'])>20: lines.append(f'... {len(result["skipped"])-20} more skipped')
    return '\n'.join(lines)

def edit(path,locale=None):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    import threading,queue
    from gui import load_config
    lang=locale or load_config()['locale']; tr=lambda en,uk:uk if lang=='uk' else en
    root=tk.Tk(); root.title('Sovereign Transcription Toolkit · '+tr('Vocabulary','Словник')); root.geometry('850x650'); root.minsize(600,450)
    tabs=ttk.Notebook(root); tabs.pack(fill='both',expand=True,padx=12,pady=12)
    v=ttk.Frame(tabs,padding=12); k=ttk.Frame(tabs,padding=12); tabs.add(v,text=tr('Vocabulary','Словник')); tabs.add(k,text=tr('Document search','Пошук документів'))
    active=Path(path).resolve(); pathlabel=tk.StringVar(value=str(active))
    v.columnconfigure(0,weight=1); v.rowconfigure(2,weight=1)
    ttk.Label(v,textvariable=pathlabel,wraplength=540).grid(row=0,column=0,sticky='ew')
    ttk.Label(v,text=tr('Correct term = alias 1 | alias 2\nOne term per line. A correct spelling alone is also accepted.','Правильний термін = помилка 1 | помилка 2\nОдин термін на рядок. Можна вводити лише правильне написання.'),justify='left').grid(row=1,column=0,sticky='w',pady=8)
    area=ttk.Frame(v); area.grid(row=2,column=0,sticky='nsew'); area.rowconfigure(0,weight=1); area.columnconfigure(0,weight=1)
    field=tk.Text(area,wrap='word',undo=True,font=('Segoe UI',12),height=6,width=40); field.grid(row=0,column=0,sticky='nsew')
    scroll=ttk.Scrollbar(area,orient='vertical',command=field.yview); scroll.grid(row=0,column=1,sticky='ns'); field.configure(yscrollcommand=scroll.set)
    field.insert('1.0',as_lines(load(active)))
    saved_text=field.get('1.0','end-1c')
    status=tk.StringVar(value=tr('Ctrl+S — save vocabulary','Ctrl+S — зберегти словник'))
    bar=ttk.Frame(v); bar.grid(row=3,column=0,sticky='ew',pady=(8,4))
    ttk.Label(v,textvariable=status,wraplength=540).grid(row=4,column=0,sticky='ew')
    def save(as_new=False):
        nonlocal active,saved_text
        try:
            text=field.get('1.0','end-1c'); entries=parse_lines(text); target=active
            if as_new:
                f=filedialog.asksaveasfilename(parent=root,defaultextension='.json',filetypes=[('JSON','*.json')],initialdir=str(active.parent),initialfile=active.name)
                if not f:return False
                target=Path(f).resolve()
            atomic(target,entries)
            active=target; saved_text=text; pathlabel.set(str(active)); status.set(tr(f'Saved terms: {len(entries)}',f'Збережено термінів: {len(entries)}'))
            return True
        except Exception as e:
            status.set(tr('Not saved — check the data','Не збережено — перевірте дані')); messagebox.showerror(tr('Could not save','Не вдалося зберегти'),str(e),parent=root); return False
    def can_leave():
        if field.get('1.0','end-1c')==saved_text:return True
        answer=messagebox.askyesnocancel(tr('Unsaved changes','Незбережені зміни'),tr('Save vocabulary changes?','Зберегти зміни у словнику?'),parent=root)
        if answer is None:return False
        return save() if answer else True
    def open_vocab():
        nonlocal active,saved_text
        if not can_leave():return
        p=filedialog.askopenfilename(parent=root,filetypes=[('JSON','*.json')]);
        if not p:return
        try:
            entries=load(p); active=Path(p).resolve(); pathlabel.set(str(active)); field.delete('1.0','end'); field.insert('1.0',as_lines(entries)); saved_text=field.get('1.0','end-1c'); status.set(tr(f'Loaded terms: {len(entries)}',f'Відкрито термінів: {len(entries)}'))
        except Exception as e: messagebox.showerror('STT',str(e),parent=root)
    def close():
        if can_leave():root.destroy()
    def shortcut(event):
        if tabs.select()==str(v):save()
        return 'break'
    for label,fn in [(tr('Save','Зберегти'),save),(tr('Save as','Зберегти як'),lambda:save(True)),(tr('Open','Відкрити'),open_vocab)]: ttk.Button(bar,text=label,command=fn).pack(side='left',padx=4)
    root.bind('<Control-s>',shortcut); root.bind('<Control-S>',shortcut); root.protocol('WM_DELETE_WINDOW',close)
    ttk.Label(k,text=tr('Local Google Drive folder or any folder containing documents','Локальна папка Google Drive або будь-яка папка з документами')).pack(anchor='w')
    folder=tk.StringVar(); query=tk.StringVar(); line=ttk.Frame(k); line.pack(fill='x',pady=6); ttk.Entry(line,textvariable=folder).pack(side='left',fill='x',expand=True); ttk.Button(line,text=tr('Browse','Огляд'),command=lambda:folder.set(filedialog.askdirectory() or folder.get())).pack(side='left')
    ttk.Entry(k,textvariable=query).pack(fill='x',pady=5); output=tk.Text(k,wrap='word'); q=queue.Queue()
    def go():
        f,t=folder.get(),query.get()
        if not f or not t: messagebox.showinfo('STT',tr('Choose a folder and enter a query','Виберіть папку та введіть запит')); return
        btn.configure(state='disabled'); output.delete('1.0','end'); output.insert('end',tr('Searching…','Пошук…'))
        def work():
            try: q.put(search_text(search(f,t)))
            except Exception as e: q.put(str(e))
        threading.Thread(target=work,daemon=True).start()
    btn=ttk.Button(k,text=tr('Search','Знайти'),command=go); btn.pack(anchor='w',pady=5); output.pack(fill='both',expand=True)
    def poll():
        try:
            s=q.get_nowait(); output.delete('1.0','end'); output.insert('end',s); btn.configure(state='normal')
        except queue.Empty: pass
        root.after(150,poll)
    root.after(150,poll); root.mainloop()

def main():
    p=argparse.ArgumentParser(description='Local vocabulary editor, correction and document search.'); sub=p.add_subparsers(dest='command',required=True)
    for name in ('edit','run','apply'):
        a=sub.add_parser(name); a.add_argument('--vocab',type=Path,default=DEFAULT)
        if name=='edit': a.add_argument('--locale',choices=('en','uk'))
        if name!='edit': a.add_argument('--keywords',default='',help='Comma-separated correct terms for this run only')
        if name=='run': a.add_argument('stt_args',nargs=argparse.REMAINDER,help='After --, pass original Sovereign Transcription Toolkit options')
        if name=='apply': a.add_argument('input',type=Path,nargs='?',default=Path('transcripts')); a.add_argument('--format',default=FORMATS)
    a=sub.add_parser('search'); a.add_argument('folder',type=Path); a.add_argument('query'); a.add_argument('--limit',type=int,default=30); a.add_argument('--max-files',type=int,default=2000)
    a=p.parse_args()
    try:
        if a.command=='edit': edit(a.vocab,a.locale); return 0
        if a.command=='search':
            if a.limit<1 or a.max_files<1: raise ValueError('Limits must be positive')
            print(search_text(search(a.folder,a.query,a.limit,a.max_files))); return 0
        vocab=Vocabulary(with_keywords(load(a.vocab),a.keywords))
        if a.command=='run': return run_stt(a.stt_args,vocab)
        import stt_plus as s
        formats={x.strip().lower() for x in a.format.split(',')}
        if not formats or formats-s.FORMATS: raise ValueError('Invalid export formats')
        if not vocab.entries: raise ValueError('Vocabulary is empty; edit it or use --keywords')
        apply_existing(a.input,formats,vocab); return 0
    except (ValueError,OSError,ImportError) as e: print(f'STT Vocabulary: {e}',file=sys.stderr); return 1

if __name__=='__main__': sys.exit(main() or 0)
