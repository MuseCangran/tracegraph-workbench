"""Whole source units and optional parents, with exact sent-text accounting."""

import hashlib

from workbench.domain.contracts import ContextBundle, fingerprint


def original_source_text(item):
    if item.source_kind == 'image':
        return "\n".join(f"Derived {o['method']} observation (uncertainty={o['uncertainty']}): {o['text']}" for o in item.observations)
    if item.source_kind == 'table':
        import json
        return 'Deterministic table result, source cells retained: ' + json.dumps(item.table_result, ensure_ascii=False)
    spans=getattr(item,'spans',[])
    def value(span,key,default=None):return span.get(key,default) if isinstance(span,dict) else getattr(span,key,default)
    if not any(value(span,'extraction_method') in {'ocr','vision','visual_proxy'} for span in spans):return item.excerpt
    parts=[];offset=0
    for span in spans:
        length=value(span,'end',0)-value(span,'start',0)
        text=item.excerpt[offset:offset+length];offset+=length+2
        method=value(span,'extraction_method','original_text')
        asset=value(span,'locator',{}).get('asset_id')
        uncertainties={o.get('uncertainty','unknown') for o in item.observations if o.get('asset_id')==asset and o.get('method')==method}
        uncertainty=','.join(sorted(uncertainties)) or 'unknown'
        if method in {'ocr','vision'}:text=f'Derived {method} transcription (uncertainty={uncertainty}): {text}'
        elif method=='visual_proxy':text=f'Visual placeholder, original image requires inspection: {text}'
        parts.append(text)
    return "\n\n".join(parts)


def source_text(item):
    body = original_source_text(item)
    metadata = getattr(item, 'source_metadata', {})
    if not metadata:
        return body
    import json
    return ('[Source identity metadata — not document body]\n'
            + json.dumps(metadata, ensure_ascii=False, sort_keys=True)
            + '\n[Document body]\n' + body)


def build_context(evidence, token_budget, parents=None):
    parents = parents or {}
    by_id = {e.evidence_id: e for e in [*parents.values(), *evidence]}
    ids, omitted = [], []

    def render(selected):
        return "\n".join(
            f"[{eid}] {by_id[eid].document_name}\n{source_text(by_id[eid])}\n"
            for eid in selected
        )

    for item in evidence:
        if item.evidence_id in ids:
            continue
        parent = parents.get(item.evidence_id)
        if parent and parent.evidence_id in ids:
            omitted.append({
                "evidence_id": item.evidence_id,
                "reason": "covered_by_parent",
                "parent_id": parent.evidence_id,
            })
            continue
        if parent:
            # Expand only if the whole parent fits; otherwise retain the hit.
            siblings = {
                eid for eid, p in parents.items() if p.evidence_id == parent.evidence_id
            }
            proposal = [eid for eid in ids if eid not in siblings] + [
                parent.evidence_id
            ]
            if len(render(proposal).encode()) <= token_budget:
                omitted.extend(
                    {
                        "evidence_id": eid,
                        "reason": "covered_by_parent",
                        "parent_id": parent.evidence_id,
                    }
                    for eid in [*ids, item.evidence_id]
                    if eid in siblings
                )
                ids = proposal
                continue
        required = [item.evidence_id]
        if item.retrieved_by == ["graph"] and item.graph_paths:
            # Graph-only sources require a complete supporting path.
            path = min(item.graph_paths, key=lambda p: len(p.get("sources", [])))
            required = sorted(
                {"E" + cid for cid in path.get("sources", [])} | {item.evidence_id}
            )
        if any(eid not in by_id for eid in required):
            omitted.append({
                "evidence_id": item.evidence_id,
                "reason": "graph_support_source_missing",
            })
            continue
        new = [eid for eid in required if eid not in ids]
        cost = len(render(ids + new).encode())
        if cost > token_budget:
            omitted.append({
                "evidence_id": item.evidence_id,
                "reason": "whole_unit_exceeds_remaining_budget",
                "required_group": new,
                "estimated_tokens": cost,
            })
            continue
        ids.extend(new)
    text, paths = render(ids), {}
    for item in evidence:
        for path in item.graph_paths:
            source_ids = ["E" + c for c in path.get("sources", [])]
            paths[fingerprint(path)] = {
                "sources": source_ids,
                "complete_in_context": all(eid in ids for eid in source_ids),
                "missing": [eid for eid in source_ids if eid not in ids],
            }
    return ContextBundle(
        evidence_ids=ids,
        additions=[eid for eid in ids if by_id[eid].origin in {"adjacent", "parent"}],
        omitted=omitted,
        sent_text=text,
        sent_text_hash=hashlib.sha256(text.encode()).hexdigest(),
        estimated_tokens=len(text.encode()),
        token_budget=token_budget,
        graph_path_status=[{"path_id": key, **value} for key, value in paths.items()],
    )


def build_flat_context(evidence,token_budget,top_k):
    """Explicit experimental ablation; source metadata remains intact in storage."""
    flat=[e.model_copy(update={'graph_paths':[]}) for e in evidence[:top_k]]
    return build_context(flat,token_budget).model_copy(update={'renderer':'flat-top-k-ablation-v1'})
