"""Conservative source paragraph support; uncertain qualifiers retain wide bindings."""
import re

POLICY='paragraph-qualified-v1'
CUE=re.compile(r'\b(requires?|required|limited|subject to|must|with|for|depends?|if|when|whenever|provided|providing|during|until|before|after|while|unless|except|only|not|without|otherwise|however|this|these|those|it|they|above|below|following)\b|不|仅|如果|若|当|前提|期间|之前|之后|除外|除非|上述|下述',re.I)


def support_requirements(proposition, facts, relations, blocks):
    fields=[]
    for item in [*facts,*relations]:
        fields.extend([item.unit,item.business_version,*item.conditions.values(),*item.exceptions])
        if item.polarity=='negative':fields.append('__negative__')
    return {'policy':POLICY,'qualifiers':[f for f in fields if f], 'quotes':list(proposition.quotes),
            'anchors': sorted({e.name for e in proposition.entities} | {f.subject for f in facts}
                              | {name for r in relations for name in (r.source, r.target)})}


def _independent_neighbor(text, quotes):
    # Narrow structural evidence: explicit distinct subjects in complete simple
    # declarative clauses. Everything outside this limited shape remains unknown;
    # regex absence alone never establishes independence.
    clause = re.compile(r"([A-Z][A-Za-z0-9_-]*(?: [A-Z][A-Za-z0-9_-]*)*) (?:is|are|was|were) [^.!?;:]+[.!?]$")
    neighbor = clause.fullmatch(text.strip())
    subjects = [match.group(1).casefold() for quote in quotes
                if (match := clause.fullmatch(quote.strip()))]
    return bool(neighbor and len(subjects) == len(quotes)
                and neighbor.group(1).casefold() not in subjects)


def resolve_support(quotes, required_qualifiers, chunk, leaves, blocks, bindings):
    spans=chunk.source_spans; selected=set(); reasons=[]
    for quote in quotes:
        locations=[]
        for i,s in enumerate(spans):
            text=blocks[s['block_id']].text[s['start']:s['end']]
            locations.extend((i,m.start()) for m in re.finditer('(?='+re.escape(quote)+')',text))
        if len(locations)!=1:reasons.append('ambiguous_or_missing_quote');continue
        selected.add(locations[0][0])
    for i in selected:
        for neighbor in [i-1,i+1]:
            if 0<=neighbor<len(spans) and neighbor not in selected:
                b=blocks[spans[neighbor]['block_id']]
                fragment = not re.search(r'[.!?。！？;；][\"\'”’)]*$', b.text.strip())
                shared_anchor = any(anchor.casefold() in b.text.casefold()
                                    for anchor in required_qualifiers.get('anchors', []) if anchor)
                if (CUE.search(b.text) or fragment or shared_anchor
                        or getattr(b,'kind','') in {'table','heading','code'}
                        or not _independent_neighbor(b.text, quotes)):
                    reasons.append('adjacent_qualifier_or_structure')
    text='\n'.join(blocks[spans[i]['block_id']].text for i in selected)
    for qualifier in required_qualifiers['qualifiers']:
        if qualifier=='__negative__' or qualifier not in text:reasons.append('qualifier_needs_wide_support')
    # A stored block is the paragraph unit. Partial paragraph inputs cannot shrink.
    for i in selected:
        s=spans[i]
        if s['start']!=0 or s['end']!=len(blocks[s['block_id']].text):reasons.append('partial_paragraph')
    if reasons or not selected:return bindings,{'policy':POLICY,'mode':'wide','reasons':sorted(set(reasons))}
    block_ids={spans[i]['block_id'] for i in selected}
    return [b for b in bindings if b.block_id in block_ids],{'policy':POLICY,'mode':'paragraph','reasons':[]}
