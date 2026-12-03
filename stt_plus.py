#!/usr/bin/env python3

from __future__ import annotations
import argparse, contextlib, csv, gc, hashlib, html, inspect, json, logging, math, os, queue, re, shutil, signal, subprocess, sys, threading, time, wave
from datetime import datetime
from pathlib import Path
from collections import Counter
import stt_core as core

VERSION = '7.0.1'
FORMATS = {'md','html','txt','srt','json','vtt','csv','docx','xlsx','ass'}
PRESETS = {'fast':('small',False), 'balanced':('medium',False), 'accurate':('large-v3',False), 'meeting':('large-v3',True), 'conference':('large-v3',True), 'evidence':('large-v3',True), 'live':('large-v3',False)}
LOG = core.logger
RATE=16000

def atomic_json(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,default=lambda x:x.item() if hasattr(x,'item') else str(x)),encoding='utf-8')
    os.replace(tmp,path)

def read_json(path): return json.loads(path.read_text(encoding='utf-8'))
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def stable_key(obj): return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()[:20]
def fmt(t, mode='hms'): return core.format_timestamp(t,mode)
def supported(fn, kw):
    p=inspect.signature(fn).parameters
    return kw if any(v.kind==v.VAR_KEYWORD for v in p.values()) else {k:v for k,v in kw.items() if k in p}
def run(cmd):
    p=subprocess.run([str(x) for x in cmd],capture_output=True,encoding='utf-8',errors='replace')
    if p.returncode: raise RuntimeError(p.stderr.strip() or f'Command failed: {cmd[0]}')
    return p.stdout

def prepare_pcm(source,path,enhance=False):
    if path.exists():
        try:
            with wave.open(str(path),'rb') as f:
                if f.getnframes()>0 and (f.getnchannels(),f.getsampwidth(),f.getframerate())==(1,2,RATE): return
        except (OSError,wave.Error,EOFError): pass
    tmp=path.with_suffix('.tmp.wav'); path.parent.mkdir(parents=True,exist_ok=True)
    cmd=['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-i',source,'-vn','-ac','1','-ar',RATE]
    if enhance: cmd+=['-af','highpass=f=70,afftdn=nf=-25,dynaudnorm=f=250:g=9']
    run(cmd+['-c:a','pcm_s16le','-rf64','never',tmp]); os.replace(tmp,path)

def pcm_read(f,start,end):
    import numpy as np
    f.setpos(start); return np.frombuffer(f.readframes(end-start),dtype='<i2').astype(np.float32)/32768

def offset_segments(segments, offset, left, right, duration):
    out=[]
    for s in segments:
        if s.get('start') is None or s.get('end') is None: continue
        a=float(s['start'])+offset; b=float(s['end'])+offset
        if not left <= (a+b)/2 < right: continue
        q=dict(s,start=max(0,a),end=min(duration,max(a,b)))
        q['words']=[{**w, **{k:max(0,min(duration,float(w[k])+offset)) for k in ('start','end') if w.get(k) is not None}} for w in s.get('words',[]) if isinstance(w,dict)]
        out.append(q)
    return out

def flags(s,previous=None,threshold=.45):
    words=s.get('words') or []; scores=[w.get('score',w.get('probability')) for w in words]; scores=[float(x) for x in scores if isinstance(x,(float,int)) and math.isfinite(x)]
    result=[]
    if scores and sum(scores)/len(scores)<threshold: result.append('low-confidence')
    if isinstance(s.get('avg_logprob'),(float,int)) and s['avg_logprob'] < -1.0: result.append('low-logprob')
    if (s.get('no_speech_prob') or 0)>.6: result.append('possible-silence')
    if (s.get('compression_ratio') or 0)>2.4: result.append('possible-repetition')
    text=re.sub(r'\W+',' ',s.get('text','').lower()).strip(); tokens=text.split()
    if len(tokens)>=8 and len(set(tokens))/len(tokens)<.35: result.append('possible-repetition')
    if previous and text and len(tokens)>=4 and text==re.sub(r'\W+',' ',previous.get('text','').lower()).strip(): result.append('repeated-segment')
    if s.get('overlap'): result.append('overlapping-speakers')
    return sorted(set(result))

