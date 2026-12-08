"""Immutable V3 factual view; historical outputs never acquire inferred kinds."""
from workbench.evaluation.files import identity
from workbench.domain.contracts import fingerprint
from workbench.agent.claim_review import claim_hash

VIEW_VERSION='v3-domain-facts-1'


def build_scoring_view(row):
    verification=(row.get('source_run') or {}).get('verification') or {}
    binding=verification.get('binding',{})
    available=(verification.get('protocol') in {'verification-v3','verification-v3.1','verification-v3.2'} and binding.get('run_id')==row.get('run_id')
               and verification.get('binding_hash')==fingerprint(binding)
               and binding.get('context_hash')==fingerprint(row.get('sent_text',''))
               and binding.get('revisions')==row.get('scope',{}).get('revisions',{}))
    reviews=verification.get('final_claim_reviews',[])
    by_hash={}
    for record in reviews:by_hash.setdefault(record.get('claim_hash'),[]).append(record)
    claims=[];gaps=list((verification.get('result') or {}).get('gaps',[])) if available else []
    if available:
        for claim in verification.get('final_claims',[]):
            records=by_hash.get(claim_hash(claim),[])
            if len(records)!=1 or records[0].get('support')!='supported':continue
            if records[0].get('kind')=='domain_fact':claims.append(claim)
            else:gaps.append(claim)
    view={'version':VIEW_VERSION,'question':row['user_input'],'reference':row['reference'],
          'factual_response':'\n\n'.join(c['text'] for c in claims),'claims':claims,'gaps':gaps,
          'availability':'available' if available else 'kind_unavailable',
          'original_sample_hash':identity(row),'verification_protocol':verification.get('protocol')}
    return {**view,'view_hash':identity(view)}
