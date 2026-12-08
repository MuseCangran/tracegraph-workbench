"""Bounded, revision-local name associations used for retrieval only."""
from collections import defaultdict
import unicodedata

POLICY='candidate-name-type-v1'
GENERIC={'company','organization','person','product','system','user','article','document','other','公司','系统','用户','文章'}


def normalized(name):
    return ' '.join(unicodedata.normalize('NFKC',name).casefold().split())


def candidate_entity_links(entities, query_names, source_metadata, limit_per_name=8):
    if not 1<=limit_per_name<=8:raise ValueError('invalid_candidate_limit')
    activated={normalized(n) for n in query_names if isinstance(n,str)}-GENERIC
    typed=defaultdict(set)
    for seed in query_names:
        if isinstance(seed,dict) and isinstance(seed.get('name'),str) and isinstance(seed.get('type'),str):
            name=normalized(seed['name'])
            if name not in GENERIC:typed[name].add(seed['type'])
    groups=defaultdict(list)
    for entity in entities:
        e=entity.model_dump() if hasattr(entity,'model_dump') else entity
        name=normalized(e['name']);meta=source_metadata.get(e['id'],{})
        if name not in activated and e['type'] not in typed.get(name,set()):continue
        if not all(meta.get(k) for k in ['kb_id','index_revision','document_id']):continue
        key=(meta['kb_id'],meta['index_revision'],name)
        groups[key].append({'entity_id':e['id'],'name':e['name'],'type':e['type'],**meta,'association_only':True,'policy':POLICY})
    results=[]
    for key,rows in sorted(groups.items()):
        unique={}
        for row in sorted(rows,key=lambda r:(-r.get('relevance',0),r['entity_id'])):
            unique.setdefault(row['document_id'],row)
        selected=list(unique.values())[:limit_per_name]
        results.extend({**r,'truncated_sources':max(0,len(unique)-len(selected))} for r in selected)
    return results