class Engine:
    def __init__(self,args,torch):
        self.a=args; self.torch=torch; self.model=None; self.align_model=None; self.align_language=None; self.fw=None; self.diarizer=None
        self.device=core._resolve_device(args.device,torch); self.compute=core._resolve_compute_type(args.compute_type,self.device)
        self.batch=args.batch_size or (max(1,min(16,int(torch.cuda.mem_get_info()[0]/2**30)-2)) if self.device=='cuda' else 4)
        self.hints=' '.join(x for x in (args.initial_prompt,args.hotwords,Path(args.dictionary).read_text(encoding='utf-8-sig') if args.dictionary else None) if x)
    def release(self):
        self.model=self.fw=self.align_model=self.diarizer=None; self.align_language=None; gc.collect(); core.clear_cuda_cache(self.device)
    def wx(self):
        import whisperx
        return whisperx
    def load(self):
        if self.model is None:
            wx=self.wx(); opts={'initial_prompt':self.hints or None,'hotwords':self.hints or None,'condition_on_previous_text':False}
            kw={'compute_type':self.compute,'vad_method':self.a.vad_method,'language':self.a.language,'task':self.a.task,'asr_options':opts,'local_files_only':self.a.offline}
            LOG.info('Loading WhisperX %s on %s, batch=%s',self.a.model,self.device,self.batch)
            self.model=wx.load_model(self.a.model,self.device,**supported(wx.load_model,kw))
        return self.model
    def faster(self,audio,model=None,language=None,beam=5):
        from faster_whisper import WhisperModel
        if self.fw is None: self.fw=WhisperModel(model or self.a.model,device=self.device,compute_type=self.compute,local_files_only=self.a.offline)
        kw={'language':language,'task':self.a.task,'beam_size':beam,'vad_filter':True,'word_timestamps':True,'condition_on_previous_text':False,'initial_prompt':self.hints or None,'hotwords':self.hints or None,'multilingual':self.a.multilingual and not language,'hallucination_silence_threshold':None if getattr(self.a,'live',False) else 2.0}
        segs,info=self.fw.transcribe(audio,**supported(self.fw.transcribe,kw))
        result=[]
        for s in segs:
            d={k:getattr(s,k) for k in ('start','end','text','avg_logprob','compression_ratio','no_speech_prob') if hasattr(s,k)}
            d['words']=[{'word':w.word,'start':w.start,'end':w.end,'probability':w.probability} for w in (s.words or [])]; result.append(d)
        return {'segments':result,'language':info.language,'language_probability':getattr(info,'language_probability',None),'duration_after_vad':getattr(info,'duration_after_vad',None)}
    def asr(self,audio):
        if self.a.multilingual:
            return self.faster(audio,language=self.a.language)
        while True:
            try:
                m=self.load(); kw={'batch_size':self.batch,'language':self.a.language,'task':self.a.task,'print_progress':False}
                return m.transcribe(audio,**supported(m.transcribe,kw))
            except Exception as e:
                if self.device!='cuda' or not any(x in str(e).lower() for x in ('out of memory','cuda_error_out_of_memory','cublas_status_alloc_failed')): raise
                if self.batch<=1: raise
                self.batch=max(1,self.batch//2); LOG.warning('GPU memory exhausted; retry with batch=%d',self.batch); self.release()
    def align(self,result,audio):
        if self.a.no_align or self.a.task=='translate' or self.a.multilingual or not result.get('segments'): return result
        lang=result.get('language') or self.a.language
        if not lang: return result
        wx=self.wx()
        if self.align_language!=lang:
            self.align_model=None; core.clear_cuda_cache(self.device)
            self.align_model=wx.load_align_model(language_code=lang,device=self.device); self.align_language=lang
        m,meta=self.align_model
        aligned=wx.align(result['segments'],m,meta,audio,self.device,return_char_alignments=False)

        for s in aligned.get('segments',[]):
            matches=[q for q in result['segments'] if min(s.get('end',0),q.get('end',0))>max(s.get('start',0),q.get('start',0))]
            if matches and 'avg_logprob' in matches[0]: s['avg_logprob']=matches[0]['avg_logprob']
        aligned['language']=lang; return aligned
    def diarize(self,pcm,result):
        token=os.getenv('HF_TOKEN') or os.getenv('HUGGING_FACE_HUB_TOKEN')
        from whisperx.diarize import DiarizationPipeline,assign_word_speakers
        self.release()
        kw={'device':self.a.diarize_device or self.device,'token':token,'use_auth_token':token}
        p=inspect.signature(DiarizationPipeline).parameters
        if 'token' in p: kw.pop('use_auth_token',None)
        else: kw.pop('token',None)
        self.diarizer=DiarizationPipeline(**supported(DiarizationPipeline,kw))
        audio=core.load_pcm_audio(pcm)
        kw={k:v for k,v in {'num_speakers':self.a.speakers,'min_speakers':self.a.min_speakers,'max_speakers':self.a.max_speakers}.items() if v is not None}
        rows=self.diarizer(audio,**supported(self.diarizer,kw))
        assigned=assign_word_speakers(rows,result)
        intervals=[{'start':float(r.start),'end':float(r.end),'speaker':str(r.speaker)} for r in rows.itertuples()]

        for s in assigned.get('segments',[]):
            overlaps=[r for r in intervals if min(r['end'],s['end'])>max(r['start'],s['start'])]
            s['overlap']=any(a['speaker']!=b['speaker'] and min(a['end'],b['end'],s['end'])>max(a['start'],b['start'],s['start']) for i,a in enumerate(overlaps) for b in overlaps[i+1:])
        self.diarizer=None; core.clear_cuda_cache(self.device); return assigned,intervals

def split_speakers(segments,threshold=.45):
    result=[]; prev=None
    for s in segments:
        marks=flags(s,prev,threshold); prev=s
        words=s.get('words') or []

        speakers={w.get('speaker') for w in words if w.get('speaker')}
        if len(speakers)>1 and all(w.get('start') is not None and w.get('end') is not None and w.get('speaker') for w in words):
            groups=[]
            for w in words:
                if not groups or groups[-1][-1]['speaker']!=w['speaker']: groups.append([])
                groups[-1].append(w)
            for g in groups: result.append({'start':g[0]['start'],'end':g[-1]['end'],'text':' '.join(w.get('word','').strip() for w in g).strip(),'speaker':g[0]['speaker'],'language':s.get('language'),'flags':marks,'words':g})
        else: result.append({'start':s['start'],'end':s['end'],'text':s.get('text','').strip(),'speaker':s.get('speaker') or 'UNKNOWN','language':s.get('language'),'flags':marks,'words':words})
    return [r for r in result if r['text']]

def merge_turns(rows,gap):
    out=[]
    for r in rows:
        if out and r['speaker']!='UNKNOWN' and r['speaker']==out[-1]['speaker'] and r.get('language')==out[-1].get('language') and r['start']-out[-1]['end']<=gap and r['end']-out[-1]['start']<=45:
            p=out[-1]; p['end']=max(p['end'],r['end']); p['text']+=' '+r['text']; p['flags']=sorted(set(p['flags']+r['flags'])); p['words']+=r['words']
        else: out.append({**r,'words':list(r['words']),'flags':list(r['flags'])})
    return out

def process(source,a,engine):
    source=source.resolve(); sha=digest(source)
    settings={k:getattr(a,k) for k in ('model','language','task','vad_method','multilingual','no_align','chunk_seconds','overlap','enhance','diarize','speakers','min_speakers','max_speakers','diarize_device','initial_prompt','hotwords','smart_retry','min_confidence')}
    settings.update(hints=engine.hints,device=engine.device,compute=engine.compute,version='6.1.0' if a.multilingual else '6.0.0')
    key=stable_key([sha,settings]); work=a.output_dir/'.cache'/key; work.mkdir(parents=True,exist_ok=True)
    base=source.stem+'-'+stable_key(str(source))[:8]; dest=a.output_dir/base; dest.mkdir(parents=True,exist_ok=True)
    pcm=work/'audio.wav'; prepare_pcm(source,pcm,a.enhance)
    notes=[]; all_segments=[]; intervals=[]
    final=work/'final.json'
    if a.resume and final.exists():
        cached=read_json(final); all_segments=cached['segments']; intervals=cached.get('intervals',[]); notes=cached.get('warnings',[]); duration=cached['duration']
        LOG.info('Cached result: %s',source.name)
    else:
        with wave.open(str(pcm),'rb') as f:
            frames=f.getnframes(); duration=frames/RATE; step=int(a.chunk_seconds*RATE); overlap=int(a.overlap*RATE); start_time=time.monotonic()
            for i,left in enumerate(range(0,frames,step)):
                right=min(frames,left+step); lo=max(0,left-overlap); hi=min(frames,right+overlap); p=work/f'chunk-{i:05}.json'
                if a.resume and p.exists() and not read_json(p).get('alignment_failed'): data=read_json(p)
                else:
                    audio=pcm_read(f,lo,hi); rawp=work/f'asr-{i:05}.json'
                    if a.resume and rawp.exists(): raw=read_json(rawp)
                    else:
                        raw=engine.asr(audio); atomic_json(rawp,raw)
                    if a.smart_retry and raw.get('segments'):

                        suspicious=sum(bool(flags(s,threshold=a.min_confidence)) for s in raw['segments'])
                        if suspicious>=max(1,len(raw['segments'])//3):
                            try:
                                engine.release(); retry=engine.faster(audio,language=a.language or raw.get('language'),beam=7); atomic_json(work/f'retry-{i:05}.json',retry)

                                notes.append(f'Chunk {i+1}: alternative recognition saved in cache for review.')
                            except Exception as e: notes.append(f'Chunk {i+1}: retry failed: {e}')
                    alignment_failed=False
                    try: aligned=engine.align(raw,audio)
                    except Exception as e: notes.append(f'Chunk {i+1}: alignment failed: {e}'); aligned=raw; alignment_failed=True
                    lang=aligned.get('language'); data={'segments':offset_segments([{**s,'language':s.get('language') or lang} for s in aligned.get('segments',[])],lo/RATE,left/RATE,right/RATE+(1e-8 if right==frames else 0),duration),'warnings':([n for n in notes if n.startswith(f'Chunk {i+1}:')]),'alignment_failed':alignment_failed}
                    atomic_json(p,data)
                all_segments.extend(data['segments']); notes=list(dict.fromkeys(notes+data.get('warnings',[])))
                elapsed=max(time.monotonic()-start_time,.001); done=right/RATE; speed=done/elapsed; eta=(duration-done)/speed
                LOG.info('%s | ASR+align %5.1f%% | %s / %s | %.2fx | ETA %s%s',source.name,100*right/frames,fmt(done),fmt(duration),speed,fmt(eta), (' | GPU free %.1f GiB'%(engine.torch.cuda.mem_get_info()[0]/2**30)) if engine.device=='cuda' else '')
        all_segments.sort(key=lambda x:(x['start'],x['end']))
        if a.diarize and all_segments:
            try:
                assigned,intervals=engine.diarize(pcm,{'segments':all_segments}); all_segments=assigned['segments']
            except Exception as e:
                notes.append(f'Diarization failed: {e}'); LOG.exception('Diarization failed; saving transcript without verified speakers')

        if not any('alignment failed' in n.lower() or 'diarization failed' in n.lower() for n in notes): atomic_json(final,{'segments':all_segments,'intervals':intervals,'warnings':notes,'duration':duration})
    rows=merge_turns(split_speakers(all_segments,a.min_confidence),a.max_merge_gap)
    names=read_json(Path(a.speaker_map)) if a.speaker_map else {}
    for r in rows: r['speaker']=names.get(r['speaker'],r['speaker'])
    data={'version':VERSION,'source':str(source),'sha256':sha,'duration':duration,'settings':settings,'warnings':notes,'segments':all_segments,'speaker_intervals':intervals,'turns':rows}
    export_all(dest,data,a.formats,a.chapters,a.chapter_gap)
    if getattr(a,'vocab',None) and a.vocab.entries:
        from stt_terms import corrected_export
        corrected_export(dest,data,a.formats,a.vocab,a.chapters,a.chapter_gap)
    LOG.info('Completed: %s (%s)',dest, len(rows)); return dest

def export_all(dest,data,formats,chapters=False,chapter_gap=30):
    rows=data['turns']; source=Path(data['source']); warnings=data.get('warnings',[])
    atomic_json(dest/'transcript.json',data)
    def line(r): return f"[{fmt(r['start'])} – {fmt(r['end'])}] {r['speaker']}: {r['text']}"+(' ['+', '.join(r['flags'])+']' if r['flags'] else '')
    if 'txt' in formats: (dest/'transcript.txt').write_text('\n'.join(line(r) for r in rows)+'\n',encoding='utf-8')
    if 'md' in formats:
        content=[f'# {source.name}',f'**SHA-256:** `{data["sha256"]}`',*['> '+w for w in warnings]]; prev=None; ch=0
        for r in rows:
            if chapters and (prev is None or r['start']-prev>=chapter_gap): ch+=1; content.append(f'## Chapter {ch} — {fmt(r["start"])}')
            content.append(f'**{r["speaker"]} — {fmt(r["start"])} – {fmt(r["end"])}**\n\n{r["text"]}'+('\n\n*Review: '+', '.join(r['flags'])+'*' if r['flags'] else '')); prev=r['end']
        (dest/'transcript.md').write_text('\n\n'.join(content)+'\n',encoding='utf-8')
    for ext in formats&{'srt','vtt','ass'}:
        out=['WEBVTT\n'] if ext=='vtt' else (['[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,22,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text'] if ext=='ass' else [])
        for i,r in enumerate(rows,1):
            text=(r['speaker']+': ' if r['speaker']!='UNKNOWN' else '')+r['text']
            if ext=='ass':
                def ass(t): return fmt(t,'vtt')[1:-1] if t<36000 else fmt(t,'vtt')[:-1]
                text=text.replace('\\','／').replace('{','(').replace('}',')').replace('\n','\\N'); out.append(f'Dialogue: 0,{ass(r["start"])},{ass(r["end"])},Default,,0,0,0,,{text}')
            else: out.append(f'{i}\n{fmt(r["start"],ext)} --> {fmt(r["end"],ext)}\n{text}\n')
        (dest/f'transcript.{ext}').write_text('\n'.join(out)+'\n',encoding='utf-8')
    header=['Start','End','Speaker','Language','Text','Review']; table=[[fmt(r['start']),fmt(r['end']),r['speaker'],r.get('language') or '',r['text'],', '.join(r['flags'])] for r in rows]
    if 'csv' in formats:
        with (dest/'transcript.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f); w.writerow(header); w.writerows([["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v for v in row] for row in table])
    if 'xlsx' in formats:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, PatternFill
        wb=Workbook(); ws=wb.active; ws.title='Transcript'; ws.append(header)
        for row in table:
            ws.append(row)
            for c in ws[ws.max_row]: c.data_type='s'; c.alignment=Alignment(vertical='top',wrap_text=True)
        for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='24476A')
        for col,width in zip('ABCDEF',[16,16,24,12,100,30]): ws.column_dimensions[col].width=width
        ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions; wb.save(dest/'transcript.xlsx')
    if 'docx' in formats:
        from docx import Document
        d=Document(); d.add_heading(source.name,0); d.add_paragraph('SHA-256: '+data['sha256'])
        for w in warnings: d.add_paragraph(w)
        for r in rows:
            d.add_paragraph(f'{r["speaker"]} | {fmt(r["start"])} – {fmt(r["end"])}').runs[0].bold=True; d.add_paragraph(r['text'])
            if r['flags']: d.add_paragraph('Review: '+', '.join(r['flags']))
        d.save(dest/'transcript.docx')
    if 'html' in formats: write_editor(dest/'transcript.html',data)

def write_editor(path,data):
    source=Path(data['source']); rel=os.path.relpath(source,path.parent).replace(os.sep,'/') if source.drive.lower()==path.drive.lower() else source.as_uri()
    from urllib.parse import quote
    url=rel if rel.startswith('file:') else quote(rel,safe='/:')
    payload=json.dumps(data['turns'],ensure_ascii=False).replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
    key='stt:'+data['sha256']+':'+stable_key(data.get('settings',{}))
    template=Path(__file__).with_name('editor.html').read_text(encoding='utf-8')

    values={'TITLE':html.escape(source.name),'MEDIA':html.escape(url,quote=True),'ROWS':payload,'KEY':json.dumps(key),'WARNINGS':html.escape('\n'.join(data.get('warnings',[]))),'TAG':'video' if source.suffix.lower() in {'.mp4','.mov','.webm'} else 'audio'}
    path.write_text(re.sub(r'@@(TITLE|MEDIA|ROWS|KEY|WARNINGS|TAG)@@',lambda m:values[m[1]],template),encoding='utf-8')

def device_list():
    import pyaudiowpatch as pa
    with pa.PyAudio() as p:
        for d in p.get_device_info_generator():
            if d['maxInputChannels']>0: print(f"{d['index']:3} | {'SYSTEM' if d.get('isLoopbackDevice') else 'MIC':6} | {d['name']} | {int(d['defaultSampleRate'])} Hz")

def wave_write(path,raw,rate=RATE,channels=1):
    tmp=path.with_suffix('.tmp.wav')
    with wave.open(str(tmp),'wb') as f: f.setnchannels(channels); f.setsampwidth(2); f.setframerate(rate); f.writeframes(raw)
    os.replace(tmp,path)

def capture_source(kind,device_index,session,seconds,stop,errors,start_gate,ready,duration=0):
    path=session/kind; path.mkdir(exist_ok=True)
    try:
        import pyaudiowpatch as pa
        with pa.PyAudio() as p:
            if device_index is not None: d=p.get_device_info_by_index(device_index)
            elif kind=='system': d=p.get_default_wasapi_loopback()
            else: d=p.get_default_input_device_info()
            if kind=='system' and not d.get('isLoopbackDevice'): raise RuntimeError('Selected system input is not a WASAPI loopback device')
            if kind=='mic' and d.get('isLoopbackDevice'): raise RuntimeError('Selected mic is a loopback device')
            rate=int(d['defaultSampleRate']); channels=int(d['maxInputChannels']); size=2*channels; block=max(128,int(rate*.1)); target=int(rate*seconds)*size
            LOG.info('Capture %s: %s (%d Hz, %d channels)',kind,d['name'],rate,channels)
            with p.open(format=pa.paInt16,channels=channels,rate=rate,input=True,input_device_index=int(d['index']),frames_per_buffer=block,start=False) as stream:
                ready.set(); start_gate.wait()
                if stop.is_set(): return
                stream.start_stream(); buf=bytearray(); i=0; captured=0; limit=round(duration*rate) if duration else None
                try:
                    while not stop.is_set() and (limit is None or captured<limit):

                        n=block if limit is None else min(block,limit-captured)
                        raw=stream.read(n,exception_on_overflow=True); buf.extend(raw); captured+=len(raw)//size
                        while len(buf)>=target:
                            wave_write(path/f'{i:07}.wav',bytes(buf[:target]),rate,channels); del buf[:target]; i+=1
                finally:
                    if buf: wave_write(path/f'{i:07}.wav',bytes(buf),rate,channels)
    except Exception as e: errors.put((kind,str(e))); stop.set(); ready.set(); LOG.exception('Capture %s stopped',kind)
    finally: (path/'DONE').touch()

def normalise_live(p):
    import numpy as np
    from scipy.signal import resample_poly
    with wave.open(str(p),'rb') as f:
        rate=f.getframerate(); channels=f.getnchannels(); x=np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype(np.float32).reshape(-1,channels).mean(axis=1)/32768
    div=math.gcd(rate,RATE)
    return resample_poly(x,RATE//div,rate//div).astype(np.float32) if rate!=RATE else x

def mix_live(paths):
    import numpy as np
    arrays=[normalise_live(p) for p in paths]; n=max(map(len,arrays)); out=np.zeros(n,dtype=np.float32)
    for x in arrays: out[:len(x)]+=x/len(arrays)
    return (np.clip(out,-1,32767/32768)*32768).astype('<i2').tobytes()

def assemble_live(session):
    files=sorted(p for p in (session/'mixed').glob('*.wav') if re.fullmatch(r'\d{7}\.wav',p.name))
    if not files: raise RuntimeError('No captured audio chunks')
    target=session/'recording.wav'; tmp=target.with_suffix('.tmp.wav')
    with wave.open(str(tmp),'wb') as dst:
        dst.setnchannels(1); dst.setsampwidth(2); dst.setframerate(RATE)
        for p in files:
            with wave.open(str(p),'rb') as f: dst.writeframesraw(f.readframes(f.getnframes()))
    os.replace(tmp,target); return target

def live(a,torch):
    import copy
    import pyaudiowpatch
    session=a.output_dir/'live'/datetime.now().strftime('%Y%m%d-%H%M%S-%f'); session.mkdir(parents=True); (session/'mixed').mkdir()
    stop=threading.Event(); gate=threading.Event(); errors=queue.Queue(); jobs=queue.Queue(); kinds=['system','mic'] if a.live_source=='both' else [a.live_source]
    ready=[threading.Event() for _ in kinds]; threads=[]
    for k,r in zip(kinds,ready):
        t=threading.Thread(target=capture_source,args=(k,a.system_device if k=='system' else a.mic_device,session,a.live_chunk,stop,errors,gate,r,a.live_duration)); t.start(); threads.append(t)
    la=copy.copy(a); la.model=a.live_model; la.device=a.live_device; la.compute_type='auto'; la.batch_size=1; la.multilingual=not bool(a.language); la.task='transcribe'
    draft_errors=[]; draft_stats={'windows':0,'empty_windows':0,'segments':0,'skipped_short_chunks':0};
    def recognise():
        from stt_live import Windows,owned_segments,rms_db,language_windows
        eng=None; windows=Windows(RATE,a.live_overlap)
        try:
            eng=Engine(la,torch)
            with (session/'draft.txt').open('a',encoding='utf-8',buffering=1) as txt,(session/'draft.jsonl').open('a',encoding='utf-8',buffering=1) as jf,(session/'draft_windows.jsonl').open('a',encoding='utf-8',buffering=1) as meta,(session/'draft_corrected.txt').open('a',encoding='utf-8',buffering=1) as corrected:
                def decode(job):
                    if job is None: return
                    audio,base,left,right=job
                    if right<=left: return
                    stat={'start':left,'end':right,'window_start':base,'window_seconds':len(audio)/RATE,'rms_dbfs':rms_db(audio),'language':None,'language_probability':None,'segments':0}
                    draft_stats['windows']+=1
                    try:
                        raw=eng.faster(audio,model=la.model,language=la.language,beam=a.live_beam)
                        stat.update(language=raw.get('language'),language_probability=raw.get('language_probability'),duration_after_vad=raw.get('duration_after_vad'))
                        for s in owned_segments(raw.get('segments',[]),base,left,right):
                            s['language']=s.get('language') or raw.get('language'); s['language_probability']=raw.get('language_probability'); s['language_scope']='window estimate, not verified per word'; s['flags']=flags(s,threshold=a.min_confidence)
                            line=f"[{fmt(s['start'])}] {s['text'].strip()}"; txt.write(line+'\n'); jf.write(json.dumps(s,ensure_ascii=False)+'\n'); stat['segments']+=1; draft_stats['segments']+=1
                            v=getattr(a,'vocab',None); new,changes=v.replace(s['text']) if v else (s['text'],[])
                            corrected.write(f"[{fmt(s['start'])}] {new.strip()}\n")
                            print(f"[{fmt(s['start'])}] {new.strip()}",flush=True)
                        if not stat['segments']: draft_stats['empty_windows']+=1
                    except Exception as e:
                        stat['error']=str(e); draft_errors.append({'start':left,'end':right,'error':str(e)}); LOG.exception('Draft window failed; recording continues')
                    finally: meta.write(json.dumps(stat,ensure_ascii=False)+'\n')
                def decode_job(job):
                    for window in language_windows(job,RATE,a.live_language_window if not la.language else 0): decode(window)
                while True:
                    job=jobs.get()
                    if job is None: break
                    p,offset=job
                    try:
                        audio=core.load_pcm_audio(p)

                        if len(audio)<RATE*.25 and not a.live_overlap:
                            draft_stats['skipped_short_chunks']+=1; continue
                        decode_job(windows.push(audio))
                    except Exception as e:
                        draft_errors.append({'start':offset,'error':str(e)}); LOG.exception('Draft chunk failed; recording continues')
                decode_job(windows.finish())
        except Exception as e:
            draft_errors.append({'error':str(e)}); LOG.exception('Draft worker failed; recording continues')
        finally:
            if eng: eng.release()
    worker=threading.Thread(target=recognise); worker.start(); idx=0; offset=0.; started=time.monotonic()
    LOG.info('LIVE recording directory: %s | stop with Ctrl+C',session)
    def stop_handler(*_): stop.set()
    old=signal.signal(signal.SIGINT,stop_handler)
    try:
        for r in ready:
            if not r.wait(15): stop.set(); raise RuntimeError('Audio input did not start')
        gate.set(); started=time.monotonic()
        while True:
            if a.stop_file and Path(a.stop_file).exists(): stop.set()
            if a.live_duration and time.monotonic()-started>=a.live_duration+3: stop.set()
            paths=[session/k/f'{idx:07}.wav' for k in kinds]
            done=[(session/k/'DONE').exists() for k in kinds]
            if all(p.exists() or d for p,d in zip(paths,done)):
                exists=[p for p in paths if p.exists()]
                if not exists and all(done): break
                if exists:
                    p=session/'mixed'/f'{idx:07}.wav'; raw=mix_live(exists); wave_write(p,raw); jobs.put((p,offset)); offset+=len(raw)/2/RATE; idx+=1
                    from stt_live import rms_db
                    import numpy as np
                    level=rms_db(np.frombuffer(raw,dtype='<i2').astype(np.float32)/32768)
                    LOG.info('Recorded %s | draft queue %d | level %.1f dBFS',fmt(offset),jobs.qsize(),level)
                    continue
            time.sleep(.1)
    finally:
        stop.set(); gate.set()
        for t in threads: t.join()
        jobs.put(None); worker.join(); signal.signal(signal.SIGINT,old)
    failures=[]
    while not errors.empty(): failures.append(errors.get())
    atomic_json(session/'capture.json',{'sources':kinds,'errors':failures,'seconds':offset,'chunks':idx,'draft_model':a.live_model,'draft_errors':draft_errors,'draft_stats':draft_stats,'live_overlap':a.live_overlap,'live_beam':a.live_beam,'live_language_window':a.live_language_window,'language':a.language or 'auto'})
    if failures: LOG.error('Capture had errors: %s',failures)
    recording=assemble_live(session); LOG.info('Saved: %s',recording)
    if not a.no_final:
        eng=Engine(a,torch)
        try: process(recording,a,eng)
        finally: eng.release()
    if draft_errors: LOG.warning('Draft had %d error(s); see capture.json',len(draft_errors))
    return 1 if failures or draft_errors else 0

def doctor():
    import importlib.metadata as md
    for p in ('torch','torchaudio','torchcodec','whisperx','faster-whisper','ctranslate2','pyannote.audio','PyAudioWPatch','scipy','python-docx','openpyxl'):
        try: print(p,md.version(p))
        except md.PackageNotFoundError: print(p,'NOT INSTALLED')
    for x in ('ffmpeg','ffprobe','nvidia-smi'): print(x,shutil.which(x))
    import torch
    print('CUDA:',torch.cuda.is_available(), 'torch CUDA:',torch.version.cuda)
    if torch.cuda.is_available(): print('GPU:',torch.cuda.get_device_name(), 'free/total GiB:',[round(x/2**30,2) for x in torch.cuda.mem_get_info()])
    try:
        from torchcodec.decoders import AudioDecoder
        print('TorchCodec: import OK')
    except Exception as e: print('TorchCodec:',e)
    try:
        import ctranslate2
        print('CTranslate2 CUDA compute:',ctranslate2.get_supported_compute_types('cuda') if torch.cuda.is_available() else 'unavailable')
    except Exception as e: print('CTranslate2:',e)
    try: device_list()
    except Exception as e: print('WASAPI:',e)
    print('HF token configured:',bool(os.getenv('HF_TOKEN') or os.getenv('HUGGING_FACE_HUB_TOKEN')))
    return 0

def parser():
    p=argparse.ArgumentParser(description='Sovereign Transcription Toolkit: batch / system audio live / editor')
    p.add_argument('input',nargs='?',type=Path,default=Path('input')); p.add_argument('--version',action='version',version=VERSION)
    p.add_argument('--preset',choices=PRESETS,default='accurate'); p.add_argument('--model'); p.add_argument('--device',choices=['auto','cuda','cpu'],default='auto'); p.add_argument('--compute-type',choices=['auto','float16','float32','int8','int8_float16'],default='auto'); p.add_argument('--batch-size',type=int,default=0); p.add_argument('--language'); p.add_argument('--task',choices=['transcribe','translate'],default='transcribe'); p.add_argument('--multilingual',action='store_true'); p.add_argument('--initial-prompt'); p.add_argument('--hotwords'); p.add_argument('--dictionary'); p.add_argument('--vad-method',choices=['silero','pyannote'],default='silero'); p.add_argument('--vad',action='store_true',help='Compatibility flag: internal VAD is always enabled'); p.add_argument('--no-align',action='store_true'); p.add_argument('--enhance',action='store_true'); p.add_argument('--smart-retry',action='store_true'); p.add_argument('--min-confidence',type=float,default=.45,help='Flag, do not delete, low-confidence segments'); p.add_argument('--max-merge-gap',type=float,default=1); p.add_argument('--no-normalize-text',action='store_true',help='Compatibility: v6 always preserves original text'); p.add_argument('--chunk-seconds',type=int,default=120); p.add_argument('--overlap',type=float,default=2); p.add_argument('--diarize',action=argparse.BooleanOptionalAction,default=None); p.add_argument('--diarize-device',choices=['cuda','cpu']); p.add_argument('--speakers',type=int); p.add_argument('--min-speakers',type=int); p.add_argument('--max-speakers',type=int); p.add_argument('--speaker-map'); p.add_argument('--chapters',action='store_true'); p.add_argument('--chapter-gap',type=float,default=30); p.add_argument('--format',default='md,html,txt,srt,json'); p.add_argument('-o','--output-dir',type=Path,default=Path('transcripts')); p.add_argument('--resume','--skip-existing',action='store_true'); p.add_argument('--recursive',action='store_true'); p.add_argument('--progress',action='store_true'); p.add_argument('--workers',type=int,default=1); p.add_argument('--watch',action='store_true'); p.add_argument('--watch-interval',type=int,default=5); p.add_argument('--offline',action='store_true'); p.add_argument('--doctor',action='store_true'); p.add_argument('--list-devices',action='store_true'); p.add_argument('--gui',action='store_true'); p.add_argument('--live',action='store_true'); p.add_argument('--live-source',choices=['system','mic','both'],default='system'); p.add_argument('--system-device',type=int); p.add_argument('--mic-device',type=int); p.add_argument('--live-model',default='small'); p.add_argument('--live-device',choices=['cpu','cuda','auto'],default='cpu'); p.add_argument('--live-chunk',type=float,default=8); p.add_argument('--live-overlap',type=float,default=0.75); p.add_argument('--live-beam',type=int,default=3); p.add_argument('--live-language-window',type=float,default=5,help='Independent short language-detection windows for automatic LIVE; 0 disables'); p.add_argument('--vocabulary',type=Path,help='Optional JSON vocabulary; preserves raw and corrected exports'); p.add_argument('--live-duration',type=float,default=0); p.add_argument('--stop-file'); p.add_argument('--no-final',action='store_true'); p.add_argument('--recover-live',type=Path); p.add_argument('--export-json',type=Path); p.add_argument('--log-level',choices=['debug','info','warning','error'],default='info'); return p

def main():
    a=parser().parse_args(); a.language=None if a.language=='auto' else a.language; a.output_dir=a.output_dir.resolve(); a.formats={x.strip().lower() for x in a.format.split(',')}; a.model=a.model or PRESETS[a.preset][0]; a.diarize=PRESETS[a.preset][1] if a.diarize is None else a.diarize
    if a.preset=='live' and not a.recover_live: a.live=True
    if a.preset=='conference': a.chapters=True
    if a.formats-FORMATS or not a.formats: raise SystemExit('Invalid export formats')
    if a.chunk_seconds<10 or not 0<=a.overlap<a.chunk_seconds/2 or a.live_chunk<2 or not 0<=a.live_overlap<a.live_chunk/2 or not 1<=a.live_beam<=10 or (a.live_language_window!=0 and a.live_language_window<2) or a.live_duration<0 or not 0<=a.min_confidence<=1 or a.batch_size<0 or a.watch_interval<1: raise SystemExit('Invalid chunk, confidence, batch or interval settings')
    if a.min_speakers and a.max_speakers and a.min_speakers>a.max_speakers: raise SystemExit('min-speakers > max-speakers')
    if a.gui:
        from gui import launch
        return launch() or 0
    a.vocab=None
    if a.vocabulary:
        from stt_terms import Vocabulary,load
        a.vocab=Vocabulary(load(a.vocabulary))
        a.hotwords,omitted=a.vocab.hints(a.hotwords or '')
        if omitted: print(f'Vocabulary: {omitted} terms omitted from length-limited hints',flush=True)
    core.setup_logging(a.output_dir,a.log_level,None)
    if os.name=='nt' and not os.getenv('STT_FFMPEG_BIN'):
        parent=Path(__file__).resolve().parent
        candidates=[p.parent for root in (parent,parent.parent) for folder in ('ffmpeg-shared','ffmpeg') for p in (root/folder).rglob('ffmpeg.exe')]
        candidates.sort(key=lambda p:not any(p.glob('avcodec-*.dll')))
        if candidates: os.environ['STT_FFMPEG_BIN']=str(candidates[0])
    core.configure_ffmpeg()
    if a.list_devices: device_list(); return 0
    if a.doctor: return doctor()
    if a.export_json:
        d=read_json(a.export_json); dest=a.output_dir/'exported'; dest.mkdir(parents=True,exist_ok=True); export_all(dest,d,a.formats,a.chapters,a.chapter_gap); return 0
    core.require_ffmpeg()
    if a.offline:
        os.environ['HF_HUB_OFFLINE']='1'; os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    torch.backends.cuda.matmul.allow_tf32=False; torch.backends.cudnn.allow_tf32=False
    if a.live: return live(a,torch)
    if a.recover_live:
        session=a.recover_live.resolve(); (session/'mixed').mkdir(exist_ok=True)
        paths=sorted({p.name for k in ('system','mic') for p in (session/k).glob('*.wav') if re.fullmatch(r'\d{7}\.wav',p.name)})
        for name in paths:
            target=session/'mixed'/name
            if not target.exists(): wave_write(target,mix_live([session/k/name for k in ('system','mic') if (session/k/name).exists()]))
        a.input=assemble_live(session)
    engine=Engine(a,torch); failed=0
    if a.workers!=1: LOG.warning('v6 uses one worker to safely reuse models; requested workers ignored')
    try:
        if a.watch:
            seen={}; done=set(); a.input.mkdir(parents=True,exist_ok=True)
            while True:
                for f in a.input.iterdir():
                    if not f.is_file() or f.suffix.lower() not in core.SUPPORTED_EXTENSIONS: continue
                    st=f.stat(); key=(st.st_size,st.st_mtime_ns)
                    if (f,key) in done: continue
                    if seen.get(f)==key and key[0]>0:
                        try: process(f,a,engine); done.add((f,key))
                        except Exception: LOG.exception('Failed %s; will retry on next change',f); done.add((f,key)); engine.release()
                    seen[f]=key
                time.sleep(a.watch_interval)
        inputs=core.discover_inputs(a.input,a.recursive); started=time.monotonic()
        for i,f in enumerate(inputs,1):
            LOG.info('QUEUE %d/%d | %s',i,len(inputs),f.name)
            try: process(f,a,engine)
            except Exception: failed+=1; LOG.exception('Failed: %s',f); engine.release()
        LOG.info('Finished %d file(s), %d failed, elapsed %s',len(inputs),failed,fmt(time.monotonic()-started)); return int(bool(failed))
    except KeyboardInterrupt: LOG.info('Stopped; run again with --resume'); return 130
    finally: engine.release()

if __name__=='__main__': sys.exit(main() or 0)
