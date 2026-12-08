from datetime import timedelta

PUBLIC_URL = 'https://isengard.example.org'
EXTERNAL_VIEWER_URL = 'https://viewer.example.org/'
EXTERNAL_VIEWER_ORIGIN = 'https://viewer.example.org'

# override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON): the feature as configured in production.
EXTERNAL_VIEWER_ON = {
    'URL': EXTERNAL_VIEWER_URL,
    'PUBLIC_URL': PUBLIC_URL,
    'JWT_SECRET': 'test-secret-of-at-least-32-characters!',
    'JWT_TTL': timedelta(hours=1),
    'LAUNCH_TTL': timedelta(seconds=60),
    'MAX_STUDIES': 4,
}
EXTERNAL_VIEWER_OFF = {**EXTERNAL_VIEWER_ON, 'URL': ''}
