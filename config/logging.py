"""Central logging configuration for isengard.

Loaded by config/settings/base.py as the Django LOGGING setting, so every settings module uses it. Modules keep
using ``logging.getLogger(__name__)``; levels and handlers are controlled here. The level comes from the LOG_LEVEL
environment variable, INFO by default.
"""

import logging
import os
import warnings

DEFAULT_LEVEL = 'INFO'


def log_level(value: str | None) -> str:
    """The level named by LOG_LEVEL, in any case: INFO when it is unset, or unknown rather than failing at startup."""
    if not value:
        return DEFAULT_LEVEL
    level = value.strip().upper()
    if level not in logging.getLevelNamesMapping():
        warnings.warn(f'LOG_LEVEL={value!r} is not a logging level: using {DEFAULT_LEVEL}.', stacklevel=2)
        return DEFAULT_LEVEL
    return level


def logging_config(level: str) -> dict:
    return {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {
            'verbose': {
                'format': '{asctime} - {name} - {levelname} - {message}',
                'style': '{',
            },
        },
        'handlers': {
            'console': {
                'class': 'logging.StreamHandler',
                'formatter': 'verbose',
            },
        },
        'root': {
            'handlers': ['console'],
            'level': level,
        },
        'loggers': {
            'apps.dicomweb': {'handlers': ['console'], 'level': level, 'propagate': False},
            'apps.albums': {'handlers': ['console'], 'level': level, 'propagate': False},
            'apps.core': {'handlers': ['console'], 'level': level, 'propagate': False},
            # httpx logs every request it sends to Orthanc at INFO.
            'httpx': {'level': 'WARNING'},
        },
    }


LOGGING = logging_config(log_level(os.environ.get('LOG_LEVEL')))
