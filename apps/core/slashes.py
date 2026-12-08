"""Redirects a path with repeated slashes (/health//, //albums/) to the same path with single slashes.

nginx passes the request URI on to Django as the client sent it (``proxy_pass`` without a URI), and Django's URL patterns never
match an empty segment: without this middleware, any ``//`` is a 404. CommonMiddleware then appends the missing trailing slash
(APPEND_SLASH), as for any other path.
"""

import re

from django.http import HttpRequest, HttpResponsePermanentRedirect
from django.utils.deprecation import MiddlewareMixin
from django.utils.encoding import escape_uri_path, iri_to_uri

_REPEATED_SLASHES = re.compile(r'/{2,}')


class MergeSlashesMiddleware(MiddlewareMixin):
    """301 to the path with single slashes; 308 for other methods than GET and HEAD, so that the client sends its body again.

    The merged path never starts with ``//``: the Location can't point to another host.
    """

    def process_request(self, request: HttpRequest) -> HttpResponsePermanentRedirect | None:
        if '//' not in request.path:
            return None
        url = escape_uri_path(_REPEATED_SLASHES.sub('/', request.path))
        if query := request.META.get('QUERY_STRING'):
            url += '?' + iri_to_uri(query)
        return HttpResponsePermanentRedirect(url, preserve_request=request.method not in ('GET', 'HEAD'))
