"""Local processing adapted from Clipflow media and caption helpers."""
import json
import math
import os
import re
import subprocess
import time
import wave
from pathlib import Path
from app import config

def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()

def run(args,folder,guard=lambda:None,timeout=1200):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    with (folder/'ffmpeg.log').open('wb') as log:
        p=subprocess.Popen([ffmpeg(),'-hide_banner','-nostdin','-y',*map(str,args)],cwd=folder,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        started=time.monotonic()
        try:
            while p.poll() is None:
                guard()
                if time.monotonic()-started>timeout:raise ValueError('Media stage exceeded its time limit')
                time.sleep(.2)
        finally:
            if p.poll() is None:p.kill();p.wait()
    if p.returncode:raise ValueError('FFmpeg failed; inspect the local work folder ffmpeg.log')

def probe(path):
    import av
    try:
        with av.open(str(path)) as f:
            v=next(iter(f.streams.video),None);a=next(iter(f.streams.audio),None)
            return {'duration':float(f.duration or 0)/av.time_base,'width':v.width if v else 0,'height':v.height if v else 0,'audio':bool(a)}
    except Exception:raise ValueError('Unreadable or incomplete source media') from None

_asr=None
_asr_model=None
def transcribe(audio,language):
    global _asr,_asr_model
    import numpy as np
    from faster_whisper import WhisperModel
    model=config.MODEL
    english=config.ROOT/'models'/'whisper-base.en'
    if language=='en' and not os.environ.get('CLIPS_WHISPER_MODEL') and (english/'model.bin').is_file():model=english
    if not (model/'model.bin').is_file():raise ValueError('Local Whisper model missing; set CLIPS_WHISPER_MODEL to an installed model folder')
    if _asr is None or _asr_model!=model:
        _asr=WhisperModel(str(model),device='cpu',compute_type='int8',cpu_threads=4,local_files_only=True);_asr_model=model
    with wave.open(str(audio),'rb') as f:
        samples=np.frombuffer(f.readframes(f.getnframes()),dtype=np.int16).astype(np.float32)/32768
    segments,_=_asr.transcribe(samples,language=language,beam_size=5,word_timestamps=True,vad_filter=True,condition_on_previous_text=False)
    return [{'start':s.start,'end':s.end,'text':s.text.strip(),'words':[{'start':w.start,'end':w.end,'word':w.word.strip(),'probability':w.probability} for w in s.words or []]} for s in segments]

def transcript(source,info,folder,language,guard):
    result=[]
    for index,start in enumerate(range(0,math.ceil(info['duration']),300)):
        guard();checkpoint=folder/f'transcript-{index}.json'
        if checkpoint.is_file():segments=json.loads(checkpoint.read_text(encoding='utf-8'))
        else:
            audio=folder/'chunk.wav'
            run(['-ss',start,'-i',source,'-t',min(300,info['duration']-start),'-vn','-ac',1,'-ar',16000,'-c:a','pcm_s16le',audio],folder,guard)
            segments=transcribe(audio,language)
            for s in segments:
                s['start']+=start;s['end']+=start
                for w in s['words']:w['start']+=start;w['end']+=start
            checkpoint.write_text(json.dumps(segments),encoding='utf-8')
        result.extend(segments)
    return result

def choose_highlights(segments,minimum=20,maximum=60,count=3,energies=None,scenes=None):
    """Sentence-bounded windows, contextual setup/payoff and optional reaction signals."""
    candidates=[]
    energies=energies or [];scenes=scenes or []
    for i,s in enumerate(segments):
        for j in range(i,min(len(segments),i+50)):
            end=segments[j]['end'];duration=end-s['start']
            if duration>maximum:break
            if duration<minimum:continue
            text=' '.join(x['text'] for x in segments[i:j+1]).strip()
            if not text:continue
            complete=bool(re.search(r'[.!?]["\u201d\u2019]*$',text))
            setup=i==0 or bool(re.search(r'[.!?]["\u201d\u2019]*$',segments[i-1]['text'])) or s['start']-segments[i-1]['end']>.65
            words=[w for x in segments[i:j+1] for w in x.get('words',[])]
            confidence=sum(w.get('probability',0) for w in words)/len(words) if words else 0
            density=min(1,len(text.split())/max(1,duration*1.8))
            context=any(v in text.lower() for v in ('because','but ','then ','finally','so ','wait','what','why'))
            peak=sum(max(0,e-1) for t,e in energies if s['start']<=t<end)/max(1,duration)
            cuts=min(1,sum(s['start']<=t<end for t in scenes)/5)
            score=complete*3+setup*2+confidence*2+density+context+min(1,peak)+cuts*.25
            reasons=['complete ending' if complete else 'ending needs review','clear setup' if setup else 'setup needs review','transcript context and speech density']
            candidates.append({'start':float(s['start']),'end':float(end),'score':float(round(score,3)),'reason':'; '.join(reasons),'text':text,'confidence':float(confidence),'uncertain':bool(not complete or not setup or confidence<.6)})
    selected=[]
    for item in sorted(candidates,key=lambda x:(x['uncertain'],-x['score'])):
        if any(item['start']<s['end'] and item['end']>s['start'] for s in selected):continue
        selected.append(item)
        if len(selected)==count:break
    return selected

def clean(value):return re.sub(r'\s+',' ',str(value).replace('\\',' ').replace('{','').replace('}','')).strip()
def stamp(s):
    n=max(0,round(s*100));return f'{n//360000}:{n//6000%60:02}:{n//100%60:02}.{n%100:02}'

def captions(segments,start,end,folder,brand='',override=None):
    header='''[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Caption,Arial,58,&H00FFFFFF,&H00FFFFFF,&H00151515,&H90000000,-1,0,0,0,100,100,0,0,1,4,1,2,85,85,330,1
Style: Brand,Arial,30,&H00FFFFFF,&H00FFFFFF,&H00151515,&H90000000,0,0,0,0,100,100,0,0,1,2,0,8,65,65,100,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
'''
    words=[w for s in segments for w in (s.get('words') or [{'start':s['start'],'end':s['end'],'word':s['text']}]) if w['end']>start and w['start']<end]
    if override is not None:
        replacement=override.split()
        if len(replacement)!=len(words):raise ValueError('Caption correction must keep the word count to preserve timing')
        words=[dict(w,word=t) for w,t in zip(words,replacement)]
    cues=[]
    for i in range(0,len(words),5):
        group=words[i:i+5];a=max(0,group[0]['start']-start);b=min(end-start,group[-1]['end']-start)
        if b>a:cues.append({'start':a,'end':b,'text':clean(' '.join(w['word'] for w in group))})
    lines=[f'Dialogue: 0,{stamp(c["start"])},{stamp(c["end"])},Caption,,0,0,0,,{c["text"]}' for c in cues]
    if brand:lines.append(f'Dialogue: 0,{stamp(0)},{stamp(end-start)},Brand,,0,0,0,,{clean(brand)}')
    (folder/'captions.ass').write_text(header+'\n'.join(lines)+'\n',encoding='utf-8')
    return cues

def render(source,clip,campaign,segments,folder,guard):
    info=probe(source);data=clip['data'];duration=clip['end']-clip['start']
    cues=captions(segments,clip['start'],clip['end'],folder,' · '.join(filter(None,[campaign.attribution,campaign.disclosure])),data.get('caption_text'))
    layout=data.get('layout',campaign.layout)
    if layout=='crop':graph='[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[v]'
    elif layout=='split':
        x,y,w,h=data.get('facecam') or campaign.facecam
        graph=f'[0:v]split=2[g][c];[c]crop={max(2,int(w*info["width"])//2*2)}:{max(2,int(h*info["height"])//2*2)}:{int(x*info["width"])//2*2}:{int(y*info["height"])//2*2},scale=1080:540:force_original_aspect_ratio=increase,crop=1080:540[c1];[g]scale=1080:1380:force_original_aspect_ratio=increase,crop=1080:1380[g1];[c1][g1]vstack,setsar=1[v]'
    else:graph='[0:v]split=2[b][f];[b]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=24[b1];[f]scale=1080:1920:force_original_aspect_ratio=decrease[f1];[b1][f1]overlay=(W-w)/2:(H-h)/2,setsar=1[v]'
    graph+=';[v]ass=filename=captions.ass,fps=30,format=yuv420p[out];[0:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]'
    output=folder/'video.mp4'
    args=['-ss',clip['start'],'-i',source,'-t',duration,'-filter_complex_threads','2','-filter_complex',graph,'-map','[out]','-map','[a]','-ac','2','-c:a','aac','-b:a','160k','-movflags','+faststart','-map_metadata','-1']
    try:run(args+['-c:v','h264_nvenc','-preset','p4','-cq','23',output],folder,guard)
    except ValueError:run(args+['-c:v','libx264','-preset','veryfast','-crf','23','-threads','4',output],folder,guard)
    result=probe(output)
    if result['width']!=1080 or result['height']!=1920 or not result['audio'] or abs(result['duration']-duration)>.5 or not cues:
        raise ValueError('Rendered output failed dimensions, audio, duration or caption validation')
    run(['-i',output,'-vf','blackdetect=d=1:pix_th=0.1','-af','volumedetect','-f','null','-'],folder,guard)
    log=(folder/'ffmpeg.log').read_text(errors='replace')
    black=sum(float(v) for v in re.findall(r'black_duration:([\d.]+)',log))
    if 'max_volume: -inf' in log or black>max(1,duration*.05):raise ValueError('Rendered output contains silent audio or excessive black frames')
    return output,{'probe':result,'cues':cues,'full_decode':True}

def signals(source,info,folder,guard):
    import numpy as np
    audio=folder/'signal.wav'
    run(['-i',source,'-vn','-ac','1','-ar','8000','-c:a','pcm_s16le',audio],folder,guard)
    energies=[]
    with wave.open(str(audio),'rb') as f:
        index=0
        while block:=f.readframes(8000):
            guard();a=np.frombuffer(block,dtype=np.int16).astype(np.float32)/32768
            energies.append((index,float(np.sqrt(np.mean(a*a)))));index+=1
    base=float(np.median([e for _,e in energies]))+.002
    energies=[(t,min(3,e/base)) for t,e in energies]
    run(['-i',source,'-vf',"fps=1,scale=160:-2,select='gt(scene,0.28)',showinfo",'-an','-f','null','-'],folder,guard)
    scenes=[float(v) for v in re.findall(r'pts_time:([\d.]+)',(folder/'ffmpeg.log').read_text(errors='replace'))]
    audio.unlink(missing_ok=True)
    return energies,scenes
