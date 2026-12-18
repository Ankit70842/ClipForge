import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get('CLIPS_HOME', str(ROOT))).resolve()
DATA = HOME / 'data'
MEDIA = HOME / 'media'
DB = DATA / 'clips.db'
MODEL = Path(os.environ.get('CLIPS_WHISPER_MODEL', str(ROOT.parent / 'ClipFlow' / 'models' / 'whisper-tiny')))
PORT = int(os.environ.get('CLIPS_PORT', '8775'))

def prepare():
    for path in (DATA, MEDIA / 'sources', MEDIA / 'clips', MEDIA / 'work'):
        path.mkdir(parents=True, exist_ok=True)
