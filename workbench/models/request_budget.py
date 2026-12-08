"""The finalized JSON body is both the measured object and the transmitted object."""
from copy import deepcopy
import hashlib
import json
from urllib.parse import urlsplit
from workbench.models.workload import request_measurement


def wire_bytes(body):
    return json.dumps(body,ensure_ascii=False,separators=(',', ':'),allow_nan=False).encode('utf-8')


def measure_request(body: dict, limits: dict) -> dict:
    from workbench.models.token_proxy import request_tokenizer
    workload=request_measurement(body)
    def text_only(value):
        if isinstance(value,dict):
            if value.get('type')=='image_url':return {'type':'image_url','image_url':{'url':'<image>'}}
            return {k:text_only(v) for k,v in value.items()}
        if isinstance(value,list):return [text_only(v) for v in value]
        return value
    tokenizer,tokenizer_hash=request_tokenizer()
    proxy=len(tokenizer.encode(wire_bytes(text_only(body)).decode(),disallowed_special=()))
    size=workload['text_input_bytes']
    hard=limits['max_input_bytes']
    return {'wire_bytes':len(wire_bytes(body)), 'text_bytes':size,
        'image_bytes':workload['image_input_bytes'],'proxy_input_tokens':proxy,
        'proxy_method':'cl100k_base_exact_json_proxy_not_generator_tokens',
        'tokenizer_sha256':tokenizer_hash,
        'limits':deepcopy(limits),'request_hash':hashlib.sha256(wire_bytes(body)).hexdigest(),
        'part_sizes':{k:len(wire_bytes(v)) for k,v in body.items()},
        'over_target':size>limits.get('input_target_bytes',hard),
        'allowed':size<=hard and (proxy is None or proxy<=limits.get('proxy_input_tokens',float('inf')))}


def add_chat_thinking(body: dict, endpoint: str, enabled: bool | None) -> None:
    if enabled is None:
        return
    if urlsplit(endpoint).hostname == 'ark.cn-beijing.volces.com':
        body['thinking'] = {'type': 'enabled' if enabled else 'disabled'}
    else:
        body['enable_thinking'] = enabled


def prepare_chat_request(messages: list[dict], purpose: str, limits: dict, provider: dict) -> dict:
    body={'model':provider['model'],'messages':deepcopy(messages),
          provider.get('token_parameter','max_tokens'):limits['max_output_tokens']}
    if provider.get('temperature') is not None:
        body['temperature'] = provider['temperature']
    add_chat_thinking(body, provider.get('endpoint', ''), provider.get('enable_thinking'))
    if provider.get('json_requested'):
        if provider.get('json_mode','json_object')=='json_object':
            body['response_format']={'type':'json_object'}
        else:body['messages'].insert(0,{'role':'system','content':'Return only a valid JSON object. Do not use Markdown fences or add explanations.'})
    if provider.get('stream'):
        body.update(stream=True,stream_options={'include_usage':True})
    if limits.get('thinking_budget_supported') and limits.get('thinking_budget') is not None:
        body['thinking_budget']=limits['thinking_budget']
    return {'body':body,'manifest':{**measure_request(body,limits),'purpose':purpose}}
