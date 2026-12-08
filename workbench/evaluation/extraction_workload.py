"""Offline serialized workload ablation on declared synthetic inputs, no model calls.

Outputs are hand-authored contract-equivalent examples, not observed generations.
The bundled retrieval tokenizer is a proxy, not the extraction model tokenizer.
"""
import json
from types import SimpleNamespace as NS

from workbench.domain.knowledge import Ontology
from workbench.ingestion.chunking import ChunkingConfig
from workbench.ingestion.specialized import extraction_payload, Extraction, PROMPT
from workbench.ingestion.extraction_v2 import SCHEMA, PROMPT as V2_PROMPT, convert_item, PropositionDraft
from workbench.models.workload import request_measurement, text_measurement


def fixture(count):
    blocks, spans, items = {}, [], []
    for i in range(count):
        name = f'ACME-{i+1}'
        text = (f'版本 3.2 的设备 {name} 仅当双机开启，不得超过 10 ms；例外是灾备。'
                '本条约束适用于本节所列设备的运行检查。检查时应先核对设备铭牌与运行模式，'
                '再读取监控面板的响应时间；应保留检查记录以便后续核查。'
                '不得把其他型号的检测值用于本设备的合格判断，具体操作依照本节流程执行。')
        blocks[str(i)] = NS(text=text,kind='paragraph',heading_path=['合成设备约束'])
        spans.append(dict(block_id=str(i),start=0,end=len(text)))
        items.append(dict(blocks=[f'b{i}'],entities=[dict(ref=dict(block=f'b{i}',quote=name),type='product')],
                          facts=[dict(subject=0,predicate='limit',value='10',unit='ms',polarity='negative',
                                      business_version='3.2',conditions={'模式':'双机开启'},exceptions=['灾备'])],relations=[]))
    source = '\n\n'.join(b.text for b in blocks.values())
    chunk = NS(source_spans=spans,retrieval_text='[标题路径] 合成设备约束\n'+source)
    config = dict(schema_version='specialized-v1',extractor='source-bound-v1')
    a1 = extraction_payload(chunk,blocks,Ontology(),config)
    b1 = {k:v for k,v in a1.items() if k != 'input_version'}
    b1['retrieval_context'] = chunk.retrieval_text
    a2 = {**a1,'extractor':'source-bound-v2','draft_schema':SCHEMA,
          'repair_policy':{'attempts':0,'prompt_hash':None}}
    compact = dict(schema=SCHEMA,propositions=items)
    canonical = {b['id']:b for b in a1['blocks']}
    legacy = Extraction(propositions=[convert_item(PropositionDraft.model_validate(i),canonical,Ontology()) for i in items]).model_dump()
    return b1,a1,a2,legacy,compact


def request(prompt,payload):
    return {'model':'synthetic-fixed-model', 'messages':[{'role':'system','content':prompt},
            {'role':'user','content':json.dumps(payload,ensure_ascii=False)}],
            'max_tokens':1200,'temperature':0,'response_format':{'type':'json_object'}}


def report():
    tokenizer = ChunkingConfig().tokenizer_path
    samples = []
    for count in (1,4,8):
        b1,a1,a2,legacy,compact = fixture(count)
        groups = {}
        for name,prompt,payload,output in [('B1',PROMPT,b1,legacy),('A1',PROMPT,a1,legacy),('A2',V2_PROMPT,a2,compact)]:
            groups[name] = {'input':request_measurement(request(prompt,payload),tokenizer),
                            'example_output':text_measurement(json.dumps(output,ensure_ascii=False),tokenizer)}
        samples.append({'source_blocks':count,'groups':groups,
                        'A1_input_json_bytes_saved':groups['B1']['input']['utf8_bytes']-groups['A1']['input']['utf8_bytes'],
                        'A2_example_output_bytes_saved':groups['A1']['example_output']['utf8_bytes']-groups['A2']['example_output']['utf8_bytes']})
    return {'schema':'offline-extraction-workload-v1','source':'synthetic hand-authored contract fixtures',
            'real_model_calls':0,'provider_usage':None,'wall_clock_speedup':None,
            'quality_evaluation':'not_measured','tokenizer_role':'bundled BGE-M3 proxy, NOT extraction model billing',
            'limitations':['A2 prompt is longer; include prompt cost when evaluating.',
                          'Example outputs do not predict weak-model output length, omissions, reasoning or retries.',
                          'Coverage checks validate declared blocks, not semantic fact recall.',
                          'Original source is retained in program materialization and downstream indexes.'],
            'samples':samples}


if __name__ == '__main__':
    print(json.dumps(report(),ensure_ascii=False,indent=2))
