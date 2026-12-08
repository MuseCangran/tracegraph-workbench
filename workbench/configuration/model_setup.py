"""Redacted, local-only model setup status derived from persisted settings."""
from workbench.models.providers import ModelError, ProviderConfig


def model_setup(values):
    inherited = not any(key.startswith('WORKBENCH_EXTRACTION_') and value.strip()
                        for key, value in values.items())
    result = {}
    for role in ('chat', 'extraction', 'embedding', 'rerank', 'vision'):
        config = None
        status = 'ready_unverified'
        try:
            config = ProviderConfig.from_env(role, values)
            config.validate_ready()
        except ModelError as exc:
            status = 'missing_credentials' if exc.code.endswith('_missing_credentials') else 'missing_configuration'
        result[role] = {
            'model': config.model if config else '',
            'base_url': config.base_url if config else '',
            'status': status,
            'inherited': role == 'extraction' and inherited,
        }
    return result
