"""Two headers on every HTML answer, next to the Content-Security-Policy (apps.core.csp) and those of Django's SecurityMiddleware.

``Permissions-Policy`` (settings.PERMISSIONS_POLICY) turns off the browser features no page of Isengard uses (camera, microphone,
geolocation, sensors, payment, USB, MIDI), for the page and for anything it would embed: a script injected into a page can't ask
for them either.

``Cache-Control: private, no-store``: the pages show patients, studies and tokens. Without it a browser may keep them on its disk
and show them again, from the Back button or its cache, to whoever uses the computer after the session has ended. A view that
sets its own Cache-Control keeps it (the thumbnails, the sign-in pages). Static files are not HTML: they stay cached for good
(docker/nginx.conf).

The JSON and DICOM answers of the APIs are left alone: they are not pages, and their clients decide what they keep.
"""

from django.conf import settings
from django.http import HttpRequest, HttpResponseBase
from django.utils.deprecation import MiddlewareMixin

PAGE_CACHE_CONTROL = 'private, no-store'


class PageHeadersMiddleware(MiddlewareMixin):
    """Permissions-Policy and Cache-Control: no-store on every HTML answer, redirects and error pages included."""

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        if not response.get('Content-Type', '').startswith('text/html'):
            return response
        response.headers.setdefault('Permissions-Policy', settings.PERMISSIONS_POLICY)
        response.headers.setdefault('Cache-Control', PAGE_CACHE_CONTROL)
        return response
