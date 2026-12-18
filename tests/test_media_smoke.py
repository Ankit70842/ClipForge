from pathlib import Path
from app import media
from app.models import Campaign

def test_real_ffmpeg_render_and_decode(tmp_path):
    source=tmp_path/'source.mp4'
    media.run(['-f','lavfi','-i','testsrc2=size=320x180:rate=30','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','2','-c:v','libx264','-preset','ultrafast','-c:a','aac',source],tmp_path)
    clip={'start':0,'end':2,'data':{'layout':'blur'}}
    segments=[{'start':0,'end':2,'text':'Original test captions.','words':[{'start':0,'end':.6,'word':'Original'},{'start':.6,'end':1.2,'word':'test'},{'start':1.2,'end':2,'word':'captions.'}]}]
    output,quality=media.render(source,clip,Campaign(name='Isolated smoke test'),segments,tmp_path,lambda:None)
    assert output.is_file() and quality['full_decode']
    assert quality['probe']['width']==1080 and quality['probe']['height']==1920
    assert quality['cues'][0]['text']=='Original test captions.'
