"""Bounded process cache, keyed by re-authorized immutable revision identity."""
import copy
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
from workbench.domain.contracts import fingerprint

@dataclass
class ProjectionResult:
    nodes:list
    edges:list
    mode:str
    truncated:bool
    cache_status:str
    manifest_hash:str
    fallback:str|None=None

class ProjectionCache:
    def __init__(self,max_entries=8,max_bytes=16*1024*1024,ttl_seconds=60):
        self.entries=OrderedDict();self.lock=RLock();self.max_entries=max_entries;self.max_bytes=max_bytes;self.ttl=ttl_seconds

    def get(self,identity,manifest_hash,loader,mode='full_cached'):
        key=(identity,manifest_hash,mode)
        with self.lock:
            record=self.entries.get(key)
            if record and record[0]>time.monotonic():
                self.entries.move_to_end(key)
                value=copy.deepcopy(record[1]);value.cache_status='hit';return value
            if record:self.entries.pop(key)
        raw=loader()
        if mode=='full_cached' and fingerprint({'nodes':raw['nodes'],'edges':raw['edges']})!=manifest_hash:
            raise ValueError('specialized_projection_hash_mismatch')
        value=ProjectionResult(nodes=raw['nodes'],edges=raw['edges'],mode=mode,truncated=raw.get('truncated',False),
            cache_status='miss',manifest_hash=manifest_hash,fallback=raw.get('fallback'))
        size=len(json.dumps(raw).encode())
        if size<=self.max_bytes:
            with self.lock:
                self.entries[key]=(time.monotonic()+self.ttl,copy.deepcopy(value),size)
                self.entries.move_to_end(key)
                while len(self.entries)>self.max_entries or sum(r[2] for r in self.entries.values())>self.max_bytes:self.entries.popitem(last=False)
        else:value.cache_status='oversize_uncached'
        return value

CACHE=ProjectionCache()
