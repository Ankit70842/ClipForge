"""Render the first approved campaign preview, without uploading."""
import json
from pathlib import Path
from app import media

p = Path(__file__).resolve().parent / 'media' / 'mayday-pilot'
segments = json.loads((p / 'edit-transcript.json').read_text(encoding='utf-8'))
# Times are relative to the excerpt beginning at source 39.86s.
# Remove pauses and repeated filler while keeping the speaker's meaning.
cuts = [(0.40, 5.15, 1760), (5.78, 10.50, 1760),
        (13.55, 17.25, 2382), (19.50, 21.20, 2382)]
words = []
offset = 0
graph = []
for i, (start, end, left) in enumerate(cuts):
    graph.append(f'[0:v]trim=start={39.86+start}:end={39.86+end},setpts=PTS-STARTPTS,crop=1458:2160:{left}:0,scale=1080:1600,setsar=1,pad=1080:1920:0:240:color=0x141714[v{i}]')
    graph.append(f'[0:a]atrim=start={39.86+start}:end={39.86+end},asetpts=PTS-STARTPTS[a{i}]')
    for s in segments:
        for w in s['words']:
            if start <= w['start'] < end:
                words.append(dict(w, start=offset+max(0,w['start']-start), end=offset+min(end,w['end'])-start))
    offset += end-start

media.captions([{'words':words}], 0, offset, p)
ass = (p / 'captions.ass').read_text(encoding='utf-8')
ass = ass.replace('85,85,330,1', '85,85,250,1')
ass = ass.replace('[Events]', 'Style: Hook,Arial,65,&H0075EFC7,&H0075EFC7,&H00141714,&H00141714,-1,0,0,0,100,100,0,0,1,1,0,8,70,70,62,1\nStyle: Footer,Arial,28,&H00FFFFFF,&H00FFFFFF,&H00141714,&H00141714,0,0,0,0,100,100,0,0,1,1,0,2,60,60,45,1\n[Events]')
ass += f'Dialogue: 1,0:00:00.00,{media.stamp(offset)},Hook,,0,0,0,,TRAVEL CHANGES\\NYOUR PERSPECTIVE\n'
ass += f'Dialogue: 1,0:00:00.00,{media.stamp(offset)},Footer,,0,0,0,,MAYDAY Podcast · ClipRally\n'
(p / 'captions.ass').write_text(ass, encoding='utf-8')
graph.append(''.join(f'[v{i}][a{i}]' for i in range(len(cuts)))+f'concat=n={len(cuts)}:v=1:a=1[v][a]')
graph.append('[v]ass=filename=captions.ass,fps=30,format=yuv420p[out]')
graph.append('[a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]')
output = p / 'cliprally-mayday-travel.mp4'
args = ['-i',p/'source.mp4','-filter_complex_threads','2','-filter_complex',';'.join(graph),'-map','[out]','-map','[aout]','-ac','2','-c:a','aac','-b:a','160k','-movflags','+faststart','-map_metadata','-1']
try:
    media.run(args+['-c:v','h264_nvenc','-preset','p4','-cq','22',output],p)
except ValueError:
    media.run(args+['-c:v','libx264','-preset','veryfast','-crf','22','-threads','4',output],p)
probe = media.probe(output)
assert probe['width']==1080 and probe['height']==1920 and probe['audio'] and abs(probe['duration']-offset)<.2
media.run(['-i',output,'-f','null','-'],p)
caption = 'Travel gives you a different perspective. From MAYDAY Podcast.\n\n#maydayclub #Travel #Perspective\n\nPaid campaign clip.'
(p/'posting-caption.txt').write_text(caption,encoding='utf-8')
(p/'render-report.json').write_text(json.dumps({'output':str(output),'probe':probe,'full_decode':True,'cuts_relative_to_39_86':cuts,'caption':caption,'status':'preview; not uploaded'},indent=2),encoding='utf-8')
media.run(['-ss','2','-i',output,'-frames:v','1','-vf','scale=540:960',p/'preview.jpg'],p)
print(json.dumps({'output':str(output),'duration':probe['duration'],'full_decode':True}))
