"""Recover only original task inputs and source identity, never evaluation labels."""
from pathlib import Path
from workbench.evaluation.files import read_rows, sha
from workbench.domain.source_identity import source_identity, install_source_manifest


def provided_document_ids(case, corpus, library):
    metadata = case.get('metadata') or {}
    explicit = metadata.get('provided_doc_ids')
    if explicit is not None:
        wanted = [d for d in corpus if d['doc_id'] in explicit]
        if len(wanted) != len(set(explicit)):
            raise ValueError('provided_context_missing')
    elif metadata.get('no_answer_scope') == 'provided_context':
        source = metadata.get('source_doc_id')
        wanted = [d for d in corpus if str(d.get('metadata', {}).get('upstream_doc_id')) == str(source)]
        # Old packs only retain the upstream doc ID. Never guess between contexts.
        if source is None or len(wanted) != 1:
            raise ValueError('provided_context_ambiguous_or_missing')
    else:
        return []
    by_name = {s['filename']: s['document_id'] for s in library['sources']}
    try:
        return sorted({by_name[d['upload_filename']] for d in wanted})
    except KeyError:
        raise ValueError('provided_context_not_in_library') from None


def build_source_manifest(dataset_root, libraries):
    documents = []
    datasets = []
    for kind, library in sorted(libraries.items()):
        folder = Path(dataset_root) / kind
        corpus = read_rows(folder / 'corpus.jsonl')
        sources = {s['filename']: s for s in library['sources']}
        if set(sources) != {d['upload_filename'] for d in corpus}:
            raise ValueError('source_manifest_inventory_mismatch')
        datasets.append({'dataset': kind, 'corpus_sha256': sha((folder / 'corpus.jsonl').read_bytes())})
        for doc in corpus:
            src = sources[doc['upload_filename']]
            if sha((folder / 'documents' / doc['upload_filename']).read_bytes()) != src['sha256']:
                raise ValueError('source_manifest_body_hash_mismatch')
            documents.append({**src, 'dataset': kind, 'doc_id': doc['doc_id'],
                              'kb_id': library['kb_id'], 'revision_id': library['revision_id'],
                              'source_metadata': source_identity(doc)})
    return {'schema': 'source-identity-v1', 'datasets': datasets,
            'documents': sorted(documents, key=lambda d: d['document_id']),
            'policy': 'all corpus source identities; no questions, references or gold evidence',
            'model_calls': 0, 'index_rebuilds': 0}
