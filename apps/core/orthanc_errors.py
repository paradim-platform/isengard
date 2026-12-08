"""Turns an Orthanc failure raised by a web view into a clean error response, instead of a 500.

DICOMweb views answer their own DICOM-JSON errors (apps.dicomweb.auth), before this middleware sees anything.
"""

import logging

from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.utils.deprecation import MiddlewareMixin
from django.utils.translation import gettext_lazy as _

from apps.core.services.orthanc import OrthancError

logger = logging.getLogger(__name__)

_MESSAGES = {
    503: _('The DICOM server is temporarily unavailable. Please try again in a few moments.'),
    404: _('This resource no longer exists on the DICOM server.'),
    502: _('The DICOM server could not process the request.'),
}


class OrthancErrorMiddleware(MiddlewareMixin):
    """503 when Orthanc is unavailable, 404 when it does not know the resource, 502 when it rejected the request.

    The body follows the caller: a short fragment for an HTMX request, the error page otherwise.
    Neither Orthanc's URL nor its answer is ever shown.
    """

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if not isinstance(exception, OrthancError):
            return None
        logger.warning('%s %s: %s', request.method, request.path, exception)
        status, message = exception.status_code, _MESSAGES[exception.status_code]
        headers = {'Retry-After': '30'} if status == 503 else None
        if request.headers.get('HX-Request'):
            return HttpResponse(f'<div class="bg-red-500/20 border border-red-500 rounded-lg p-3">❌ {message}</div>', status=status, headers=headers)
        return TemplateResponse(request, 'orthanc_error.html', {'status': status, 'message': message}, status=status, headers=headers).render()
