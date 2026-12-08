"""Conservative comparison coverage over an individual authorized source span."""

import re

from workbench.agent.task_graph import TaskPlan

VERSION = re.compile(r'(?<![A-Z0-9_.])V\d+(?:\.\d+)+(?![A-Z0-9_]|\.\d)', re.I)
OBJECT = re.compile(r'(?<![A-Z0-9])(?=[A-Z0-9-]*[A-Z])[A-Z0-9]+(?:-[A-Z0-9]+)+(?![A-Z0-9])')
FAULT = re.compile(r'(?<![A-Z0-9])E\d+(?![A-Z0-9])', re.I)
COMPARISON = re.compile(r'\b(compare|contrast|difference|differences|versus|vs\.?|compared)\b|相比|比较|对比|区别|差异', re.I)
RESET = re.compile(r'\b(reset|clear|clearing|restore|restoration)\b|复位|解除|恢复', re.I)
# Recognize a direct operation/requirement construction within one clause.
RESET_REQUIREMENT = re.compile(
    r'\b(?:reset|clearing|clear|restore|restoration)\s+(?:requires?|does not require|must|only if|after)\s+'
    r'|(?:复位|解除|恢复)(?:操作)?(?:必须|不需要|无需|需要|须|仅可在|只能在)', re.I)
CONDITION_VALUE = re.compile(
    r'(?:an?\s+)?(?:\d+(?:\.\d+)?\s*(?:-\s*)?(?:seconds?|minutes?|hours?|ms\b|秒|分钟|小时)'
    r'|(?:holding|hold|waiting|wait|observing|observe|pressing|press|closing|close|opening|open)\b'
    r'|按住|保持|等待|观察|按下|关闭|打开)', re.I)
CLAUSE_BREAK = re.compile(r'[,，]|\b(?:but|whereas|while|although|and|or)\b|但是|然而|而且|但|而', re.I)
UNCERTAIN = re.compile(r'\b(?:unknown|unspecified|might|not known|not specified)\b|未说明|不明确|可能', re.I)
SENTENCE = re.compile(r'(?:[^.!?。！？\n]|\.(?=\d))+[.!?。！？]?')


def unique_matches(pattern, text):
    return list(dict.fromkeys(m.group().upper() for m in pattern.finditer(text)))


def contains(text, value):
    """ASCII identifiers use token boundaries, Chinese phrases use literal spans."""
    if not value:
        return False
    left = r'(?<![A-Za-z0-9_])' if value[0].isascii() and value[0].isalnum() else ''
    right = r'(?![A-Za-z0-9_])' if value[-1].isascii() and value[-1].isalnum() else ''
    return bool(re.search(left + re.escape(value) + right, text, re.I))


def sentences(text):
    for match in SENTENCE.finditer(text):
        raw = match.group()
        if raw.strip():
            yield match.start() + len(raw) - len(raw.lstrip()), raw.strip()


def original_sentences(text, span):
    """Never promote a truncated source span to a complete original sentence."""
    for start, quote in sentences(text):
        if span['start'] <= start and start + len(quote) <= span['end']:
            yield {**span, 'start': start, 'end': start + len(quote)}, quote


ATTRIBUTE_PATTERNS = {
    'torque': re.compile(r'\btorque\b|扭矩|力矩', re.I),
    'post-release observation': re.compile(r'post[- ]release|after (?:the )?release|松开后|释放后', re.I),
    'reset conditions': RESET,
}


def question_attribute(text):
    for attribute, pattern in ATTRIBUTE_PATTERNS.items():
        if pattern.search(text):
            return attribute
    degree = re.search(r'\b(?:higher|lower|greater|better|more|less)\s+([\w -]{2,100}?)[?？.]*$', text, re.I)
    if degree:
        return degree.group(1).strip()
    # A literal attribute with a named pair can also be grounded locally.
    match = re.search(r'\b(?:compare|contrast)\s+(?:the\s+)?([\w -]{2,80}?)\s+(?:for|of|between)\s+', text, re.I)
    return match.group(1).strip().removesuffix('s') if match else None


