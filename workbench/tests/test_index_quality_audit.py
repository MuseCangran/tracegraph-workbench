from workbench.evaluation.audit import audit_index_sources,audit_graph_connectivity


def test_span_coverage_distinguishes_loss_overlap_and_qualifier_boundary():
    blocks=[{'id':'b','text':'Allowed. Except when disabled.','kind':'text'}]
    chunks=[{'id':'c1','role':'leaf','source_spans':[{'block_id':'b','start':0,'end':9}]}, {'id':'c2','role':'leaf','source_spans':[{'block_id':'b','start':9,'end':len(blocks[0]['text'])}]}]
    r=audit_index_sources(blocks,chunks,{})
    assert r['uncovered_characters']==0
    assert r['boundary_candidates']
    assert r['proven_semantic_loss'] is None
    chunks[1]['source_spans'][0]['start']=12
    assert audit_index_sources(blocks,chunks,{})['uncovered_characters']==3


def test_duplicate_quotes_are_not_arbitrarily_located():
    r=audit_index_sources([{'id':'b','text':'Yes. Yes.','kind':'text'}],[],{'propositions':[{'id':'p','text':'Yes.','source_ids':['a','b']}]})
    assert r['uncovered_characters']==9
    assert r['multi_source_propositions']==1


def test_same_names_are_occurrences_not_identity_and_source_only_survives():
    artifact={'entities':[{'id':'a','name':'Google','type':'Org'},{'id':'b','name':'Google','type':'Org'}], 'propositions':[{'id':'p','entities':[]}]}
    r=audit_graph_connectivity(artifact,{'nodes':[],'edges':[]})
    assert r['same_name_type_ids']=={'google|Org':['a','b']}
    assert r['source_only_propositions']==1
    assert r['cross_document_identity_proven'] is False
