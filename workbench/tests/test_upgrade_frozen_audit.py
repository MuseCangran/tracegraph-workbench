"""Offline accounting of historical artifacts without invoking providers."""
import pytest

from workbench.evaluation import audit


def test_upgrade_frozen_audit_counts_actual_trace_and_attempts():
    row = {
        'case_id': 'fixture', 'run_id': 'run', 'status': 'partial',
        'usage': {'calls': [{'id': 'one', 'attempts': 2}]},
        'source_run': {'context_bundle': {'selection_trace': [
            {'task_membership': []}, {'task_membership': ['old', 'new']},
        ]}},
    }
    result = audit.audit_frozen_batch([row], {'fixture': 3})
    assert result == {
        'unique_cases': 1, 'statuses': {'partial': 1}, 'answer_http_attempts': 2,
        'judge_http_attempts': 3, 'cases_with_trace': 1, 'selection_records': 2,
        'records_with_membership': 1,
    }


@pytest.mark.parametrize('rows,scores', [
    ([{'case_id': 'fixture'}] * 2, {'fixture': 0}),
    ([{'case_id': 'fixture'}], {'other': 0}),
])
def test_upgrade_frozen_audit_rejects_mismatched_cases(rows, scores):
    with pytest.raises(ValueError, match='frozen_case_set_mismatch'):
        audit.audit_frozen_batch(rows, scores)
