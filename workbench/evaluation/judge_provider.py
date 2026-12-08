"""Explicit Judge transports; credentials never enter public configuration or receipts."""
import re


def vertex_endpoint(config):
    for key in ('project', 'location', 'model'):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', config.get(key, '')):
            raise ValueError('invalid_vertex_' + key)
    location = config['location']
    host = 'aiplatform.googleapis.com' if location == 'global' else location + '-aiplatform.googleapis.com'
    return (f"https://{host}/v1/projects/{config['project']}/locations/{location}"
            f"/publishers/google/models/{config['model']}:generateContent")


def judge_configuration(environ):
    from workbench.evaluation.benchmark import endpoint
    provider = environ.get('RAGAS_JUDGE_PROVIDER', 'openai')
    model = environ.get('RAGAS_JUDGE_MODEL', '')
    if not model:
        raise ValueError('judge_model_required')
    if provider == 'openai':
        base = environ.get('RAGAS_JUDGE_BASE_URL', '')
        if not base:
            raise ValueError('judge_base_url_required')
        # Preserve legacy protocol fingerprints when the provider is omitted.
        return {'base_url': endpoint(base), 'model': model}
    if provider != 'vertex':
        raise ValueError('unsupported_judge_provider')
    config = {'provider': provider, 'model': model,
              'project': environ.get('RAGAS_JUDGE_PROJECT', ''),
              'location': environ.get('RAGAS_JUDGE_LOCATION', 'global'),
              'credentials_file': environ.get('RAGAS_JUDGE_CREDENTIALS_FILE', ''),
              'thinking_level': environ.get('RAGAS_JUDGE_THINKING_LEVEL', 'HIGH')}
    vertex_endpoint(config)
    if not config['credentials_file']:
        raise ValueError('vertex_credentials_file_required')
    if config['thinking_level'] not in {'LOW', 'MEDIUM', 'HIGH', 'XHIGH'}:
        raise ValueError('invalid_vertex_thinking_level')
    return config


def vertex_access_token(config):
    """Refresh OAuth only when a new paid request has passed admission checks."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    import requests
    credentials = service_account.Credentials.from_service_account_file(
        config['credentials_file'], scopes=['https://www.googleapis.com/auth/cloud-platform'])
    with requests.Session() as session:
        session.trust_env = False
        credentials.refresh(Request(session=session))
    return credentials.token


def vertex_payload(config, text, stop=None):
    generation = {'maxOutputTokens': config['max_output_tokens'], 'candidateCount': 1,
                  'thinkingConfig': {'thinkingLevel': config.get('thinking_level', 'HIGH')}}
    if stop:
        generation['stopSequences'] = stop
    return {'contents': [{'role': 'user', 'parts': [{'text': text}]}],
            'generationConfig': generation}


def vertex_response(data):
    candidates = data.get('candidates') or []
    candidate = candidates[0] if candidates else {}
    text = ''.join(p.get('text', '') for p in candidate.get('content', {}).get('parts', [])
                   if not p.get('thought'))
    finish = candidate.get('finishReason')
    return {'content': text, 'usage': data.get('usageMetadata'),
            'finish_reason': {'STOP': 'stop', 'MAX_TOKENS': 'length'}.get(finish, finish),
            'model_version': data.get('modelVersion')}
