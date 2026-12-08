import pytest
from workbench.models.providers import ModelError
from workbench.tests.test_extraction_protocol import DraftProvider
from workbench.tests.test_indexing_speed import platform, build_env


@pytest.mark.parametrize('code',['community_report_invalid','graph_output_incomplete','chat_output_truncated'])
def test_optional_generic_graph_quality_failure_keeps_specialized_pipeline_available(monkeypatch,code):
    from workbench.ingestion.publication import generic_graph_or_degraded
    import workbench.ingestion.graph_adapter as adapter
    def fail(*args,**kwargs):raise ModelError(code)
    monkeypatch.setattr(adapter,'extract_graph',fail)
    p=DraftProvider()
    graph=generic_graph_or_degraded([],p,lambda:None,reports=True,allow_degraded=True)
    assert graph['status']=='empty' and not graph['entities']
    assert graph['quality']['status']=='degraded' and graph['quality']['errors'][0]['code']==code
    assert p.validations[-1]['status']=='generic_graph_unavailable'
    with pytest.raises(ModelError,match=code):
        generic_graph_or_degraded([],p,lambda:None,reports=True,allow_degraded=False)


@pytest.mark.parametrize('error',[ModelError('prior_request_outcome_unknown'),
    ModelError('model_http_error'),RuntimeError('broken program')])
def test_generic_infrastructure_and_program_errors_remain_fatal(monkeypatch,error):
    from workbench.ingestion.publication import generic_graph_or_degraded
    import workbench.ingestion.graph_adapter as adapter
    def fail(*args,**kwargs):raise error
    monkeypatch.setattr(adapter,'extract_graph',fail)
    with pytest.raises(type(error)):
        generic_graph_or_degraded([],DraftProvider(),lambda:None,reports=True,allow_degraded=True)


def test_published_capabilities_do_not_claim_a_rejected_generic_graph(platform,build_env,monkeypatch):
    import workbench.ingestion.graph_adapter as adapter
    from workbench.ingestion.publication import build_config,run_build
    from workbench.storage.schema import IndexRevision
    rid,job,_,_,_=build_env
    monkeypatch.setenv('WORKBENCH_BUILD_PROFILE','reference_full')
    monkeypatch.setenv('WORKBENCH_COMMUNITY_REPORTS','on')
    with platform[1].transaction() as db:
        revision=db.get(IndexRevision,rid)
        revision.manifest={**revision.manifest,'config':build_config()}
    def fail(*args,**kwargs):raise ModelError('community_report_invalid')
    monkeypatch.setattr(adapter,'extract_graph',fail)
    class Graph:
        def close(self):pass
        def build(self,kb,revision,graph):assert graph['status']=='empty'
    monkeypatch.setattr('workbench.graph.store.GraphStore',Graph)
    run_build(platform[1],platform[2],job,'lease')
    with platform[1].transaction() as db:
        revision=db.get(IndexRevision,rid)
        assert revision.status=='ready'
        assert revision.manifest['knowledge_counts']['facts']>0
        assert revision.manifest['extraction_quality']['status']=='degraded'
        assert 'legacy_graph' not in revision.manifest['capabilities']
        assert 'community_reports' not in revision.manifest['capabilities']
    index=platform[0].get('/api/knowledge-bases/'+platform[3]+'/indexes').json()
    assert index['items'][0]['extraction_quality']['generic_graph_errors'][0]['code']=='community_report_invalid'
