"""
DICOMweb request validation utilities.

Covers:
  - Accept header negotiation for QIDO-RS, WADO-RS (binary / metadata / rendered)
  - Content-Type validation for STOW-RS
  - Query parameter allowlist for QIDO-RS (PS3.18 §10.6.1)
  - Token-scoped ownership checks for Study and Series UIDs (its album, narrowed to its study if it has one)

All validation functions return either None (valid) or an HttpResponse error
(dicomweb_400 / dicomweb_404), so views can do:

    if err := validate_qido_accept(request):
        return err
"""

from __future__ import annotations

import re

from django.http import HttpRequest, HttpResponse

from apps.albums.models import Token
from apps.core.models import Series, Study
from apps.dicomweb.exceptions import dicomweb_400, dicomweb_404

# ---------------------------------------------------------------------------
# Accept header constants
# ---------------------------------------------------------------------------

# DICOM JSON media type (PS3.18 §6.1.5 and Annex F).
_DICOM_JSON = 'application/dicom+json'
# Wildcard — servers must respond with their preferred representation.
_WILDCARD = '*/*'
# Multipart DICOM binary (WADO-RS retrieve payloads).
_MULTIPART_DICOM = 'multipart/related'
# Rendered image types supported by WADO-RS (PS3.18 §10.4.1.1.4).
_RENDERED_IMAGE_TYPES = {
    'image/jpeg',
    'image/gif',
    'image/png',
    'image/jp2',
    'video/mpeg',
    'video/mp4',
    'video/H265',
    'text/html',
    'text/plain',
    'text/xml',
    'text/rtf',
    'application/pdf',
    _WILDCARD,
}

# ---------------------------------------------------------------------------
# QIDO-RS allowed query parameters (PS3.18 §10.6.1.1)
# ---------------------------------------------------------------------------

# Fixed QIDO parameters: any other parameter is a filter on a DICOM attribute.
QIDO_FIXED_PARAMS = {'includefield', 'fuzzymatching', 'limit', 'offset'}

# DICOM attribute ID patterns: 8-hex-digit tags (e.g. "00100020") or keyword names.
# We accept any non-empty string that is either:
#   - exactly 8 hex characters (tag group+element), or
#   - a CamelCase/lowercase DICOM keyword (unrestricted — the server will reject
#     unknown attributes when actually querying; 400 is only for structurally wrong params).
# In this stub phase we only reject params that are clearly not in the fixed set AND
# don't look like a DICOM tag or keyword.  Overly strict rejection would break clients
# that send valid attribute IDs we haven't enumerated.
# Strategy: allow everything that matches fixed params OR looks like an attribute ID.
# Anything else is rejected.

_DICOM_TAG_RE = re.compile(r'^[0-9A-Fa-f]{8}$')
_DICOM_KEYWORD_RE = re.compile(r'^[A-Za-z][A-Za-z0-9]+$')


def _is_valid_qido_param(name: str) -> bool:
    """Return True if ``name`` is a known QIDO parameter or a valid DICOM attribute ID."""
    if name in QIDO_FIXED_PARAMS:
        return True
    if _DICOM_TAG_RE.match(name):
        return True
    return bool(_DICOM_KEYWORD_RE.match(name))


# ---------------------------------------------------------------------------
# Accept header parsing helper
# ---------------------------------------------------------------------------


def _accepted_media_types(request: HttpRequest) -> list[str]:
    """
    Return a list of media type strings from the Accept header, stripped of
    quality factors and parameters (q=, charset=, etc.).
    """
    accept_header = request.META.get('HTTP_ACCEPT', _WILDCARD)
    types = []
    for part in accept_header.split(','):
        # Each part may be "type/subtype; q=0.9; param=value"
        media_type = part.split(';')[0].strip().lower()
        if media_type:
            types.append(media_type)
    return types or [_WILDCARD]


# ---------------------------------------------------------------------------
# Accept validation — QIDO-RS
# ---------------------------------------------------------------------------


def validate_qido_accept(request: HttpRequest) -> HttpResponse | None:
    """
    QIDO-RS responses are encoded as application/dicom+json (PS3.18 §10.6.1).
    Accept must contain application/dicom+json, application/json, or *.
    Returns a 400 response if the Accept header is unacceptable, else None.
    """
    accepted = _accepted_media_types(request)
    acceptable = {_DICOM_JSON, 'application/json', _WILDCARD}
    if not any(t in acceptable for t in accepted):
        return dicomweb_400(
            f'Unacceptable Accept header for QIDO-RS. Accepted values: application/dicom+json, application/json, */*. Got: {request.META.get("HTTP_ACCEPT", "(none)")}'
        )
    return None


# ---------------------------------------------------------------------------
# Accept validation — WADO-RS binary (multipart/related)
# ---------------------------------------------------------------------------


def validate_wado_binary_accept(request: HttpRequest) -> HttpResponse | None:
    """
    WADO-RS binary retrieve responses are multipart/related; type="application/dicom"
    (PS3.18 §10.4.1).
    Accept must include multipart/related or *.
    Returns a 400 response if the Accept header is unacceptable, else None.
    """
    accepted = _accepted_media_types(request)
    # Clients may also send "*/*" meaning they'll accept any representation.
    if _WILDCARD in accepted or any(t.startswith(_MULTIPART_DICOM) for t in accepted):
        return None
    return dicomweb_400(
        f'Unacceptable Accept header for WADO-RS binary retrieve. Expected: multipart/related; type="application/dicom" or */*. Got: {request.META.get("HTTP_ACCEPT", "(none)")}'
    )


