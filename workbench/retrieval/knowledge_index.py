"""Separate attribute/value/proposition vector and FTS entrances in each revision."""
import lancedb
import pyarrow as pa
from lancedb.index import FTS
from workbench.ingestion.batching import arrow_batches
from workbench.domain.knowledge import fact_items
from workbench.retrieval.lance import FTS_CONFIG, LanceStore, identifier


def rows_for(artifact):
    names={e.id:e.name for e in artifact.entities}
    rows=[]
    for p in artifact.propositions:
        rows.append({'id':'p:'+p.id,'record_id':p.id,'kind':'proposition','text':p.text})
    for f in artifact.facts:
        scope=f'{names[f.subject]} {f.business_version} {f.conditions} {f.exceptions}'
        for item in fact_items(f):
            rows.extend([
                {'id':'a:'+f.id+':'+item['id'],'record_id':f.id,'kind':'attribute','text':scope+' '+f.predicate+' '+item['key']},
                {'id':'v:'+f.id+':'+item['id'],'record_id':f.id,'kind':'value','text':scope+' '+item['value']}])
    return rows


def build(store, revision, kb, artifact, embed):
    rows=rows_for(artifact)
    vectors=embed.embed([r['text'] for r in rows]) if rows else []
    schema=pa.schema([(k,pa.string()) for k in ['id','record_id','kind','text','kb_id','revision']]
                     + [('vector',pa.list_(pa.float32(),embed.config.dimensions))])
    data=({**r,'kb_id':kb,'revision':revision,'vector':v} for r,v in zip(rows,vectors,strict=True))
    table=lancedb.connect(store.path(revision)).create_table('knowledge',
        data=arrow_batches(data,schema) if rows else None,schema=schema)
    table.create_index('text',config=FTS(**FTS_CONFIG))
    actual=table.to_arrow().column('id').to_pylist()
    if sorted(actual)!=sorted(r['id'] for r in rows): raise ValueError('knowledge_index_mismatch')
    return sorted(actual)


def search(root, revision, kb, query, vector, limit, include_vectors=True):
    table=lancedb.connect(LanceStore(root).path(revision)).open_table('knowledge')
    where=f"kb_id = '{identifier(kb)}' AND revision = '{identifier(revision)}'"
    hits=[]
    for kind in ['proposition','attribute','value']:
        for mode in (['fts','vector'] if vector is not None else ['fts']):
            request=table.search(query if mode=='fts' else vector,query_type=mode)
            if mode=='vector': request=request.distance_type('cosine')
            for rank,row in enumerate(request.where(where+f" AND kind = '{kind}'",prefilter=True).limit(limit).to_list(),1):
                hits.append({**row,'rank':rank,'entrance':kind+':'+mode})
    # Only used for projected proposition path scoring; scoped to this immutable revision.
    if not include_vectors:return hits,{}
    vectors={r['record_id']:r['vector'] for r in table.search().where(where+" AND kind = 'proposition'").limit(20001).to_list()}
    if len(vectors)>20000: raise ValueError('proposition_vector_budget_exceeded')
    return hits,vectors


def fetch_vectors(root,revision,kb,record_ids):
    ids=sorted(set(record_ids))
    if not ids:return {}
    if len(ids)>20000:raise ValueError('proposition_vector_budget_exceeded')
    table=lancedb.connect(LanceStore(root).path(revision)).open_table('knowledge')
    # IDs come from the signed SQL artifact, but still escape SQL literals.
    literal=','.join("'"+str(i).replace("'","''")+"'" for i in ids)
    where=f"kb_id = '{identifier(kb)}' AND revision = '{identifier(revision)}' AND kind = 'proposition' AND record_id IN ({literal})"
    return {r['record_id']:r['vector'] for r in table.search().where(where).select(['record_id','vector']).limit(len(ids)).to_list()}
