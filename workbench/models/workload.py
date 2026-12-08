"""Content-free workload metadata. Estimates never masquerade as provider usage."""
import json
import base64


def usage_numbers(usage):
    if not isinstance(usage, dict):
        return None
    allowed = {'prompt_tokens', 'input_tokens', 'completion_tokens', 'output_tokens',
               'total_tokens', 'cached_tokens', 'reasoning_tokens'}
    nested = {'prompt_tokens_details', 'input_tokens_details',
              'completion_tokens_details', 'output_tokens_details'}
    result = {k:v for k,v in usage.items() if k in allowed and type(v) is int and v >= 0}
    for key in nested:
        if isinstance(usage.get(key), dict):
            result[key] = {k:v for k,v in usage[key].items()
                           if k in {'cached_tokens', 'reasoning_tokens', 'audio_tokens',
                                    'accepted_prediction_tokens', 'rejected_prediction_tokens'}
                           and type(v) is int and v >= 0}
    return result


def text_measurement(text, tokenizer_path=''):
    result = {'utf8_bytes': len(text.encode()), 'characters': len(text),
              'estimated_tokens': None, 'tokenizer_sha256': None}
    if tokenizer_path:
        from workbench.ingestion.chunking import load_tokenizer
        tokenizer, digest = load_tokenizer(tokenizer_path)
        result.update(estimated_tokens=len(tokenizer.encode(text, add_special_tokens=False).ids),
                      tokenizer_sha256=digest)
    return result


def request_measurement(payload, tokenizer_path=''):
    # Wire bytes remain exact; image base64 is excluded from text token estimates.
    serialized = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    image_bytes = 0
    images = 0
    unknown_image_bytes = False
    def without_images(value):
        nonlocal image_bytes, images, unknown_image_bytes
        if isinstance(value, dict):
            if value.get('type') == 'image_url':
                images += 1
                url = value.get('image_url', {}).get('url', '')
                if isinstance(url,str) and url.startswith('data:') and ';base64,' in url:
                    try:
                        image_bytes += len(base64.b64decode(url.split(';base64,',1)[1],validate=True))
                    except ValueError:
                        unknown_image_bytes = True
                else:
                    unknown_image_bytes = True
                return {'type':'image_url','image_url':{'url':'<image>'}}
            return {key:without_images(item) for key,item in value.items()}
        if isinstance(value,list): return [without_images(item) for item in value]
        return value
    text_payload = json.dumps(without_images(payload),ensure_ascii=False,separators=(',', ':'),allow_nan=False)
    measured = text_measurement(text_payload, tokenizer_path)
    return {**measured, 'utf8_bytes':len(serialized.encode()),
            'text_input_bytes':len(text_payload.encode()), 'image_count':images,
            'image_input_bytes':None if unknown_image_bytes else image_bytes,
            'estimate_scope':'serialized_request_json_without_chat_template' if not images else 'text_request_json_excludes_image_base64_without_chat_template',
            'provider_input_tokens':None, 'provider_image_tokens':None}


def visible_output(result, tokenizer_path=''):
    choices = result.get('choices')
    if not isinstance(choices, list):
        return None
    texts = [c['message']['content'] for c in choices
             if isinstance(c, dict) and isinstance(c.get('message'), dict)
             and isinstance(c['message'].get('content'), str)]
    if not texts:
        return None
    return {**text_measurement(''.join(texts), tokenizer_path),
            'estimate_scope': 'visible_content_only_excludes_reasoning'}


def token_value(usage, *paths):
    for path in paths:
        value = usage
        for key in path.split('.'):
            value = value.get(key) if isinstance(value, dict) else None
        if type(value) is int and value >= 0:
            return value
    return None


def summarize_requests(calls):
    from collections import Counter
    fields = {
        'input_tokens': ('prompt_tokens', 'input_tokens'),
        'output_tokens': ('completion_tokens', 'output_tokens'),
        'total_tokens': ('total_tokens',),
        'reasoning_tokens': ('completion_tokens_details.reasoning_tokens', 'output_tokens_details.reasoning_tokens', 'reasoning_tokens'),
        'cached_input_tokens': ('prompt_tokens_details.cached_tokens', 'input_tokens_details.cached_tokens', 'cached_tokens'),
    }
    def total(values):
        known = [v for v in values if v is not None]
        return {'known_total': sum(known) if known or not values else None,
                'unknown_calls': len(values)-len(known)}
    tokens = {name: total([token_value(c.details.get('usage'), *paths) for c in calls])
              for name,paths in fields.items()}
    def field(*path):
        values = []
        for c in calls:
            value = c.details
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            values.append(value)
        return total(values)
    return {'tokens': tokens,
            'statuses': dict(Counter(c.status for c in calls)),
            'purposes': dict(Counter(c.purpose for c in calls)),
            'retry_reasons': dict(Counter(c.details['retry_reason'] for c in calls if c.details.get('retry_reason'))),
            'validation_statuses': dict(Counter(c.details.get('validation', {}).get('status', 'not_recorded') for c in calls)),
            'local_repair_requests': sum(c.purpose == 'specialized_repair_v2' for c in calls),
            'input_json_bytes': field('input_workload', 'utf8_bytes'),
            'visible_output_bytes': field('output_workload', 'utf8_bytes'),
            'http_elapsed_ms': field('http_elapsed_ms'),
            'client_retry_wait_ms': field('client_retry_wait_ms'),
            'provider_queue_ms': field('provider_queue_ms'),
            'provider_service_ms': field('provider_service_ms'),
            'billing_tokens': None, 'quota_tokens': None,
            'token_estimate_note': 'Per-request estimates require an explicit local tokenizer; JSON tokens exclude the provider chat template.',
            'requests': [{'id': c.id, 'purpose': c.purpose, 'status': c.status,
                          **{k:c.details.get(k) for k in ('attempt_number', 'retry_reason', 'http_status',
                              'input_workload', 'output_workload', 'usage', 'http_elapsed_ms',
                              'client_retry_wait_ms', 'provider_queue_ms', 'provider_service_ms', 'validation')}}
                         for c in calls]}