# ---------------------------------------------------------------------------
# Accept validation — WADO-RS metadata (JSON)
# ---------------------------------------------------------------------------


def validate_wado_metadata_accept(request: HttpRequest) -> HttpResponse | None:
    """
    WADO-RS metadata responses are application/dicom+json (PS3.18 §10.4.1).
    Accept must contain application/dicom+json or *.
    Returns a 400 response if the Accept header is unacceptable, else None.
    """
    accepted = _accepted_media_types(request)
    if _WILDCARD in accepted or _DICOM_JSON in accepted:
        return None
    return dicomweb_400(f'Unacceptable Accept header for WADO-RS metadata. Expected: application/dicom+json or */*. Got: {request.META.get("HTTP_ACCEPT", "(none)")}')


# ---------------------------------------------------------------------------
# Accept validation — WADO-RS rendered
# ---------------------------------------------------------------------------


def validate_wado_rendered_accept(request: HttpRequest) -> HttpResponse | None:
    """
    WADO-RS rendered endpoints accept image and text media types (PS3.18 §10.4.1.1.4).
    Returns a 400 response if the Accept header contains no acceptable type, else None.
    """
    accepted = _accepted_media_types(request)
    if any(t in _RENDERED_IMAGE_TYPES or t.startswith('image/') or t.startswith('video/') or t.startswith('text/') for t in accepted):
        return None
    return dicomweb_400(f'Unacceptable Accept header for WADO-RS rendered. Expected an image, video, or text media type, or */*. Got: {request.META.get("HTTP_ACCEPT", "(none)")}')


# ---------------------------------------------------------------------------
# Content-Type validation — STOW-RS
# ---------------------------------------------------------------------------


# A body that is one DICOM instance (PS3.10 file), outside multipart/related.
STOW_SINGLE_INSTANCE = 'application/dicom'


def stow_media_type(request: HttpRequest) -> str:
    """The media type of the STOW-RS request's Content-Type, lowercased and without its parameters (type=, boundary=)."""
    return request.META.get('CONTENT_TYPE', '').split(';')[0].strip().lower()


def validate_stow_content_type(request: HttpRequest) -> HttpResponse | None:
    """
    STOW-RS requests use multipart/related; type="application/dicom" (PS3.18 §10.5.1),
    or, an Isengard extension so that a plain HTTP POST does, application/dicom with one instance as the body.
    Returns a 400 response if the Content-Type is incorrect, else None.
    """
    content_type = request.META.get('CONTENT_TYPE', '')
    media_type = stow_media_type(request)
    if media_type == STOW_SINGLE_INSTANCE or (media_type == _MULTIPART_DICOM and 'application/dicom' in content_type.lower()):
        return None
    return dicomweb_400(f'Invalid Content-Type for STOW-RS. Expected: multipart/related; type="application/dicom", or application/dicom. Got: {content_type or "(none)"}')


# ---------------------------------------------------------------------------
# QIDO-RS query parameter validation
# ---------------------------------------------------------------------------


def validate_qido_params(request: HttpRequest) -> HttpResponse | None:
    """
    Validate that all query parameters in a QIDO-RS request are either:
      - Known fixed QIDO params (includefield, fuzzymatching, limit, offset), or
      - Valid DICOM attribute IDs (8-hex tag or keyword name).

    Returns a 400 response listing invalid parameters, or None if all are valid.
    """
    invalid = [name for name in request.GET if not _is_valid_qido_param(name)]
    if invalid:
        return dicomweb_400(
            f'Unknown QIDO-RS query parameter(s): {", ".join(sorted(invalid))}. '
            f'Allowed fixed params: {", ".join(sorted(QIDO_FIXED_PARAMS))}. '
            f'Additional params must be valid DICOM attribute IDs (8-hex tag or keyword).'
        )
    return None


# ---------------------------------------------------------------------------
# Token-scoped ownership checks
# ---------------------------------------------------------------------------


async def validate_study_in_scope(study_uid: str, token: Token, *, write: bool = False) -> HttpResponse | None:
    """
    Verify that a Study with the given DICOM StudyInstanceUID exists in the DB
    and that at least one of its Series is within the token's scope: shown by
    its album (its own series, or inherited from a parent album) and, for a
    study-scoped token, part of that study.

    Returns a 404 response if not found, else None.
    """
    try:
        study = await Study.objects.aget(uid=study_uid)
    except Study.DoesNotExist:
        return dicomweb_404(f"Study '{study_uid}' not found")

    # A study is considered "in" an album when at least one of its series is
    # in the token's scope (held by the album, or by an ancestor it inherits from; see Token.scoped_series for ``write``).
    scope = await token.scoped_series(write=write)
    linked = await scope.filter(study=study).aexists()
    if not linked:
        return dicomweb_404(f"Study '{study_uid}' is not part of the token's scope")
    return None


async def validate_series_in_scope(series_uid: str, study_uid: str, token: Token) -> HttpResponse | None:
    """
    Verify that a Series with the given DICOM SeriesInstanceUID belongs to the
    given study and is within the token's scope (see validate_study_in_scope).

    Returns a 404 response if not found or out of scope, else None.
    """
    try:
        series = await Series.objects.select_related('study').aget(uid=series_uid)
    except Series.DoesNotExist:
        return dicomweb_404(f"Series '{series_uid}' not found")

    if series.study.uid != study_uid:
        return dicomweb_404(f"Series '{series_uid}' does not belong to study '{study_uid}'")

    scope = await token.scoped_series()
    linked = await scope.filter(uid=series_uid).aexists()
    if not linked:
        return dicomweb_404(f"Series '{series_uid}' is not part of the token's scope")
    return None
