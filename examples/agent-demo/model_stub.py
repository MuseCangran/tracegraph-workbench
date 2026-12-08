#!/usr/bin/env python3
"""Serve only the local TraceGraph pump smoke fixture over OpenAI-style HTTP."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re

FACT = 'E17 indicates a temperature interlock.'
QUESTION = 'What does the PUMP-A error code E17 indicate?'
EXTRACTION_SCHEMA = 'extraction-draft-v2'


def extraction(blocks):
    propositions = []
    for block in blocks:
        key = block['id']
        row = {'blocks': [key], 'entities': [], 'facts': [], 'relations': []}
        if FACT in block['text']:
            row['entities'].append({'ref': {'block': key, 'quote': 'E17', 'context': FACT}, 'type': 'error'})
            row['facts'].append({'subject': 0, 'predicate': 'definition', 'value': 'temperature interlock',
                                 'unit': '', 'polarity': 'positive', 'business_version': '',
                                 'conditions': {}, 'exceptions': []})
        propositions.append(row)
    return {'schema': EXTRACTION_SCHEMA, 'propositions': propositions}


def query_answer(payload):
    if payload['question'] != QUESTION:
        raise ValueError('unknown fixture question')
    sections = re.split(r'(?m)^\[(E[0-9a-f]{32})\][^\n]*\n', payload['context'])
    for evidence_id, source in zip(sections[1::2], sections[2::2], strict=True):
        if FACT in source:
            return {'status': 'answered', 'claims': [{'text': FACT, 'citations': [evidence_id]}], 'missing': []}
    return {'status': 'refused', 'claims': [], 'missing': ['Expected fixture fact absent from evidence']}


def response(path, body):
    if path == '/v1/embeddings' and body['model'] == 'smoke-embedding':
        return {'data': [{'index': i, 'embedding': [1.0, (len(text) % 17 + 1) / 20]}
                         for i, text in enumerate(body['input'])]}
    if path == '/v1/chat/completions':
        messages = body['messages']
        model = body['model']
        payload = json.loads(messages[-1]['content'])
        if model == 'smoke-extraction' and EXTRACTION_SCHEMA in messages[0]['content'] and 'blocks' in payload:
            content = extraction(payload['blocks'])
        elif model == 'smoke-chat' and 'context' in payload:
            content = query_answer(payload)
        else:
            raise ValueError('unsupported fixture prompt')
        return {'choices': [{'message': {'content': json.dumps(content)}, 'finish_reason': 'stop'}]}
    raise ValueError('unsupported fixture endpoint')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_stream(self, payload):
        answer = json.loads(payload['choices'][0]['message']['content'])
        prose = 'The expected pump fact was absent from the supplied excerpts.'
        if answer['claims']:
            claim = answer['claims'][0]
            prose = claim['text'] + ' [' + claim['citations'][0] + ']'
        chunk = {'choices': [{'index': 0, 'delta': {'content': prose}, 'finish_reason': 'stop'}]}
        data = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/health':
            self.send_json(200, {'status': 'ready'})
        else:
            self.send_json(404, {'error': 'unsupported fixture endpoint'})

    def do_POST(self):
        try:
            content_length = int(self.headers['Content-Length'])
            if not 0 < content_length <= 1000000:
                raise ValueError('invalid request length')
            body = json.loads(self.rfile.read(content_length))
            payload = response(self.path, body)
        except (KeyError, ValueError, TypeError, IndexError):
            self.send_json(400, {'error': 'unsupported fixture request'})
            return
        model = body['model']
        if model == 'smoke-chat' and body.get('stream') is True:
            print('Local fixture served smoke-chat stream', flush=True)
            self.send_stream(payload)
        else:
            print(f'Local fixture served {model}', flush=True)
            self.send_json(200, payload)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.serve_forever()
