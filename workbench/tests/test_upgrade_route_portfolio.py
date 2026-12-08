"""Offline enterprise submission replays for first-action routing and history."""
import json
from hashlib import sha256

import httpx
import pytest

from workbench.agent.workflow import run_query
from workbench.domain.budgets import purpose_limits
from workbench.domain.contracts import QueryScope
from workbench.models.providers import Provider
from workbench.models.request_budget import measure_request
from workbench.retrieval.lance import LanceStore
from workbench.storage.schema import (
    Chunk, ContentBlock, ContentRevision, Conversation, Document, DocumentVersion,
    QueryRun, RevisionChunk, RevisionDocument, Turn, uid,
)
from workbench.tests.test_upgrade_workflow import (
    PROVIDER_CHAT, action, media_platform, query_case, submit_upgrade,
)


@pytest.fixture
def index_sources(query_case, monkeypatch, tmp_path):
    """Write real SQL sources and their searchable LanceDB rows."""
    case = query_case
    ids = case.ids
    root = tmp_path / 'indexes'
    monkeypatch.setenv('WORKBENCH_INDEX_ROOT', str(root))
    monkeypatch.setattr(LanceStore, 'search', _lance_search)

    def build(*sources):
        rows, documents = [], []
        with case.database.transaction() as db:
            for position, (name, text) in enumerate(sources):
                if position == 0:
                    doc = db.get(Document, ids['doc'])
                    doc.name = name
                    chunk = db.get(Chunk, case.evidence_id[1:])
                    block = db.get(ContentBlock, chunk.source_spans[0]['block_id'])
                else:
                    doc = Document(id=uid(), kb_id=ids['kb'], name=name)
                    db.add(doc)
                    db.flush()
                    version = DocumentVersion(
                        id=uid(), document_id=doc.id, kb_id=ids['kb'], number=1,
                        sha256=sha256(text.encode()).hexdigest(), asset_path='source',
                        byte_size=len(text.encode()), media_type='text/plain',
                    )
                    db.add(version)
                    db.flush()
                    content = ContentRevision(
                        id=uid(), document_version_id=version.id, config_fingerprint='3' * 64,
                        parser_config={}, content_hash='3' * 64,
                    )
                    db.add(content)
                    db.flush()
                    block = ContentBlock(
                        id=uid(), document_version_id=version.id, content_revision_id=content.id,
                        ordinal=0, kind='paragraph', locator={'line_start': 1}, heading_path=[],
                    )
                    chunk = Chunk(
                        id=uid(), document_version_id=version.id, content_revision_id=content.id,
                        ordinal=0,
                    )
                    db.add_all([block, chunk])
                    db.add(RevisionDocument(
                        revision_id=ids['r1'], document_id=doc.id, document_version_id=version.id,
                        content_revision_id=content.id,
                    ))
                chunk.text = chunk.retrieval_text = block.text = text
                chunk.source_spans = [{'block_id': block.id, 'start': 0, 'end': len(text)}]
                if position:
                    db.flush()
                    db.add(RevisionChunk(revision_id=ids['r1'], chunk_id=chunk.id))
                rows.append({'id': chunk.id, 'kb_id': ids['kb'], 'revision': ids['r1'],
                             'text': text, 'vector': [1.0]})
                documents.append((doc.id, 'E' + chunk.id))
        LanceStore(root).build(ids['r1'], rows)
        return documents

    return build


_lance_search = LanceStore.search


