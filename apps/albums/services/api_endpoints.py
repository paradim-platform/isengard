"""The absolute URLs of the two APIs a token opens, as the token pages and the token dialogs show them to be copied into a client.

Built from the request (``build_absolute_uri``): the scheme and host the user reached Isengard with, behind its proxy.
"""

from django.http import HttpRequest
from django.urls import reverse

# The URL namespace django-ninja gives the REST API v1 (``apps.api.ninja.api.urls_namespace``, from its version). Written here
# rather than imported: apps.api imports the albums services, the reverse would be a circular import. A test keeps both equal.
REST_API_NAMESPACE = 'api-1.0.0'


def rest_api_url(request: HttpRequest) -> str:
    """The root of the REST API v1, read with a personal token (``https://<host>/api/v1/``)."""
    return request.build_absolute_uri(reverse(f'{REST_API_NAMESPACE}:api-root'))


def rest_api_docs_path() -> str:
    """The interactive reference of the REST API (Swagger UI), as a link of the page."""
    return reverse(f'{REST_API_NAMESPACE}:openapi-view')


def dicomweb_url(request: HttpRequest) -> str:
    """The root of the DICOMweb API, read with an album token (``https://<host>/api/dicomweb/``): what a DICOMweb client is given."""
    return request.build_absolute_uri(reverse('dicomweb-capabilities'))
