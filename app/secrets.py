"""Windows user-bound DPAPI encryption, with opaque references and no plaintext tokens on disk."""
import ctypes
from ctypes import wintypes
import hashlib
from pathlib import Path
import secrets
import base64
import time
import os
from urllib.parse import urlencode


class Blob(ctypes.Structure):
    _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data,decrypt=False):
    buffer=ctypes.create_string_buffer(data)
    source=Blob(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)))
    target=Blob()
    library=ctypes.WinDLL('crypt32',use_last_error=True)
    library.CryptProtectData.argtypes=[ctypes.POINTER(Blob),wintypes.LPCWSTR,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    library.CryptProtectData.restype=wintypes.BOOL
    library.CryptUnprotectData.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    library.CryptUnprotectData.restype=wintypes.BOOL
    if decrypt:
        result=library.CryptUnprotectData(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target))
    else:
        result=library.CryptProtectData(ctypes.byref(source),'ClipFlow local credentials',None,None,None,1,ctypes.byref(target))
    if not result:
        raise OSError('Windows credential encryption failed')
    try:
        return ctypes.string_at(target.data,target.size)
    finally:
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.LocalFree.argtypes=[ctypes.c_void_p]
        kernel.LocalFree.restype=ctypes.c_void_p
        kernel.LocalFree(target.data)


class CredentialStore:
    def __init__(self,folder):
        self.folder=Path(folder)

    def _path(self,reference):
        if not __import__('re').fullmatch(r'[a-f0-9]{32}',reference):
            raise ValueError('Invalid credential reference')
        return self.folder/(reference+'.dpapi')

    def write(self,secret):
        self.folder.mkdir(parents=True,exist_ok=True)
        reference=secrets.token_hex(16)
        self._path(reference).write_bytes(_crypt(secret.encode()))
        return reference

    def read(self,reference):
        return _crypt(self._path(reference).read_bytes(),True).decode()

    def replace(self,reference,secret):
        path=self._path(reference);temporary=path.with_suffix('.tmp')
        temporary.write_bytes(_crypt(secret.encode()))
        os.replace(temporary,path)

    def delete(self,reference):
        self._path(reference).unlink(missing_ok=True)
