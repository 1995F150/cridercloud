"""Versioned, chunk-authenticated encryption for local object storage."""
import os
import struct

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC=b"CriderCloud-AESGCM-v1\x00"
CHUNK=1024*1024

class EncryptedWriter:
    def __init__(self, stream, key, ident):
        self.stream=stream
        self.cipher=AESGCM(key)
        self.prefix=os.urandom(8)
        self.aad=MAGIC+self.prefix+ident.encode("ascii")
        self.index=0
        self.pending=bytearray()
        stream.write(MAGIC+self.prefix)

    def record(self, data):
        index=struct.pack(">I",self.index)
        size=struct.pack(">I",len(data))
        self.stream.write(size)
        self.stream.write(self.cipher.encrypt(self.prefix+index,data,self.aad+index+size))
        self.index+=1

    def write(self,data):
        self.pending.extend(data)
        while len(self.pending)>=CHUNK:
            self.record(bytes(self.pending[:CHUNK]))
            del self.pending[:CHUNK]

    def finish(self):
        if self.pending:
            self.record(bytes(self.pending))
        self.record(b"")

def plaintext(stream,key,ident,expected,*,start=0,end=None):
    if stream.read(len(MAGIC))!=MAGIC:
        raise ValueError("Encrypted object header missing")
    prefix=stream.read(8)
    if len(prefix)!=8:
        raise ValueError("Truncated encrypted header")
    cipher=AESGCM(key)
    aad=MAGIC+prefix+ident.encode("ascii")
    index=start//CHUNK
    offset=index*CHUNK
    if offset:
        stream.seek(index*(CHUNK+20),os.SEEK_CUR)
    left=expected-offset
    while True:
        size=stream.read(4)
        if len(size)!=4 or struct.unpack(">I",size)[0]!=min(CHUNK,left):
            raise ValueError("Encrypted object length mismatch")
        length=struct.unpack(">I",size)[0]
        ciphertext=stream.read(length+16)
        if len(ciphertext)!=length+16:
            raise ValueError("Truncated encrypted object")
        index_bytes=struct.pack(">I",index)
        data=cipher.decrypt(prefix+index_bytes,ciphertext,aad+index_bytes+size)
        if length==0:
            if stream.read(1):
                raise ValueError("Unexpected trailing ciphertext")
            return
        if end is None:
            yield data
        else:
            yield data[max(0,start-offset):end-offset]
            if offset+length >= end:
                return
        offset+=length
        left-=length
        index+=1

def encrypted_size(size):
    return len(MAGIC)+8+size+20*((size+CHUNK-1)//CHUNK+1)
