"""Bounded public HTTPS acquisition. Redirects are validated one hop at a time."""
import ipaddress
import socket
from urllib.parse import urlsplit, urljoin
import httpx

def public_url(url, allowed_hosts=None):
    p = urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.port not in (None,443):
        raise ValueError('Use a public HTTPS URL without credentials')
    host = p.hostname.lower()
    if allowed_hosts is not None and host not in {h.lower().strip() for h in allowed_hosts}:
        raise ValueError('This download host is not approved in the campaign')
    try:
        addresses = socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError('Download host could not be resolved') from None
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('Private or reserved network destinations are not allowed')
    return url

def download(url, destination, allowed_hosts, guard=lambda:None, max_bytes=8*1024**3):
    import shutil
    import time
    deadline = time.monotonic()+1800
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as client:
        for _ in range(6):
            public_url(url,allowed_hosts)
            guard()
            host=urlsplit(url).hostname
            addresses=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                raise ValueError('Private or reserved network destinations are not allowed')
            # Pin this connection to a checked address; preserve the hostname for TLS verification.
            destination_url=httpx.URL(url).copy_with(host=addresses[0][4][0])
            with client.stream('GET',destination_url,headers={'User-Agent':'Clips/1.0','Host':host},extensions={'sni_hostname':host}) as response:
                if response.status_code in (301,302,303,307,308):
                    url=urljoin(url,response.headers.get('location',''))
                    continue
                if response.status_code != 200:
                    raise ValueError(f'Download failed (HTTP {response.status_code})')
                total=0
                try:
                    with destination.open('wb') as f:
                        for block in response.iter_bytes(1024*1024):
                            guard()
                            total+=len(block)
                            if total>max_bytes or shutil.disk_usage(destination.parent).free < len(block)+1024**3 or time.monotonic()>deadline:
                                raise ValueError('Download exceeded storage or time limit')
                            f.write(block)
                    return
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
    raise ValueError('Too many download redirects')
