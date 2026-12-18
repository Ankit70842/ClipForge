"""Create local Bobby campaign previews. This script never schedules or uploads."""
import json
from pathlib import Path
from app import media

ROOT = Path(__file__).resolve().parent
FOLDER = ROOT / 'media' / 'bobby-pilot'
EDITS = [
    {'id': '3602684574', 'name': 'plane-glitch',
     'hook': 'HE HIT A TREE.\\NTHEN THIS HAPPENED.',
     'cuts': [(1.85, 11.0), (12.1, 17.1)],
     'caption': 'Bobby hits a tree and the plane takes an unexpected turn. Watch Bobby VanRiper live: twitch.tv/bobby_vanriper\n\n#bobbyvanriper\n\nPaid campaign clip.'},
    {'id': '788047009', 'name': 'burning-car',
     'hook': 'BOBBY STOPS TO HELP\\NA STRANGER IN GTA.',
     'cuts': [(0.65, 2.2), (6.0, 22.3), (24.6, 29.2)],
     'caption': 'Bobby stops to help an NPC escape a burning car. Watch Bobby VanRiper live: twitch.tv/bobby_vanriper\n\n#bobbyvanriper\n\nPaid campaign clip.'},
]


def render(edit):
    folder = FOLDER / edit['name']
    folder.mkdir(parents=True, exist_ok=True)
    source = FOLDER / 'sources' / (edit['id'] + '.mp4')
    info = media.probe(source)
    duration = sum(b-a for a, b in edit['cuts'])
    graph = []
    for i, (start, end) in enumerate(edit['cuts']):
        graph += [f'[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS[v{i}]',
                  f'[0:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS[a{i}]']
    graph += [''.join(f'[v{i}][a{i}]' for i in range(len(edit['cuts']))) +
              f'concat=n={len(edit["cuts"])}:v=1:a=1[edited][audio]',
              '[edited]split=3[background][camera][game]',
              '[background]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=35,eq=brightness=-0.25:saturation=0.5[bg]',
              # Keep the complete gameplay frame and its original burned-in
              # subtitles; uncertain ASR is never presented as corrected speech.
              '[game]scale=1080:608,setsar=1[game1]',
              f'[camera]crop={int(info["width"]*.227)//2*2}:{int(info["height"]*.269)//2*2}:0:{int(info["height"]*.280)//2*2},scale=860:540:force_original_aspect_ratio=increase,crop=860:540,setsar=1[cam]',
              '[bg][cam]overlay=110:205[withcam]',
              '[withcam][game1]overlay=0:820[layout]']
    ass = '''[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Hook,Arial,62,&H00FFFFFF,&H00FFFFFF,&H00121212,&H00121212,-1,0,0,0,100,100,0,0,1,3,0,8,65,65,52,1
Style: Label,Arial,32,&H0068F0B0,&H0068F0B0,&H00121212,&H00121212,-1,0,0,0,100,100,0,0,1,2,0,8,50,50,765,1
Style: CTA,Arial,43,&H00FFFFFF,&H00FFFFFF,&H00121212,&H00121212,-1,0,0,0,100,100,0,0,1,3,0,8,60,60,1480,1
Style: Footer,Arial,28,&H00FFFFFF,&H00FFFFFF,&H00121212,&H00121212,0,0,0,0,100,100,0,0,1,2,0,8,50,50,1665,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
'''
    for style, text in [('Hook', edit['hook']), ('Label', 'BOBBY VANRIPER'),
                        ('CTA', 'WATCH BOBBY LIVE ON TWITCH\\Ntwitch.tv/bobby_vanriper'),
                        ('Footer', 'ClipRally | Paid campaign clip')]:
        ass += f'Dialogue: 1,{media.stamp(0)},{media.stamp(duration)},{style},,0,0,0,,{text}\n'
    (folder/'captions.ass').write_text(ass, encoding='utf-8')
    graph += ['[layout]ass=filename=captions.ass,fps=30,format=yuv420p[out]',
              '[audio]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]']
    output = folder/'preview.mp4'
    args = ['-i', source, '-filter_complex_threads', '2', '-filter_complex', ';'.join(graph),
            '-map', '[out]', '-map', '[aout]', '-ac', '2', '-c:a', 'aac', '-b:a', '160k',
            '-movflags', '+faststart', '-map_metadata', '-1']
    try:
        media.run(args+['-c:v','h264_nvenc','-preset','p4','-cq','22',output],folder)
    except ValueError:
        media.run(args+['-c:v','libx264','-preset','veryfast','-crf','22','-threads','4',output],folder)
    result = media.probe(output)
    assert result['width']==1080 and result['height']==1920 and result['audio']
    assert abs(result['duration']-duration)<.2
    media.run(['-i',output,'-f','null','-'],folder)
    (folder/'posting-caption.txt').write_text(edit['caption'],encoding='utf-8')
    report = {'status':'local preview; not scheduled or uploaded', 'output':str(output),
              'probe':result, 'full_decode':True, 'cuts':edit['cuts'],
              'source_id':edit['id'], 'caption_method':'Preserved original source subtitles; no uncertain ASR burned in.',
              'review_required':['Verify spoken audio and source subtitle accuracy.',
                                 'Confirm gameplay category and edit context against official campaign.',
                                 'Confirm Discord membership and payout eligibility before public pilot.']}
    (folder/'render-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    media.run(['-ss','3','-i',output,'-frames:v','1','-vf','scale=540:960',folder/'preview.jpg'],folder)
    print(json.dumps(report),flush=True)


if __name__ == '__main__':
    for edit in EDITS:
        render(edit)
