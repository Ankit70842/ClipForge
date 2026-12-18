"""Prepare the approved MAYDAY source locally; never schedules or uploads posts."""
import json
import shutil
import time
from pathlib import Path
from app import config, media

folder = config.MEDIA / 'mayday-pilot'
folder.mkdir(parents=True, exist_ok=True)
state = folder / 'preparation.json'


def update(stage, **details):
    state.write_text(json.dumps({'stage': stage, 'updated': time.time(), **details}, indent=2), encoding='utf-8')
    print(stage, flush=True)


def main():
    source = folder / 'source.mp4'
    if not source.is_file():
        download = Path.home() / 'Downloads' / 'COMFORT ZONE-.mp4'
        update('waiting_for_chrome_download')
        stop = time.monotonic() + 600
        while not download.is_file():
            if time.monotonic() >= stop:
                raise ValueError('Chrome source download did not finish within ten minutes')
            time.sleep(3)
        if shutil.disk_usage(folder).free < download.stat().st_size + 1024**3:
            raise ValueError('Keep at least 1 GiB free after copying the source')
        part = source.with_suffix('.part')
        shutil.copyfile(download, part)
        media.probe(part)
        part.replace(source)
    info = media.probe(source)
    update('transcribing', source=str(source), probe=info)
    segments = media.transcript(source, info, folder, 'en', lambda: None)
    (folder / 'transcript.json').write_text(json.dumps(segments, indent=2), encoding='utf-8')
    choices = media.choose_highlights(segments, 20, 55, 1)
    (folder / 'candidate.json').write_text(json.dumps(choices, indent=2), encoding='utf-8')
    update('transcript_ready_for_edit', source=str(source), probe=info, candidates=choices)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        update('needs_attention', error=str(error))
        raise