def explicit_objects(question, evidence):
    values = unique_matches(OBJECT, question)
    if values:
        return values
    # Proper names may appear without an identifier prefix. Require the names
    # to occur in retrieved originals, or be explicitly named as a pair.
    pair = re.search(r'\b([A-Z][\w-]*)\s+(?:and|vs\.?|versus|or)\s+([A-Z][\w-]*)\b', question)
    if pair:
        return list(dict.fromkeys(pair.groups()))
    names = re.findall(r'\b[A-Z][\w-]+\b', question)
    return list(dict.fromkeys(name for name in names if not VERSION.fullmatch(name)
                              and not FAULT.fullmatch(name) and not COMPARISON.fullmatch(name)
                              and any(contains(row[2], name) for row in evidence)))


def is_comparison(question, ledger=None):
    if COMPARISON.search(question) or re.search(
            r'\bwhich\b.*\b(?:more|less|longer|shorter|better|higher|lower)\b|哪个更|哪种更'
            r'|\bbetween\b.+?\band\b.+?\b(?:change|changed|different|same|similar)\b', question, re.I):
        return True
    try:
        left, right = TaskPlan.model_validate({'tasks': (ledger or {}).get('tasks')}).tasks
    except ValueError:
        return False
    # Independent sides with the same requested attribute and two explicitly
    # named objects can express a comparison without a comparative cue word.
    return bool(left.required_attributes and left.required_attributes == right.required_attributes
                and not left.depends_on and not right.depends_on
                and len(left.bound_entities) == len(right.bound_entities) == 1
                and left.bound_entities != right.bound_entities
                and all(contains(question, obj) for obj in [*left.bound_entities, *right.bound_entities]))


MODE = re.compile(r'\b([a-z-]+) mode\b|((?:正常|普通|维修|维护|检修|安全|手动|自动)模式)', re.I)
MODE_NAMES = {'正常模式': 'normal mode', '普通模式': 'normal mode', '维修模式': 'service mode',
              '检修模式': 'service mode', '维护模式': 'service mode', 'maintenance mode': 'service mode'}


def modes(text):
    return [MODE_NAMES.get(m.group().casefold(), m.group().casefold()) for m in MODE.finditer(text)]


def applicable(quote, constraints):
    requested_modes = {mode for value in constraints for mode in modes(value)}
    if requested_modes:
        if set(modes(quote)) != requested_modes or re.search(
                r'\b(?:except|unlike|outside|not in|never in|not applicable|unavailable)\b|除外|不适用|以外', quote, re.I):
            return False
    return all(modes(value) or contains(quote, value) for value in constraints)


