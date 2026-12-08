"""Deterministic applicability and duplicate-source diagnostics; no majority truth vote."""
from collections import defaultdict
from workbench.domain.contracts import fingerprint


def applicability(fact, constraints):
    known=constraints.get('conditions',{})
    version=constraints.get('business_version')
    if version and fact.business_version and version!=fact.business_version:return 'incompatible'
    if constraints.get('subject') and constraints['subject']!=fact.subject:return 'incompatible'
    if any(k in known and known[k]!=v for k,v in fact.conditions.items()):return 'incompatible'
    if fact.exceptions or (fact.business_version and not version) or any(k not in known for k in fact.conditions):return 'unknown'
    return 'applicable'


def compare_facts(facts):
    groups=defaultdict(list); conflicts=[];versions=[]
    for f in facts:groups[(f.subject,f.predicate)].append(f)
    for rows in groups.values():
        for i,a in enumerate(rows):
            for b in rows[i+1:]:
                if a.business_version!=b.business_version:
                    versions.append({'facts':[a.id,b.id],'versions':[a.business_version,b.business_version]})
                elif a.scope_key==b.scope_key and (a.value,a.polarity)!=(b.value,b.polarity):
                    conflicts.append({'facts':[a.id,b.id],'sources':sorted(set(a.source_ids+b.source_ids)), 'resolution':'unresolved'})
    return {'conflicts':conflicts,'version_differences':versions}


def source_report(evidence, families=None, kinds=None):
    families=families or {};kinds=kinds or {}
    duplicate=defaultdict(list);declared=defaultdict(list)
    # Conservatively join declared families when their cited originals contain
    # identical text, even if review metadata mistakenly labels both originals.
    parents={};text_families=defaultdict(set);document_families=defaultdict(set)
    def root(x):
        parents.setdefault(x,x)
        while parents[x]!=x:
            parents[x]=parents[parents[x]];x=parents[x]
        return x
    for e in evidence:
        digest=fingerprint(' '.join(e.excerpt.split()))
        duplicate[digest].append(e.evidence_id)
        declared[families.get(e.document_id,'unknown:'+e.document_id)].append(e.evidence_id)
        if e.document_id in families:
            family=families[e.document_id];root(family)
            text_families[digest].add(family)
            if e.document_sha256:document_families[e.document_sha256].add(family)
    for group in [*text_families.values(),*document_families.values()]:
        ordered=sorted(group)
        for family in ordered[1:]:parents[root(family)]=root(ordered[0])
    return {'duplicate_text_groups':[v for v in duplicate.values() if len(v)>1],
        'declared_source_families':dict(declared),
        'independent_source_count': (len({root(families[e.document_id]) for e in evidence if e.document_id in families and kinds.get(e.document_id)=='original'})
            if all(e.document_id in families and e.document_id in kinds for e in evidence) else None),
        'independence_status': ('known' if all(e.document_id in families and e.document_id in kinds for e in evidence) else 'unknown'),
        'unreviewed_sources':sorted({e.document_id for e in evidence if e.document_id not in families}),
        'policy':'copies_and_derived_summaries_are_not_independent_corroboration'}


def conflict_candidates(facts):
    """Relationships to inspect against originals, never a global veto."""
    groups=defaultdict(list);result=[]
    for fact in facts:groups[(fact.subject,fact.predicate)].append(fact)
    for rows in groups.values():
        for i,a in enumerate(rows):
            for b in rows[i+1:]:
                if a.business_version!=b.business_version:
                    kind='version_difference'
                elif a.scope_key==b.scope_key and a.value==b.value and a.polarity!=b.polarity:
                    kind='potential_contradiction'
                elif (a.value,a.polarity,a.scope_key)!=(b.value,b.polarity,b.scope_key):
                    kind='value_difference'
                else:continue
                result.append({'kind':kind,'diagnostic_only':True,
                    'scope_completeness':'unverified','facts':[a.model_dump(),b.model_dump()],
                    'sources':sorted(set(a.source_ids+b.source_ids))})
    return result


def claim_diagnostics(answer, evidence, facts):
    from workbench.retrieval.context import source_text
    sources={e.evidence_id:{'evidence_id':e.evidence_id,'text':source_text(e),
             'source_kind':e.source_kind,'document_version_id':e.document_version_id} for e in evidence}
    candidates=conflict_candidates(facts)
    return [{'index':i,'text':claim.text,'citations':claim.citations,
        'cited_sources':[sources[eid] for eid in claim.citations if eid in sources],
        'counterevidence':[source for eid,source in sources.items() if eid not in claim.citations],
        'counterevidence_positive_support_allowed':False,
        'candidate_relationships':candidates,'candidate_relevance':'requires_semantic_review'}
        for i,claim in enumerate(answer.claims)]


def semantic_diagnostics(facts, evidence, allowed_source_ids=None):
    """Include partial AND obligations without treating derived fields as support."""
    selected={e.chunk_id for e in evidence}
    if allowed_source_ids is not None:
        allowed = set(allowed_source_ids)
        facts = [f for f in facts if set(f.source_ids) <= allowed]
    relevant=[f for f in facts if set(f.source_ids)&selected]
    return {'conflict_candidates':conflict_candidates(relevant),
            'partial_structured_facts':[{'fact':f.model_dump(),'diagnostic_only':True,
                'missing_source_ids':sorted(set(f.source_ids)-selected)}
                for f in relevant if not set(f.source_ids)<=selected]}
