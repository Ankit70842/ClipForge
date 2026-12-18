"""Read a bounded excerpt of the campaign-provided public Drive source locally."""
import io
import json
from pathlib import Path
import av
import httpx

ROOT = Path(__file__).resolve().parent / 'media' / 'patricia-pilot'


class RangeReader(io.RawIOBase):
    def __init__(self, url):
        self.client = httpx.Client(follow_redirects=True, timeout=30)
        self.url = url
        r = self.client.get(url, headers={'Range': 'bytes=0-1023'})
        r.raise_for_status()
        if r.status_code != 206:
            raise ValueError('Source must support bounded byte ranges')
        self.length = int(r.headers['content-range'].split('/')[-1])
        self.pos = 0
        self.blocks = {}
        self.transferred = 1024

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos+offset if whence == 1 else self.length+offset
        if self.pos < 0:
            raise ValueError('Negative source position')
        return self.pos

    def read(self, size=-1):
        size = min(size if size >= 0 else self.length-self.pos, self.length-self.pos)
        data = bytearray()
        block_size = 8*1024*1024
        while size > 0:
            block = self.pos//block_size
            if block not in self.blocks:
                if self.transferred >= 128*1024*1024:
                    raise ValueError('Excerpt exceeded 128 MiB network budget')
                lo = block*block_size
                hi = min(self.length-1, lo+block_size-1)
                for attempt in range(3):
                    r = self.client.get(self.url, headers={'Range': f'bytes={lo}-{hi}'})
                    self.transferred += len(r.content)
                    expected = f'bytes {lo}-{hi}/{self.length}'
                    if (r.status_code == 206 and len(r.content) == hi-lo+1
                            and r.headers.get('content-range') == expected):
                        break
                    if r.status_code not in (200, 429, 500, 502, 503, 504):
                        r.raise_for_status()
                        raise ValueError('Source returned an incorrect byte range')
                else:
                    raise ValueError(f'Source range unavailable after 3 attempts: HTTP {r.status_code}')
                self.blocks[block] = r.content
            offset = self.pos % block_size
            chunk = self.blocks[block][offset:offset+size]
            if not chunk: break
            data.extend(chunk)
            self.pos += len(chunk)
            size -= len(chunk)
        return bytes(data)

    def close(self):
        self.client.close()
        super().close()


def main():
    output = ROOT/'episode5-excerpt.partial.mp4'
    with RangeReader((ROOT/'download-url.txt').read_text()) as remote:
        with av.open(remote) as source, av.open(str(output), 'w') as target:
            streams = [s for s in source.streams if s.type in ('video','audio')]
            mapping = {s.index: target.add_stream_from_template(s) for s in streams}
            source.seek(520*av.time_base, backward=True)
            origin = None
            for packet in source.demux(streams):
                if packet.dts is None: continue
                seconds = float(packet.dts*packet.time_base)
                if origin is None: origin = seconds
                if seconds > 605: break
                shift = round(origin/packet.time_base)
                if packet.pts is not None: packet.pts -= shift
                packet.dts -= shift
                packet.stream = mapping[packet.stream.index]
                target.mux(packet)
        from app import media
        info = media.probe(output)
        if not 80 <= info['duration'] <= 90 or not info['audio']:
            raise ValueError('Excerpt is incomplete; previous usable source retained')
        media.run(['-i', output, '-f', 'null', '-'], ROOT, timeout=60)
        output.replace(ROOT/'episode5-excerpt.mp4')
        report = {'source_episode':5, 'requested_start':520, 'actual_start':origin,
                  'requested_end':605, 'downloaded_bytes':remote.transferred,
                  'probe':info, 'full_decode':True,
                  'source_file_id':'1oNoopFZATOd8pqyZ9US2kFB5w0pWffxd'}
        (ROOT/'excerpt-provenance.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report),flush=True)


if __name__ == '__main__':
    main()