def comparison_targets(question, ledger, evidence):
    versions = unique_matches(VERSION, question)
    objects = explicit_objects(question, evidence)
    faults = unique_matches(FAULT, question)
    attribute = question_attribute(question)
    rows = ledger.get('tasks') or []
    if not is_comparison(question, ledger):
        return 'not_comparison', []
    simple = not rows
    if len(rows) == 1:
        task = rows[0]
        template = task.get('question_template', '').strip()
        same_pair = len(objects) == 2 and attribute and all(contains(template, t) for t in [*objects, attribute])
        unstructured = not any(task.get(k) for k in ('bound_entities', 'required_attributes', 'known_constraints', 'depends_on'))
        simple = task.get('task_id') == 'original' or (unstructured and (template == question.strip() or same_pair))
    root = rows[0]['task_id'] if rows else 'original'
    if len(versions) == 2 and not objects and simple:
        available = {obj for row in evidence for _, quote in sentences(row[2])
                     if set(unique_matches(VERSION, quote)).intersection(versions)
                     for obj in unique_matches(OBJECT, quote)}
        if len(available) == 1:
            objects = list(available)
    if not simple:
        try:
            tasks = TaskPlan.model_validate({'tasks': rows}).tasks
        except ValueError:
            return 'comparison_unresolved', []
        targets = []
        for task in tasks:
            description = ' '.join([task.question_template, *task.bound_entities, *task.known_constraints.values()])
            found = unique_matches(VERSION, description)
            # Fields supplied by planning must describe the user's actual comparison.
            if len(found) > 1 or (versions and not set(found) <= set(versions)):
                return 'comparison_unresolved', []
            declared = {v for k, v in task.known_constraints.items()
                        if k.casefold() in {'version', 'business_version', 'edition', 'release', '版本'}}
            if len(declared) > 1 or (found and declared and found[0] not in {v.upper() for v in declared}):
                return 'comparison_unresolved', []
            version = next(iter(found), None) or next(iter(declared), None)
            if not version and len(versions) == 1:
                version = versions[0]
            if versions and not version:
                return 'comparison_unresolved', []
            entities = [v for v in task.bound_entities if v.upper() != version and not FAULT.fullmatch(v)]
            if not entities:
                entities = [o for o in objects if contains(description, o)]
            if not entities and len(objects) == 1:
                entities = objects
            attrs = task.required_attributes or ([attribute] if attribute else [])
            if (len(entities) != 1 or len(attrs) != 1
                    or (objects and entities[0].casefold() not in {o.casefold() for o in objects})):
                return 'comparison_unresolved', []
            # The original question's more specific requested attribute takes precedence.
            attr = attribute or attrs[0]
            extras = [v for v in task.known_constraints.values()
                      if v not in entities and v.upper() != version and v.upper() not in faults]
            targets.append((task.task_id, entities[0], version, attr, extras))
        if len(targets) != 2 or len({(t[1].casefold(), t[2]) for t in targets}) != 2:
            return 'comparison_unresolved', []
    elif attribute and len(versions) == 2 and len(objects) == 1:
        targets = [(f'{root}:{v}', objects[0], v, attribute, []) for v in versions]
    elif attribute and len(objects) == 2 and len(versions) <= 1:
        targets = [(f'{root}:{o}', o, next(iter(versions), None), attribute, []) for o in objects]
    else:
        return 'comparison_unresolved', []
    if len(faults) > 1:
        return 'comparison_unresolved', []
    requested_modes = modes(question)
    return 'comparison', [
        {'task_id': task, 'object': obj, 'version': ver, 'fault': next(iter(faults), None),
         'attribute': attr, 'constraints': list(dict.fromkeys([*constraints, *requested_modes]))}
        for task, obj, ver, attr, constraints in targets]


def confirms_attribute(quote, side):
    attr = side['attribute']
    if UNCERTAIN.search(quote):
        return False
    subjects = [side['object'], side.get('version'), side.get('fault')]
    # Remove only the subject explicitly bound to this side. Other business
    # versions, products or clause subjects cannot acquire this predicate.
    pattern = (RESET_REQUIREMENT if attr in {'reset conditions', 'post-release observation'} else
               ATTRIBUTE_PATTERNS.get(attr, re.compile(re.escape(attr), re.I)))
    predicate = pattern.search(quote)
    if not predicate or any(not contains(quote[:predicate.start()], term) for term in subjects if term):
        return False
    prefix = quote
    for term in filter(None, subjects):
        prefix = re.sub(re.escape(term), ' ', prefix, flags=re.I)
    if attr in {'reset conditions', 'post-release observation'}:
        predicate = RESET_REQUIREMENT.search(prefix)
        if not predicate or not re.fullmatch(
                r'(?:[\s:：()（）/—-]|\b(?:for|the|in|on|version|fault|code)\b|对于|版本|故障码|在|的)*',
                prefix[:predicate.start()], re.I):
            return False
        condition = CLAUSE_BREAK.split(prefix[predicate.end():], maxsplit=1)[0]
        if not CONDITION_VALUE.match(condition):
            return False
        if attr == 'post-release observation':
            return bool(ATTRIBUTE_PATTERNS[attr].search(condition) and re.search(r'observ|观察', condition, re.I))
        return True
    if attr == 'torque':
        return bool(re.match(r'^[\s:：()（）/—-]*(?:reset\s+|复位)?(?:torque|扭矩|力矩)\s*'
                             r'(?:is\b|requires?\b|of\b|为|是|[:：=])\s*'
                             r'\d+(?:\.\d+)?\s*(?:N\s*[·⋅. -]?\s*m\b|牛[·米顿 ]*米)', prefix, re.I))
    # Explicit task fields can introduce a new attribute without a domain-specific
    # rule. Admit a direct object–attribute–value statement, never keyword presence.
    return bool(re.match(r"^[\s:：()（）/—-]*(?:'s\s+)?" + re.escape(attr)
                         + r'\s*(?:is\b|are\b|was\b|requires?\b|equals?\b|[:：=]|为|是)\s*\S',
                         prefix, re.I))


