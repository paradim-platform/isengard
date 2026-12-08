"""CORS for the external viewer: the viewer runs on its own origin and calls Isengard from the browser (configuration and DICOMweb).

Only the origin of settings.EXTERNAL_VIEWER['URL'] is allowed, and no cookie is sent along (no Allow-Credentials): the external viewer
authenticates with its Bearer JWT, never with the Isengard session.
The same origin may read the timing of its requests (Timing-Allow-Origin): without it, Resource Timing hides how long a
cross-origin request took, and the viewer cannot measure the server it reads from.
"""

import functools
from collections.abc import Callable
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase

# A browser caches the answer to a preflight this long (Chromium caps it at 2 hours).
PREFLIGHT_MAX_AGE = 600

# The answer to a preflight, also given by nginx for the frames it sends (apps/external_viewer/nginx.py).
PREFLIGHT_HEADERS = {
    'Access-Control-Allow-Methods': 'GET, HEAD, POST, OPTIONS',
    # Accept, Content-Type: DICOMweb's media types (multipart/related; type="...") are not "simple" header values.
    'Access-Control-Allow-Headers': 'Authorization, Accept, Content-Type',
    'Access-Control-Max-Age': str(PREFLIGHT_MAX_AGE),
}


def viewer_origin() -> str:
    parts = urlsplit(settings.EXTERNAL_VIEWER['URL'])
    return f'{parts.scheme}://{parts.netloc}' if parts.scheme and parts.netloc else ''


def allow_viewer_origin(view_func: Callable) -> Callable:
    """Lets the external viewer read the answers of ``view_func`` (errors included), and answers its preflight (OPTIONS) itself."""

    @functools.wraps(view_func)
    async def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponseBase:
        if request.method == 'OPTIONS':
            response = HttpResponse(status=204)
            for header, value in PREFLIGHT_HEADERS.items():
                response[header] = value
        else:
            response = await view_func(request, *args, **kwargs)
        if origin := viewer_origin():
            response['Access-Control-Allow-Origin'] = origin
            response['Timing-Allow-Origin'] = origin
        return response

    return wrapper
