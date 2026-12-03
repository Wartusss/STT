
from __future__ import annotations
import math

class Windows:
    def __init__(self, rate, overlap):
        self.rate=rate; self.overlap=round(rate*overlap); self.tail=None; self.position=0; self.committed=0
    def push(self, audio):
        import numpy as np
        n=len(audio); old=self.tail if self.tail is not None else np.empty(0,dtype=np.float32)
        window=np.concatenate((old,audio)); base=self.position-len(old); self.position+=n
        right=max(self.committed,self.position-self.overlap)
        left=self.committed; self.committed=right
        self.tail=window[-2*self.overlap:].copy() if self.overlap else window[:0].copy()
        return window,base/self.rate,left/self.rate,right/self.rate
    def finish(self):
        if self.position<=self.committed or self.tail is None: return None
        result=(self.tail,(self.position-len(self.tail))/self.rate,self.committed/self.rate,self.position/self.rate)
        self.committed=self.position; return result

def owned_segments(segments, base, left, right):



    for s in segments:
        if s.get('start') is None or s.get('end') is None: continue
        start=float(s['start'])+base; end=float(s['end'])+base
        words=s.get('words') or []
        timed=[w for w in words if w.get('start') is not None and w.get('end') is not None]
        if words and len(timed)==len(words):
            owned=[]
            for w in timed:
                a=float(w['start'])+base; b=float(w['end'])+base
                if left <= (a+b)/2 < right:
                    owned.append({**w,'start':max(0,a),'end':max(0,b)})
            if not owned: continue
            text=s['text'] if len(owned)==len(words) else ''.join(w['word'] for w in owned)
            if text.strip(): yield {**s,'start':owned[0]['start'],'end':owned[-1]['end'],'text':text,'words':owned}
        elif left <= (start+end)/2 < right:
            yield {**s,'start':max(0,start),'end':max(0,end),'words':[{**w,**{k:max(0,float(w[k])+base) for k in ('start','end') if w.get(k) is not None}} for w in words]}

def rms_db(audio):
    import numpy as np
    return round(20*math.log10(max(1e-8,float(np.sqrt(np.mean(audio.astype('float64')**2))))) ,1) if len(audio) else -160.

def language_windows(job, rate, seconds):



    if job is None: return
    audio,base,left,right=job
    if not seconds or right-left<=seconds:
        yield job; return
    cursor=left
    while cursor<right-1e-8:
        edge=min(right,cursor+seconds)
        lo=max(0,round((cursor-base-.35)*rate)); hi=min(len(audio),round((edge-base+.35)*rate))
        if hi>lo: yield audio[lo:hi],base+lo/rate,cursor,edge
        cursor=edge
