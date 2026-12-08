"""System checks of settings.EXTERNAL_VIEWER: a half-configured launch is switched off silently otherwise."""

from django.conf import settings
from django.core.checks import Error, Warning, register

# PyJWT's floor for an HS256 key (RFC 7518, 3.2): as many bytes as the hash.
MIN_SECRET_LENGTH = 32


@register()
def check_external_viewer_settings(app_configs, **kwargs) -> list:
    config = settings.EXTERNAL_VIEWER
    messages = []
    # ISENGARD_PUBLIC_URL alone is fine: a deployment may always set it, the viewer being on or not.
    if config['URL'] and not config['PUBLIC_URL']:
        messages.append(
            Warning(
                'The external viewer is off: EXTERNAL_VIEWER_URL is set, but not ISENGARD_PUBLIC_URL.',
                hint='Set ISENGARD_PUBLIC_URL to Isengard as browsers reach it (https://host, no trailing slash).',
                id='external_viewer.W001',
            )
        )
    if config['JWT_SECRET'] and len(config['JWT_SECRET']) < MIN_SECRET_LENGTH:
        messages.append(Error(f'EXTERNAL_VIEWER_JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters long.', id='external_viewer.E001'))
    max_studies = config.get('MAX_STUDIES')
    if not isinstance(max_studies, int) or isinstance(max_studies, bool) or max_studies < 1:
        messages.append(Error("EXTERNAL_VIEWER['MAX_STUDIES'] must be a whole number of at least 1.", id='external_viewer.E002'))
    return messages
