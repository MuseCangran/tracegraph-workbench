"""Offline Vertex transport contract; never invokes a real model or credential."""
import asyncio
import json
import httpx
import pytest
from langchain_core.prompt_values import StringPromptValue
from workbench.evaluation import ragas_runner


def config():
    return dict(provider='vertex', model='gemini-4-hydrogen', project='fixture-project',
                location='global', credentials_file='/fixture/key.json', thinking_level='HIGH',
                timeout=10, max_calls=2, max_output_tokens=8192, max_input_bytes=120000)


def test_vertex_response_receipt_resume_and_no_secret(tmp_path, monkeypatch):
    __import__('ragas')
    seen=[]
    def handler(request):
        seen.append(request)
        assert str(request.url)=='https://aiplatform.googleapis.com/v1/projects/fixture-project/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent'
        assert request.headers['authorization']=='Bearer fixture-secret'
        body=json.loads(request.content)
        assert body['contents'][0]['parts']==[{'text':'review evidence'}]
        assert body['generationConfig']=={'maxOutputTokens':8192,'candidateCount':1,'thinkingConfig':{'thinkingLevel':'HIGH'}}
        return httpx.Response(200,json={'candidates':[{'content':{'parts':[{'thought':True,'text':'private thought'},{'text':'{"verdict":1}'}]},'finishReason':'STOP'}], 'usageMetadata':{'totalTokenCount':21},'modelVersion':'gemini-4-hydrogen'})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    # Auth is an external boundary; missing provider support must fail before any network.
    monkeypatch.setattr(ragas_runner,'vertex_access_token',lambda cfg:'fixture-secret',raising=False)
    p=StringPromptValue(text='review evidence')
    first=asyncio.run(ragas_runner.make_judge(config(),'',tmp_path).agenerate_text(p))
    assert first.generations[0][0].text=='{"verdict":1}'
    assert first.llm_output['finish_reason']=='stop'
    again=asyncio.run(ragas_runner.make_judge(config(),'',tmp_path).agenerate_text(p))
    assert first.generations==again.generations and len(seen)==1
    artifacts=''.join(f.read_text() for f in tmp_path.rglob('*.json'))
    assert 'fixture-secret' not in artifacts and 'private thought' not in artifacts
    receipt=json.loads(next((tmp_path/'calls').glob('*.response.json')).read_text())
    assert receipt['usage']=={'totalTokenCount':21}
    assert receipt['model_version']=='gemini-4-hydrogen'
    next((tmp_path/'calls').glob('*.response.json')).unlink()
    with pytest.raises(RuntimeError,match='prior_judge_outcome_unknown'):
        asyncio.run(ragas_runner.make_judge(config(),'',tmp_path).agenerate_text(p))
    assert len(seen)==1


def test_vertex_configuration_does_not_require_openai_key_or_url():
    from workbench.tasks.catalog import execute_configuration
    import sys
    env={'WORKBENCH_RAGAS_PYTHON':sys.executable,'RAGAS_JUDGE_PROVIDER':'vertex',
         'RAGAS_JUDGE_MODEL':'gemini-4-hydrogen','RAGAS_JUDGE_PROJECT':'fixture-project',
         'RAGAS_JUDGE_CREDENTIALS_FILE':'/fixture/key.json','RAGAS_JUDGE_LOCATION':'global'}
    cfg,error=execute_configuration(env)
    assert error is None
    assert cfg['provider']=='vertex' and cfg['thinking_level']=='HIGH'


def test_vertex_invalid_project_rejected_before_http(tmp_path):
    with pytest.raises(ValueError,match='invalid_vertex'):
        asyncio.run(ragas_runner.make_judge({**config(),'project':'x/../../evil'},'',tmp_path).agenerate_text(StringPromptValue(text='x')))
    assert not list(tmp_path.rglob('*.request.json'))
