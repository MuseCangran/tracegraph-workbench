"""Synthetic verifier replies for control-flow tests, not semantic quality tests."""
def supported_payload(payload, supported=True, partial=False):
    claims=[]
    for c in payload['claims']:
        claims.append({'index':c['index'],'support':'supported' if supported else 'unsupported',
            'kind':'domain_fact','reason':'Synthetic boundary fixture.',
            'anchors':[{'evidence_id':eid,'quote':payload['source_context'][eid]['text']} for eid in c['cited_sources']]})
    requirements=[{'text':'core','status':'fulfilled' if supported else 'missing',
                   'claim_indexes':[0] if supported else [],'reason':'Synthetic boundary fixture.'}]
    if partial:requirements.append({'text':'second core','status':'missing','claim_indexes':[],'reason':'Absent.'})
    return {'claims':claims,'requirements':requirements,'gaps':[]}
