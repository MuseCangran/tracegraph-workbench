"""Versioned, explainable routing. Rules are frozen before any test-set tuning."""
import re


def route(question, config):
    if not config.adaptive_routing or config.profile!='standard':
        return config, {'policy':'manual-v1','reason':'explicit_profile'}
    complex_query=bool(re.search(r'比较|区别|分别|例外|条件|冲突|之前|前置|哪些|为什么|为何|多|compare|versus|before|exception|conflict',question,re.I))
    if complex_query or len(question)>80 or config.self_alignment:
        return config, {'policy':'source-complexity-rules-v1','reason':'dependency_or_scope_markers'}
    fields=config.model_dump()
    fields.update(profile='fast',max_model_calls=min(config.max_model_calls,6),
        max_tool_calls=min(config.max_tool_calls,6),max_rounds=min(config.max_rounds,2),
        deadline_seconds=min(config.deadline_seconds,120),task_planning=False,followup=False)
    if config.graph_strategy!='legacy':fields['graph_strategy']='og_domain'
    return type(config).model_validate(fields), {'policy':'source-complexity-rules-v1','reason':'short_direct_question'}