def direct_comparison(quote, sides):
    first, second = sides
    if (first['object'] == second['object'] or first['attribute'] != second['attribute']
            or UNCERTAIN.search(quote)):
        return False
    # The compared object must be the grammatical subject, or an expressly
    # qualified form of it. A name in a prior clause cannot own another subject's predicate.
    for subject, other in ((first['object'], second['object']), (second['object'], first['object'])):
        predicate = (re.escape(subject) + r'(?:\s*\([^();.]*\))?'
                     r'(?:,\s*(?:especially|particularly)\s+[^,;.]+,)?\s+'
                     r'(?:demonstrates?|shows?|offers?|has|have|exhibits?|provides?)\s+(?:a\s+)?'
                     r'(?:higher|lower|greater|better|more|less)\s+' + re.escape(first['attribute'])
                     + r'\s+than\s+(?:the\s+)?' + re.escape(other) + r'(?![A-Za-z0-9_-])')
        if re.match(predicate, quote, re.I):
            return True
    return False


def unresolved_sides(question, evidence, selected, kind):
    versions = unique_matches(VERSION, question)
    objects = explicit_objects(question, evidence)
    sides = []
    for version in (versions if len(versions) == 2 else [None]):
        side = {'task_id': 'original', 'version': version, 'comparison_kind': kind, 'status': 'unknown',
                'evidence_id': None, 'span': None, 'quote': None,
                'missing_condition': 'not_comparison' if kind == 'not_comparison' else 'comparison_constraints_unresolved'}
        # A user who asks broadly about implications may still receive the exact
        # observed side fact. It grants no coverage of the unresolved comparison.
        if kind == 'comparison_unresolved' and version and len(objects) == 1:
            for eid, span, text, *metadata in evidence:
                if eid not in selected:
                    continue
                candidates = [(offset, q) for offset, q in sentences(text)
                              if contains(q, objects[0]) and unique_matches(VERSION, q) == [version]]
                if candidates:
                    offset, quote = candidates[0]
                    start = span['start'] + offset
                    side['context_fact'] = {'evidence_id': eid, 'quote': quote,
                        'span': {**span, 'start': start, 'end': start + len(quote)},
                        'source_version': metadata[0] if metadata else None}
                    break
        sides.append(side)
    return sides


def assess_coverage(question, ledger, selected, evidence):
    evidence = list(evidence)
    kind, sides = comparison_targets(question, ledger, evidence)
    if not sides:
        return unresolved_sides(question, evidence, selected, kind)
    selected = set(selected)
    for side in sides:
        side.update(comparison_kind=kind, status='missing', evidence_id=None, quote=None,
                    span=None, source_version=None, missing_condition='no_matching_version_source')
        for row in sorted(evidence, key=lambda item: item[0] not in selected):
            eid, span, text, *metadata = row
            for offset, quote in sentences(text):
                version = side['version']
                if not contains(quote, side['object']) or (version and not contains(quote, version)):
                    continue
                if version and VERSION.fullmatch(version) and unique_matches(VERSION, quote) != [version]:
                    continue
                if any(other['version'] and other['version'] != version and contains(quote, other['version'])
                       for other in sides):
                    continue
                side.update(status='unknown', missing_condition='source_predicate_unresolved')
                shared = direct_comparison(quote, sides)
                other_named = any(other['object'] != side['object'] and contains(quote, other['object']) for other in sides)
                if ((side['fault'] and not contains(quote, side['fault'])) or not applicable(quote, side['constraints'])
                        or (not shared and (other_named or not confirms_attribute(quote, side)))):
                    continue
                start = span['start'] + offset
                side.update(status='selected' if eid in selected else 'candidate_only', evidence_id=eid,
                            quote=quote, direct_comparison=shared,
                            qualifiers=[m.group().strip() for m in re.finditer(
                                r"(?:\b(?:only (?:in|when|if)|unless|after release)\b|仅(?:限|在)|松开后)[^.!?。！？;；]*", quote, re.I)],
                            span={**span, 'start': start, 'end': start + len(quote)},
                            source_version=metadata[0] if metadata else None,
                            missing_condition=None if eid in selected else 'support_not_selected')
                break
            if side['evidence_id']:
                break
    return sides