@pytest.mark.parametrize(('question', 'source_index', 'first', 'trigger'), [
    pytest.param(
        'According to this document, what is the usage of F-TPICH?', 0,
        action('stop', reason_summary='No document available.'), 'No document available.', id='document-prefix',
    ),
    pytest.param(
        '根据《接收机说明》，F-TPICH用于什么？', 1,
        action('read_source', {'evidence_id': 'invented'}), 'unsupported_source', id='other-document',
    ),
    pytest.param(
        '取消订单需要哪些条件？', 2,
        action('stop', reason_summary='No document available.'), 'No document available.', id='operation-as-topic',
    ),
])
def test_upgrade_first_action_recovers_one_original_search(
        query_case, submit_upgrade, index_sources, question, source_index, first, trigger):
    case = query_case
    sources = [
        ('radio-protocol.txt', 'An F-TPICH carries a transmitted precoding indicator for uplink CLTD operation.'),
        ('接收机说明.txt', 'F-TPICH 在上行闭环发射分集时传输预编码指示。'),
        ('orders.txt', '取消订单需要提供订单号和购买日期。'),
    ]
    document, evidence = index_sources(*sources)[source_index]
    text = sources[source_index][1]
    case.answer = {'status': 'answered', 'claims': [{'text': text, 'citations': [evidence]}]}
    case.responses['agent_decision'] = [first, action('answer')]
    submit_upgrade[0](question, {'parent_context': False}, document_ids=[document])
    run_query(case.database, case.settings, case.run_id)

    saved = case.snapshot()
    receipt, = saved.retrievals
    assert receipt.payload['query'] == question
    assert [(hit['chunk_id'], hit['channel']) for hit in receipt.payload['hits']] == [(evidence[1:], 'bm25')]
    fallback, = [e.payload for e in saved.events if e.kind == 'agent_first_action_fallback']
    assert fallback['executed'] and fallback['trigger'] == trigger and fallback['hit_count'] == 1
    assert (saved.run.status, saved.run.stop_reason) == ('answered', 'answer_ready')
    assert len(saved.turns) == 1
    assert saved.run.citations == [evidence] and text in saved.run.answer


@pytest.mark.parametrize(('question', 'first', 'skip', 'stop'), [
    pytest.param(
        '能否替我取消订单并发送确认邮件？',
        action('stop', reason_summary='无法替用户取消订单或发送确认邮件。'),
        'external_operation', '无法替用户取消订单或发送确认邮件。', id='external-operation',
    ),
    pytest.param(
        'Could you cancel the order and email me the confirmation?',
        action('search_text', {'query': 'orders'}, task='lookup',
               plan={'tasks': [{'task_id': 'lookup', 'question_template': 'Find instructions in the manual'}]}),
        'external_operation', 'external_operation', id='model-misroutes-external-operation',
    ),
    pytest.param(
        '那个呢？',
        action('stop', reason_summary='Which one?', task='lookup',
               plan={'tasks': [{'task_id': 'lookup', 'question_template': 'Find instructions in the manual'}]}),
        'not_document_question', 'Which one?', id='needs-clarification',
    ),
])
def test_upgrade_first_action_does_not_retrieve_for_other_intents(
        query_case, submit_upgrade, question, first, skip, stop):
    case = query_case
    case.responses['agent_decision'] = [first, action('answer')]
    submit_upgrade[0](question)
    run_query(case.database, case.settings, case.run_id)

    saved = case.snapshot()
    assert not case.searches and not saved.retrievals
    fallback, = [e.payload for e in saved.events if e.kind == 'agent_first_action_fallback']
    assert not fallback['executed'] and fallback['stop_reason'] == skip
    assert (saved.run.status, saved.run.stop_reason) == ('no_evidence', stop)


