from workbench.evaluation.audit import audit_saved_run


def test_top_ranked_gold_dropped():
    row={'gold_evidence':[{'doc_id':'gold'}], 'context_doc_ids':['other'],
         'raw_retrieval':{'evidence':[{'document_name':'gold.txt','evidence_id':'E1'}]},
         'document_ids':{'gold.txt':'gold'}, 'candidate_order':['E1']}
    audit=audit_saved_run(row)
    assert audit['candidate_gold_recall']==1
    assert audit['context_gold_recall']==0
    assert audit['gold_candidate_ranks']==[1]


def test_supported_but_refused_is_review_candidate_not_proven_error():
    row={'status':'refused','source_run':{'verification':{'result':{'supported':True,'unsupported_claims':[], 'missing':['table']}}}}
    audit=audit_saved_run(row)
    assert audit['supported_refusal_review']
    assert audit['legacy_missing_classification']=='unclassified'


def test_unknown_receipt_does_not_become_reusable():
    audit=audit_saved_run({'usage':{'calls':[{'id':'a','status':'response_unknown','attempts':1,'purpose':'chat'}]}})
    assert audit['unknown_call_ids']==['a']
    assert audit['http_attempts']==1
    assert audit['reusable_call_ids']==[]


def test_duplicate_receipts_count_once_and_missing_attempts_stay_unknown():
    c={'id':'a','status':'received','attempts':2,'purpose':'embedding','response':{'data':[]},'usage':{'total_tokens':10}}
    audit=audit_saved_run({'usage':{'calls':[c,c,{'id':'b','status':'received'}]}})
    assert audit['http_attempts']==2
    assert audit['attempt_count_incomplete']
    assert audit['duplicate_call_ids']==['a']
    assert audit['roles']['embedding']['total_tokens']==10
