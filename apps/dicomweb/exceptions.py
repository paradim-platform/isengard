"""
DICOMweb-compliant error responses.

All responses use Content-Type: application/dicom+json as required by PS3.18 §6.1.5.
Error bodies follow the DICOM JSON encoding of the Failed SOP Sequence dataset.

Warning code 299 is used in the Warning header for 501 responses, as specified in
PS3.18 §6.7.1 — it signals that the service recognised the request but did not act on it.
"""

import json

from django.http import HttpResponse

from apps.core.services.orthanc import OrthancError

_DICOM_JSON_CONTENT_TYPE = 'application/dicom+json'


def _json_response(data: dict, status: int, extra_headers: dict[str, str] | None = None) -> HttpResponse:
    response = HttpResponse(
        content=json.dumps(data),
        content_type=_DICOM_JSON_CONTENT_TYPE,
        status=status,
    )
    if extra_headers:
        for key, value in extra_headers.items():
            response[key] = value
    return response


def dicomweb_401(reason: str = 'Authentication required') -> HttpResponse:
    """
    401 Unauthorized — missing or invalid Bearer token.
    Includes WWW-Authenticate header as required by RFC 6750.
    """
    return _json_response(
        data={'reason': reason},
        status=401,
        extra_headers={'WWW-Authenticate': 'Bearer realm="DICOMweb"'},
    )


def dicomweb_403(reason: str = 'Insufficient token permissions') -> HttpResponse:
    """
    403 Forbidden — token is valid but lacks the required permission
    (can_read for GET requests, or can_read_metadata on a metadata read; can_write for POST requests).
    """
    return _json_response(
        data={'reason': reason},
        status=403,
    )


def dicomweb_400(reason: str) -> HttpResponse:
    """
    400 Bad Request — malformed request: invalid Accept header, unknown query
    parameter, or incorrect Content-Type for STOW-RS.
    """
    return _json_response(
        data={'reason': reason},
        status=400,
    )


def dicomweb_404(reason: str = 'Resource not found in the requested album') -> HttpResponse:
    """
    404 Not Found — the requested study, series, or instance does not exist
    within the album scope of the presented token.
    """
    return _json_response(
        data={'reason': reason},
        status=404,
    )


def dicomweb_orthanc_error(error: OrthancError) -> HttpResponse:
    """
    Orthanc failure, mapped to its status: 503 when Orthanc is unavailable,
    404 when it does not know the resource, 502 when it rejected the request.
    The reason never carries Orthanc's URL nor its answer.
    """
    reasons = {
        503: 'The DICOM server is unavailable, please retry later',
        404: 'Resource not found on the DICOM server',
        502: 'The DICOM server could not process the request',
    }
    headers = {'Retry-After': '30'} if error.status_code == 503 else None
    return _json_response(
        data={'reason': reasons[error.status_code]},
        status=error.status_code,
        extra_headers=headers,
    )


def dicomweb_501() -> HttpResponse:
    """
    501 Not Implemented — the endpoint is recognised and the request is valid,
    but the functionality has not been implemented yet.

    The Warning header with code 299 is included per PS3.18 §6.7.1 to signal
    that the origin server processed the request but did not perform the action.
    """
    # DICOM JSON representation of a minimal failure dataset (PS3.18 §6.1.5).
    # Tag 00081197 = FailureReason, VR US, value 0x0110 = 272 (Processing failure).
    body = {
        '00081197': {'vr': 'US', 'Value': [272]},
        '00081198': {'vr': 'SQ', 'Value': []},
    }
    return _json_response(
        data=body,
        status=501,
        extra_headers={'Warning': '299 - "Service not yet implemented"'},
    )
