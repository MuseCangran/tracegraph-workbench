"""Dataset integrity, family isolation and frozen-content identity (no models)."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from workbench.evaluation.agent_portfolio import validate_manifest


@pytest.fixture
def dataset(tmp_path):
    content = b'Synthetic pump: delay 10 ms.\n'
    (tmp_path / 'manual.txt').write_bytes(content)
    manifest = {
        'dataset_id': 'demo-v1', 'schema_version': 1,
        'documents': [{'document_id': 'manual', 'document_family': 'pump',
                       'path': 'manual.txt', 'sha256': hashlib.sha256(content).hexdigest(),
                       'license': 'CC0-1.0', 'synthetic': True}],
        'cases': [{'case_id': 'dev-1', 'document_family': 'pump', 'split': 'dev',
                   'category': 'text', 'question': 'What is the delay?',
                   'reference_facts': ['10 ms'],
                   'evidence_groups': [[{'document_id': 'manual', 'locator': {'line_start': 1, 'line_end': 1}}]],
                   'needs_vision': False, 'expected_status': 'answer',
                   'review_status': 'unreviewed'}],
    }
    def write(value=None):
        path = tmp_path / 'manifest.json'
        path.write_text(json.dumps(value or manifest), encoding='utf-8')
        return path
    return manifest, write


def test_accepts_traceable_synthetic_development_case(dataset):
    manifest, write = dataset
    result = validate_manifest(write())
    assert result.cases[0].reference_facts == ['10 ms']
    assert result.cases[0].review_status == 'unreviewed'
    assert len(result.manifest_hash) == 64


def test_rejects_document_family_leakage_even_with_distinct_question_ids(dataset):
    manifest, write = dataset
    case = dict(manifest['cases'][0], case_id='test-99', split='test')
    manifest['cases'].append(case)
    with pytest.raises(ValueError, match='family'):
        validate_manifest(write())


@pytest.mark.parametrize('field', ['license', 'synthetic'])
def test_requires_explicit_license_and_synthetic_declaration(dataset, field):
    manifest, write = dataset
    del manifest['documents'][0][field]
    with pytest.raises(ValueError):
        validate_manifest(write())


def test_test_question_change_changes_identity_but_json_spacing_does_not(dataset):
    manifest, write = dataset
    manifest['cases'][0]['split'] = 'test'
    path = write()
    before = validate_manifest(path).manifest_hash
    path.write_text(json.dumps(manifest, indent=4), encoding='utf-8')
    assert validate_manifest(path).manifest_hash == before
    manifest['cases'][0]['question'] = 'What is the maximum delay?'
    assert validate_manifest(write()).manifest_hash != before


def test_detects_changed_document_bytes(dataset):
    _, write = dataset
    path = write()
    (path.parent / 'manual.txt').write_text('changed source')
    with pytest.raises(ValueError, match='hash'):
        validate_manifest(path)


@pytest.mark.parametrize('mutation', ['duplicate', 'unknown_source', 'wrong_family', 'path_escape', 'empty_license', 'fake_boolean'])
def test_rejects_untraceable_or_ambiguous_cases(dataset, mutation):
    manifest, write = dataset
    if mutation == 'duplicate':
        manifest['cases'].append(copy.deepcopy(manifest['cases'][0]))
    elif mutation == 'unknown_source':
        manifest['cases'][0]['evidence_groups'][0][0]['document_id'] = 'absent'
    elif mutation == 'wrong_family':
        manifest['cases'][0]['document_family'] = 'other'
    elif mutation == 'path_escape':
        manifest['documents'][0]['path'] = '../manual.txt'
    elif mutation == 'empty_license':
        manifest['documents'][0]['license'] = ' '
    else:
        manifest['documents'][0]['synthetic'] = 'false'
    with pytest.raises(ValueError):
        validate_manifest(write())


def test_shipped_demo_is_ten_unreviewed_development_cases():
    path = Path(__file__).resolve().parents[2] / 'examples/agent-demo/manifest.json'
    result = validate_manifest(path)
    assert len(result.cases) == 10
    assert all(c.split == 'dev' and c.review_status == 'unreviewed' for c in result.cases)
