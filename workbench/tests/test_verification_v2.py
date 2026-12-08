"""Offline publication decisions preserve only individually supported claims."""
import json
from types import SimpleNamespace

import pytest

from workbench.agent import verification as contract
from workbench.agent.answering import QueryAnswering
from workbench.agent.source_verifier import source_report
from workbench.models.providers import ModelError


def historical_verdict(*supports, answerability='complete', blocking=(), advisory=()):
    return {'claims': [{'index': i, 'support': support, 'reason': 'Cited original supports the assertion.'}
                       for i, support in enumerate(supports)],
            'answerability': answerability, 'blocking_gaps': list(blocking), 'advisory_gaps': list(advisory)}


def verdict(*supports, answerability='complete', blocking=(), advisory=()):
    return {'claims':[{'index':i,'support':support,'kind':'domain_fact','reason':'fixture',
        'anchors':[{'evidence_id':'E1','quote':'F-TPICH'}]} for i,support in enumerate(supports)],
        'requirements':[{'text':'core','status':'fulfilled' if answerability!='none' else 'unknown',
            'claim_indexes':[0],'reason':'fixture'}]+([{'text':'second','status':'missing','claim_indexes':[],'reason':'fixture'}] if answerability=='partial' else []),
        'gaps':[{'text':t,'kind':'advisory','requirement_indexes':[]} for t in advisory]}


def answer(*texts):
    return {'status': 'answered' if texts else 'refused',
            'claims': [{'text': t, 'citations': ['E1']} for t in texts], 'missing': []}


class Chat:
    def __init__(self, responses):
        self.responses = {k: list(v) for k, v in responses.items()}
        self.calls = []
        self.validations = []

    def chat(self, messages, purpose, json_mode=False):
        self.calls.append((purpose, messages))
        value = self.responses[purpose].pop(0)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)

    def record_validation(self, value):
        self.validations.append(value)


def engine(responses, *, room=False):
    chat = Chat(responses)
    run = SimpleNamespace(
        spec=SimpleNamespace(question='What does F-TPICH carry?', scope=None, engine='specialized', stream_answer=False,
                             config=SimpleNamespace(verify=True, source_verification=False, self_alignment=False)),
        room_for=lambda n: room, scope_guard=lambda: None, emit=lambda *args: None)
    return QueryAnswering(run, chat), chat


def state(draft):
    from workbench.tests.test_specialized import ev
    return {'draft': draft, 'evidence':[ev('1','F-TPICH carries a Layer 1 transmitted precoding indicator for uplink CLTD.').model_dump()], 'context': {'evidence_ids': ['E1'],
                                      'sent_text': '[E1] F-TPICH carries a Layer 1 transmitted precoding indicator for uplink CLTD.'}}


def test_advisory_table_gap_keeps_supported_ftpich():
    draft = answer('F-TPICH carries a Layer 1 transmitted precoding indicator for uplink CLTD.')
    query, chat = engine({'verification': [verdict('supported', advisory=['Table 16D is not provided.'])]})
    result = query.verify(state(draft))
    assert result['status'] == 'answered'
    assert result['draft']['claims'] == draft['claims']
    assert len(chat.calls) == 1


def test_budget_exhaustion_keeps_supported_subset():
    query, _ = engine({'verification': [verdict('supported', 'unsupported', answerability='partial')]})
    result = query.verify(state(answer('Supported indicator.', 'Invented quantity.')))
    assert result['status'] == 'partial'
    assert [c['text'] for c in result['draft']['claims']] == ['Supported indicator.']
    assert result['stop'] == 'repair_budget_exhausted'


@pytest.mark.parametrize('failure', [ModelError('model_timeout_response_unknown'), 'not JSON'])
def test_failed_reverification_preserves_previously_supported_subset(failure):
    query, chat = engine({'verification': [verdict('supported', 'unsupported', answerability='partial'), failure],
                          'answer_repair': [answer('Unverified replacement.')]}, room=True)
    result = query.verify(state(answer('Supported indicator.', 'Invented quantity.')))
    assert result['status'] == 'partial'
    assert [c['text'] for c in result['draft']['claims']] == ['Supported indicator.']
    assert result['verification']['repairs'] == 1
    assert len(chat.calls) == 3


def test_empty_claim_refusal_needs_no_verification_or_repair():
    query, chat = engine({})
    result = query.verify(state(answer()))
    assert result['status'] == 'refused'
    assert chat.calls == []


def test_invalid_citation_discards_only_affected_claim_before_verification():
    draft = answer('Supported indicator.', 'Foreign fact.')
    draft['claims'][1]['citations'] = ['FOREIGN']
    query, _ = engine({'answer': [draft]})
    result = query.generate(state(draft))
    assert result['status'] == 'partial'
    assert [c['text'] for c in result['draft']['claims']] == ['Supported indicator.']


@pytest.mark.parametrize('indexes', [[1], [-1], [0, 0], []])
def test_invalid_verdict_indexes_cannot_publish(indexes):
    raw = verdict('supported')
    raw['claims'] = [{'index': i, 'support': 'supported', 'reason': 'supported'} for i in indexes]
    query, _ = engine({'verification': [raw]})
    result = query.verify(state(answer('Supported indicator.')))
    assert result['status'] == 'refused'
    assert result['verification']['item_errors']


def test_legacy_supported_missing_is_audit_only():
    raw = {'supported': True, 'unsupported_claims': [], 'conflicts': [], 'missing': ['Table 16D']}
    query, _ = engine({'verification': [raw]})
    result = query.verify(state(answer('Supported indicator.')))
    assert result['status'] == 'refused'
    assert result['verification']['legacy_audit']['unclassified_gaps'] == ['Table 16D']


def test_unregistered_sources_have_unknown_independence():
    evidence = SimpleNamespace(excerpt='Original text.', evidence_id='E1', document_id='d1', document_sha256='hash')
    report = source_report([evidence])
    assert report['independent_source_count'] is None
    assert report['independence_status'] == 'unknown'


@pytest.mark.parametrize('support,ability,blocking,status', [
    (['supported'], 'complete', [], 'answered'),
    (['supported'], 'partial', ['Necessary second component absent.'], 'partial'),
    (['supported'], 'none', ['Cannot identify which document “this” refers to.'], 'refused'),
    (['supported', 'unsupported'], 'complete', [], 'partial'),
])
def test_decision_core_coverage_controls_status(support, ability, blocking, status):
    draft = contract.Answer.model_validate(answer(*['Fact ' + str(i) for i in range(len(support))]))
    decision = contract.decide_answer(draft, contract.VerificationV2.model_validate(
        historical_verdict(*support, answerability=ability, blocking=blocking)), ['E1'])
    assert decision.status == status
    assert len(decision.claims) == (0 if status == 'refused' else 1)


def test_supported_comparison_and_cross_document_inference_are_preserved():
    draft = contract.Answer.model_validate({'status': 'answered', 'claims': [
        {'text': 'A (6) is less than B (8).', 'citations': ['E1', 'E2']}], 'missing': []})
    result = contract.decide_answer(draft, contract.VerificationV2.model_validate(historical_verdict('supported')), ['E1', 'E2'])
    assert result.status == 'answered' and result.claims == draft.claims


def test_program_error_is_not_a_format_error():
    query, _ = engine({'verification': [ValueError('program defect')]})
    with pytest.raises(ValueError, match='program defect'):
        query.verify(state(answer('Fact.')))
