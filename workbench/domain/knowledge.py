"""Immutable specialized representation. Every derived item retains original support."""
from typing import Literal
from pydantic import Field, model_validator
from workbench.domain.contracts import Contract, fingerprint


class Ontology(Contract):
    version: str = 'engineering-v1'
    entity_types: list[str] = ['product', 'component', 'error', 'procedure', 'parameter', 'other']
    predicates: list[str] = ['setting', 'limit', 'requires', 'exception', 'cause', 'procedure', 'definition', 'compatibility']
    # Reviewed identities are keyed by document ID + exact source name, never similarity.
    identity_bindings: dict[str, str] = Field(default_factory=dict)
    identity_reviews: dict[str, str] = Field(default_factory=dict)
    source_families: dict[str, str] = Field(default_factory=dict)
    source_kinds: dict[str, Literal['original', 'copy', 'derived', 'unknown']] = Field(default_factory=dict)

    @model_validator(mode='after')
    def reviewed(self):
        if any(not self.identity_reviews.get(k) for k in self.identity_bindings):
            raise ValueError('identity_binding_requires_review_reference')
        return self

    @property
    def digest(self):
        return fingerprint(self.model_dump())


class Binding(Contract):
    chunk_id: str
    document_id: str
    document_version_id: str
    content_revision_id: str
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1)

    @model_validator(mode='after')
    def span(self):
        if self.end <= self.start or self.end - self.start != len(self.quote):
            raise ValueError('invalid_source_span')
        return self


class Entity(Contract):
    id: str
    name: str
    type: str
    namespace: str
    name_bindings: list[Binding] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    alias_evidence: dict[str, list[Binding]] = Field(default_factory=dict)


def merge_entities(records):
    """Merge only equal already-reviewed IDs; retain every original name proof."""
    by_id={}
    for entity in records:
        if entity.id not in by_id:
            by_id[entity.id]=entity
            continue
        previous=by_id[entity.id]
        if (previous.type,previous.namespace)!=(entity.type,entity.namespace):
            raise ValueError('entity_identity_metadata_conflict')
        names={}
        for row in [previous,entity]:
            for name,bindings in [(row.name,row.name_bindings),*row.alias_evidence.items()]:
                names.setdefault(name,{})
                names[name].update({fingerprint(b.model_dump()):b for b in bindings})
        canonical=min(previous.name,entity.name)
        by_id[entity.id]=entity.model_copy(update={'name':canonical,
            'name_bindings':list(names[canonical].values()),
            'aliases':sorted(name for name in names if name!=canonical and names[name]),
            'alias_evidence':{name:list(bindings.values()) for name,bindings in names.items() if name!=canonical and bindings}})
    return list(by_id.values())


class Proposition(Contract):
    id: str
    text: str
    entities: list[str]
    bindings: list[Binding] = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)
    extraction_hash: str
    support_policy: dict = Field(default_factory=dict)
    mapping_status: Literal['complete', 'partial', 'unmapped'] = 'unmapped'
    validation_state: str = 'source_validated_semantics_unreviewed'


class Fact(Contract):
    id: str
    subject: str
    predicate: str
    value: str
    unit: str = ''
    polarity: Literal['positive', 'negative'] = 'positive'
    business_version: str = ''
    conditions: dict[str, str] = Field(default_factory=dict)
    exceptions: list[str] = Field(default_factory=list)
    proposition_id: str
    source_ids: list[str] = Field(min_length=1)
    ontology_hash: str

    @property
    def scope_key(self):
        return fingerprint([self.subject, self.predicate, self.unit, self.business_version, self.conditions, self.exceptions])


class Relation(Contract):
    id: str
    source: str
    target: str
    predicate: str
    proposition_id: str
    source_ids: list[str] = Field(min_length=1)
    business_version: str = ''
    conditions: dict[str, str] = Field(default_factory=dict)
    unit: str = ''
    polarity: Literal['positive', 'negative'] = 'positive'
    exceptions: list[str] = Field(default_factory=list)


class KnowledgeArtifact(Contract):
    schema_version: str = 'specialized-v1'
    # Program-generated quality metadata, never populated from model output.
    quality: dict = Field(default_factory=dict)
    relations: list[Relation] = Field(default_factory=list)
    entities: list[Entity] = Field(default_factory=list)
    propositions: list[Proposition] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)

    @model_validator(mode='after')
    def references(self):
        entities = {e.id for e in self.entities}
        props = {p.id: p for p in self.propositions}
        if len(entities) != len(self.entities) or len(props) != len(self.propositions):
            raise ValueError('duplicate_knowledge_id')
        for p in self.propositions:
            if not set(p.entities) <= entities or not {b.chunk_id for b in p.bindings} <= set(p.source_ids):
                raise ValueError('unbound_proposition')
        for f in self.facts:
            if f.subject not in entities or f.proposition_id not in props or set(f.source_ids) != set(props[f.proposition_id].source_ids):
                raise ValueError('unbound_fact')
        for r in self.relations:
            if r.source not in entities or r.target not in entities or r.proposition_id not in props or set(r.source_ids) != set(props[r.proposition_id].source_ids):
                raise ValueError('unbound_relation')
        return self


class EvidenceGroup(Contract):
    id: str
    items: list[str]
    alternatives: list[list[str]] = Field(min_length=1)
    task_id: str = 'original'
    score: float = 1.0
    kind: str = 'fact'
    applicability: Literal['applicable', 'unknown', 'incompatible', 'conflicting'] = 'unknown'
    path: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def nonempty(self):
        if not self.items or any(not a for a in self.alternatives):
            raise ValueError('empty_evidence_group')
        return self


def fact_items(fact):
    """Scoped flattened attribute/value pairs; equivalent items share coverage IDs."""
    fields={'predicate':fact.predicate, 'value':fact.value, 'unit':fact.unit,
            'polarity':fact.polarity, 'business_version':fact.business_version,
            **{'condition.'+k:v for k,v in fact.conditions.items()},
            **{'exception.'+str(i):v for i,v in enumerate(fact.exceptions)}}
    return [{'id':fingerprint([fact.subject,fact.predicate,fact.business_version,fact.conditions,fact.exceptions,key,value]),
             'key':key,'value':value} for key,value in fields.items() if value]
