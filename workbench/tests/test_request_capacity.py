import hashlib
import json
import httpx
import pytest
from workbench.models.providers import Provider,ProviderConfig,ModelError
from workbench.tests.test_model_providers import mock_http


def test_final_wire_measured_after_format_prompt(monkeypatch):
    sent=[]
    def respond(request):
        sent.append(request.content)
        return httpx.Response(200,json={'choices':[{'message':{'content':'{}'},'finish_reason':'stop'}]})
    mock_http(monkeypatch,respond)
    provider=Provider(ProviderConfig('chat','http://fixture.invalid','m',json_mode='prompt',max_input_bytes=262144))
    provider.request_policy={'profile':'standard'}
    provider.chat([{'role':'user','content':'中文\\路径'}], 'verification',True)
    manifest=provider.calls[-1].get('request_manifest',{})
    assert manifest.get('request_hash')==hashlib.sha256(sent[0]).hexdigest()
    assert json.loads(sent[0])['max_tokens']==8192


def test_final_prompt_overflow_is_no_http(monkeypatch):
    sent=[]
    mock_http(monkeypatch,lambda req: sent.append(req) or httpx.Response(200,json={'choices':[{'message':{'content':'{}'}}]}))
    provider=Provider(ProviderConfig('chat','http://fixture.invalid','m',json_mode='prompt',max_input_bytes=100))
    with pytest.raises(ModelError,match='chat_input_limit'):
        provider.chat([{'role':'user','content':'short'}],json_mode=True)
    assert sent==[]
    assert provider.calls==[]


def test_shared_fact_binding_dedup_is_semantically_lossless():
    from workbench.agent.verification_payload import build_verification_payload
    from workbench.agent.verification import Answer
    from workbench.tests.test_specialized import ev
    fact={'id':'f','subject':'A','predicate':'setting','value':'off','conditions':{'dual':'on'},'exceptions':['DR'],'polarity':'negative'}
    diagnostics={'partial_structured_facts':[{'fact':fact,'missing_source_ids':['b']}],
                 'conflict_candidates':[{'facts':[fact,fact],'unknown_relationship':{'keep':True}}]}
    answer=Answer(status='answered',claims=[{'text':'off','citations':['Ea']}],missing=[])
    payload=build_verification_payload('q',answer,{'Ea':ev('a'),'Eb':ev('b','counterexample')},diagnostics)
    assert len(payload.get('fact_table',{}))==1
    from workbench.agent.verification_payload import expand_payload
    assert expand_payload(payload)['source_diagnostics']==diagnostics
    assert payload['source_table']['Eb']['text']=='counterexample'
    assert payload['claims'][0]['counterevidence']==['Eb']


def test_request_hard_boundary():
    from workbench.models.request_budget import measure_request,wire_bytes
    body={'messages':[{'role':'user','content':''}]}
    padding=262144-len(wire_bytes(body))
    body['messages'][0]['content']='a'*padding
    limits={'max_input_bytes':262144,'proxy_input_tokens':1000000}
    assert measure_request(body,limits)['allowed']
    body['messages'][0]['content']+='a'
    assert not measure_request(body,limits)['allowed']


def test_shared_group_keeps_every_and_or_alternative():
    from workbench.agent.verification_payload import build_verification_payload,expand_payload
    from workbench.agent.verification import Answer
    from workbench.tests.test_specialized import ev
    evidence={e.evidence_id:e for e in [ev('a',graph_paths=[{'group_id':'g','sources':['a','b'],'items':['f'],'kind':'fact'}]),
        ev('b',graph_paths=[{'group_id':'g','sources':['a','c'],'items':['f'],'kind':'fact'}]),ev('c')]}
    payload=build_verification_payload('q',Answer(status='refused',claims=[],missing=[]),evidence,{})
    groups=expand_payload(payload)['structural_support']
    assert groups[0]['alternatives']==[['Ea','Eb'],['Ea','Ec']]


def test_work_target_headroom_is_available_with_explicit_proxy_tokenizer():
    from workbench.models.request_budget import measure_request
    from workbench.domain.budgets import purpose_limits
    result=measure_request({'messages':[{'role':'user','content':' information '*17000}]},purpose_limits({},'verification'))
    assert result['text_bytes']>196608
    assert result['allowed'] and result['over_target']
    assert result.get('tokenizer_sha256')


def test_opaque_aliases_preserve_full_audit_and_source_conditions():
    from workbench.agent.verification_payload import build_verification_payload,expand_payload,model_payload
    from workbench.agent.claim_review import verification_input
    from workbench.agent.verification import Answer
    from workbench.tests.test_specialized import ev
    evidence={'Ea':ev('a','@id:0 and literal condition')}
    answer=Answer(status='refused',claims=[],missing=[])
    fact={'id':'a'*64,'subject':'b'*64,'predicate':'requires','value':'v','conditions':{'hash':'c'*64}}
    diagnostic={'unknown':[fact,fact]}
    payload=build_verification_payload('@id:0',answer,evidence,diagnostic)
    assert expand_payload(payload)==verification_input('@id:0',answer,evidence,diagnostic,lossless=True)
    wire=model_payload(payload)
    assert 'identifier_table' not in wire
    assert payload['identifier_table']
    assert wire['source_table']['Ea']['text']=='@id:0 and literal condition'
    assert 'c'*64 in __import__('json').dumps(wire)


def test_request_proxy_has_offline_identity_and_handles_special_token_text():
    from workbench.models.request_budget import measure_request
    value=measure_request({'messages':[{'role':'user','content':'<|endoftext|> 中文'}]},{'max_input_bytes':10000,'proxy_input_tokens':49152})
    assert value['allowed'] and value['proxy_input_tokens']>0
    assert value['proxy_method']=='cl100k_base_exact_json_proxy_not_generator_tokens'
    assert len(value['tokenizer_sha256'])==64