@pytest.mark.parametrize(('declarations', 'followup', 'expected', 'stale'), [
    pytest.param(
        ['My model is PUMP-A, fault code E17, and version V2.0.', '更正，版本是V2.1。'],
        'How do I clear it now?',
        {'product': {'value': 'PUMP-A', 'turn': 1}, 'fault_code': {'value': 'E17', 'turn': 1},
         'business_version': {'value': 'V2.1', 'turn': 2}}, ['V2.0'], id='ported-chinese-correction',
    ),
    pytest.param(
        ['我的产品是Pump-A，故障码e17，版本v2.0。', 'Correction: the version is V2.1.',
         '不，改用v2.2。'],
        '这个故障现在怎么清除？',
        {'product': {'value': 'Pump-A', 'turn': 1}, 'fault_code': {'value': 'e17', 'turn': 1},
         'business_version': {'value': 'v2.2', 'turn': 3}}, ['v2.0', 'V2.1'], id='two-corrections',
    ),
    pytest.param(
        ['My model is PUMP-A, fault code E17, and version V2.0.', '改用产品Pump-B。',
         '更正，版本是v3.1。'],
        '这个型号现在怎么重启？',
        {'product': {'value': 'Pump-B', 'turn': 2}, 'business_version': {'value': 'v3.1', 'turn': 3}},
        ['PUMP-A', 'E17', 'V2.0'], id='product-switch',
    ),
])
def test_upgrade_long_history_sends_latest_authorized_constraints_on_turn_nine(
        query_case, submit_upgrade, index_sources, monkeypatch, declarations, followup, expected, stale):
    case = query_case
    ids = case.ids
    resolved = ' '.join(expected[key]['value'] for key in ('product', 'fault_code', 'business_version') if key in expected)
    query = f'{resolved} reset procedure'
    text = f'{resolved} reset requires a 60 second observation.'
    (document, evidence), (other_document, other_evidence) = index_sources(
        ('current-manual.txt', text), ('other-manual.txt', 'Confidential evidence for OTHER-MODEL.'),
    )
    case.answer = {'status': 'answered', 'claims': [{'text': text, 'citations': [evidence]}]}
    questions = [
        *declarations,
        *['Investigation in progress.'] * (4 - len(declarations)),
        'Would model INQUIRY-MODEL with fault code E444 on version V4.4 fare any differently?',
        'Investigation in progress.',
        'My model is SECRET-MODEL E999, version V9.9.',
        'My model is OTHER-MODEL E888, version V8.8.',
    ]
    with case.database.transaction() as db:
        db.get(Conversation, ids['conversation']).next_position = 9
        for position, question in enumerate(questions, 1):
            wrong_document = position == 8
            wider_scope = position == 6
            scope = QueryScope(
                user_id=ids['alice'], revisions={ids['kb']: ids['r1']},
                permission_epochs={ids['kb']: 99 if position == 7 else 0},
                document_ids=[] if wider_scope else [other_document if wrong_document else document],
                allowed_chunk_ids=[] if wider_scope else [(other_evidence if wrong_document else evidence)[1:]],
            )
            rid = uid()
            db.add(QueryRun(
                id=rid, conversation_id=ids['conversation'], user_id=ids['alice'], request_key=rid,
                scope=scope.model_dump(), config={}, question=question,
                answer=('OUTSIDE-DOCUMENT-ANSWER' if wider_scope else 'History is reference only. ')
                       + ('|cell|値|' * 300), status='answered',
            ))
            db.flush()
            db.add(Turn(conversation_id=ids['conversation'], position=position, run_id=rid))

    actual_requests = []
    real_client = httpx.Client

    def respond(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][-1]['content'])
        if 'ledger' in payload:
            actual_requests.append((request.content, body, payload))
            result = (action('answer') if payload['ledger']['evidence_ids'] else
                      action('search_text', {'query': query}))
        else:
            result = case.answer
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(result)}}]})

    submit_upgrade[0](followup, {'profile': 'standard', 'budget_policy': 'usability-v1'},
                      conversation_id=ids['conversation'])
    monkeypatch.setattr(Provider, 'chat', PROVIDER_CHAT)
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    run_query(case.database, case.settings, case.run_id)

    assert len(actual_requests) == 2
    measurements = []
    for wire, body, payload in actual_requests:
        assert payload['question'] == followup
        history = payload['conversation_for_reference_only']
        constraints = next((entry['user_constraints'] for entry in history if 'user_constraints' in entry), {})
        assert constraints == expected
        assert all(value not in wire.decode() for value in [
            'SECRET-MODEL', 'OTHER-MODEL', 'OUTSIDE-DOCUMENT-ANSWER', *stale,
        ])
        measured = measure_request(body, purpose_limits({'profile': 'standard'}, 'agent_decision'))
        assert measured['wire_bytes'] == len(wire) and measured['allowed']
        assert measured['proxy_input_tokens'] > 0 and 'not_generator_tokens' in measured['proxy_method']
        measurements.append((measured['wire_bytes'], measured['proxy_input_tokens']))
    print(f'{followup} (wire bytes, proxy input tokens)={measurements}')

    saved = case.snapshot()
    receipt, = saved.retrievals
    assert receipt.payload['query'] == query
    assert [hit['chunk_id'] for hit in receipt.payload['hits']] == [evidence[1:]]
    assert (saved.run.status, saved.run.stop_reason) == ('answered', 'answer_ready')
    assert [turn.position for turn in saved.turns] == [9]
    assert saved.run.citations == [evidence] and text in saved.run.answer


@pytest.mark.parametrize('question', ['请问是否可以替我取消订单？', 'Do me a favor and cancel my order.'])
def test_upgrade_first_action_external_polite_directive(question):
    from workbench.agent.controller import first_request_kind
    assert first_request_kind(question) == 'external_operation'


@pytest.mark.parametrize('question', ['产品是PUMP-B吗？', 'Version V9.8?'])
def test_upgrade_long_history_questions_do_not_declare_constraints(question):
    from workbench.agent.runtime import declared_constraints
    assert declared_constraints(question) == {}
    assert declared_constraints('Version V1.2. What about it?') == {'business_version': 'V1.2'}
