"""Offline request proxy; independent of retrieval and provider billing tokens."""
import base64
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path


@lru_cache(maxsize=1)
def request_tokenizer():
    import tiktoken
    root=Path(__file__).with_name('tokenizers')
    metadata=json.loads((root/'cl100k_base.json').read_text())
    data=gzip.decompress((root/'cl100k_base.tiktoken.gz').read_bytes())
    if hashlib.sha256(data).hexdigest()!=metadata['sha256']:
        raise ValueError('request_tokenizer_hash_mismatch')
    ranks={base64.b64decode(token):int(rank) for token,rank in (line.split() for line in data.splitlines())}
    return tiktoken.Encoding(name=metadata['name'],pat_str=metadata['pat_str'],mergeable_ranks=ranks,
                            special_tokens=metadata['special_tokens']),metadata['sha256']
