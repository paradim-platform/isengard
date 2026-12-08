"""
DICOMweb Capabilities endpoint — PS3.18 §8.9.

GET /api/dicomweb/

Returns a JSON document describing the DICOMweb services available on this server.
No authentication is required: capabilities are a public service-discovery mechanism.
"""

import json

from django.http import HttpRequest, HttpResponse


async def capabilities(request: HttpRequest) -> HttpResponse:
    """
    Return the DICOMweb service capabilities document.

    The response lists each supported service (QIDO-RS, WADO-RS, STOW-RS) along
    with its base URL.  This allows DICOMweb clients to auto-configure without
    prior knowledge of the server layout.

    Reference: PS3.18 §8.9 — Retrieve Capabilities Transaction.
    """
    # Build an absolute base URL so clients receive a fully-qualified service URL.
    scheme = 'https' if request.is_secure() else 'http'
    host = request.get_host()
    base = f'{scheme}://{host}/api/dicomweb'

    payload = {
        'studies': {
            'QIDO-RS': {
                'url': f'{base}/studies',
                'description': 'Query for DICOM studies, series, and instances (PS3.18 §10.6)',
            },
            'WADO-RS': {
                'url': f'{base}/studies/{{study}}',
                'description': 'Retrieve DICOM studies, series, instances, metadata, and rendered objects (PS3.18 §10.4)',
            },
            'STOW-RS': {
                'url': f'{base}/studies',
                'description': 'Store DICOM instances (PS3.18 §10.5)',
            },
        },
        'note': (
            'All endpoints (except this one) require a Bearer token in the '
            'Authorization header. Tokens are scoped to a single Album and must '
            'have can_read=True for GET requests and can_write=True for POST requests. '
            'A token with can_read_metadata=True only (metadata read access) reads QIDO-RS and the three WADO-RS '
            '.../metadata resources.'
        ),
    }

    return HttpResponse(
        content=json.dumps(payload, indent=2),
        content_type='application/json',
        status=200,
    )
