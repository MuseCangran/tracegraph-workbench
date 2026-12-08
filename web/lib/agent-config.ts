export function engineSettings(profile: 'legacy' | 'fast' | 'standard' | 'deep' | undefined, budgetPolicy?: 'usability-v1') {
  return !profile || profile === 'legacy' ? {engine:'legacy' as const} : {engine:'agent-v1' as const,agent_config:{profile,...(budgetPolicy?{budget_policy:budgetPolicy}:{})}};
}
