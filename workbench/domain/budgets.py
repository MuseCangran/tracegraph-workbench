"""Versioned engineering limits, independent of model context/billing guarantees."""
from copy import deepcopy
import json

POLICY_ID = 'usability-v1'
PROFILES = {
    'fast': dict(context_tokens=6000,max_model_calls=8,max_tool_calls=8,max_rounds=2,deadline_seconds=180,top_k=20,max_actions=6,max_search_rounds=2,max_vision_calls=2),
    'standard': dict(context_tokens=12000,max_model_calls=24,max_tool_calls=16,max_rounds=4,deadline_seconds=600,top_k=30,max_actions=12,max_search_rounds=4,max_vision_calls=4),
    'deep': dict(context_tokens=20000,max_model_calls=32,max_tool_calls=24,max_rounds=6,deadline_seconds=900,top_k=40,max_actions=16,max_search_rounds=6,max_vision_calls=4),
}
DEFAULT_POLICY = {'schema_version':1,'policy_id':POLICY_ID,'profiles':PROFILES,
    'chat':{'max_input_bytes':262144,'input_target_bytes':196608,'proxy_input_tokens':49152,
            'max_output_tokens':4096,'structured_output_tokens':8192,'deep_output_tokens':8192,
            'timeout':240,'thinking_budget':16384},
    'judge':{'max_input_bytes':196608,'input_target_bytes':196608,'proxy_input_tokens':49152,
             'max_output_tokens':4096,'timeout':300,'thinking_budget':32768},
    'thinking_budget_supported':False,'capability_status':'unverified','queue_wait_seconds':300}


def parse_policy(value=None):
    policy = deepcopy(DEFAULT_POLICY) if not value else json.loads(value) if isinstance(value,str) else deepcopy(value)
    if not isinstance(policy,dict) or set(policy)!=set(DEFAULT_POLICY) or policy['schema_version']!=1 or policy['policy_id']!=POLICY_ID:
        raise ValueError('invalid_request_policy')
    # Policy versions are immutable; changing numeric semantics requires a new ID.
    for key in DEFAULT_POLICY:
        if key not in {'thinking_budget_supported','capability_status'} and policy[key]!=DEFAULT_POLICY[key]:
            raise ValueError('request_policy_version_is_immutable')
    if type(policy['thinking_budget_supported']) is not bool or policy['capability_status'] not in {'unverified','documented'}:
        raise ValueError('invalid_request_capability')
    if policy['thinking_budget_supported'] and policy['capability_status']!='documented':
        raise ValueError('thinking_capability_not_confirmed')
    return policy


def resolve_budget(policy_id: str, profile: str, engine: str) -> dict:
    if policy_id != POLICY_ID or profile not in PROFILES or engine not in {'legacy','agent-v1'}:
        raise ValueError('unknown_budget_policy_profile_or_engine')
    return {**PROFILES[profile], 'budget_policy':policy_id,'profile':profile,'engine':engine,
            'queue_wait_seconds':300,'recursion_limit':128}


def purpose_limits(policy: dict, purpose: str) -> dict:
    parsed=parse_policy(policy.get('request_policy'))
    judge=purpose=='judge'
    limits=deepcopy(parsed['judge' if judge else 'chat'])
    if not judge:
        if purpose in {'verification','verification_coverage','answer_structure'}:
            limits['max_output_tokens']=limits['structured_output_tokens']
        elif policy.get('profile')=='deep' and purpose in {'answer','answer_stream','answer_repair'}:
            limits['max_output_tokens']=limits['deep_output_tokens']
    from workbench.models.token_proxy import request_tokenizer
    _,tokenizer_hash=request_tokenizer()
    limits.update(proxy_tokenizer='cl100k_base',proxy_tokenizer_sha256=tokenizer_hash)
    supported=parsed['thinking_budget_supported']
    limits.update(thinking_budget=limits['thinking_budget'] if supported else None,
                  thinking_budget_supported=supported,thinking_availability='supported' if supported else 'unenforced',
                  policy_id=POLICY_ID,purpose=purpose)
    return limits
