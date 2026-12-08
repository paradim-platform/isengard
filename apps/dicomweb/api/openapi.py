"""
DICOMweb API reference — an OpenAPI document of the endpoints, and a Swagger UI page to browse it.

GET /api/dicomweb/openapi.json
GET /api/dicomweb/docs/

Both are public, like the capabilities endpoint: they describe the API, they never read an album. The DICOMweb views are
plain Django views, not django-ninja ones, so the document is written by hand here: keep it in step with urls.py.
The page is rendered by django-ninja's Swagger template, the same one as the REST API docs (/api/v1/docs/).
"""

import json

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from ninja.openapi.docs import Swagger, render_template

TITLE = 'Isengard DICOMweb API'

_UID_PATTERN = r'^[0-9.]+$'

_ERRORS = {
    '400': 'Invalid Accept or Content-Type header, or unknown query parameter.',
    '401': 'Token missing, malformed, unknown, expired or revoked.',
    '403': (
        'The token lacks `can_read` (GET; `can_read` or `can_read_metadata` for QIDO-RS and the `.../metadata` resources) '
        'or `can_write` (POST), or its creator no longer holds that right on the album.'
    ),
    '404': "Study, series or instance not found in the token's album.",
    '502': 'Orthanc rejected or failed the request.',
    '503': 'Orthanc is unreachable or too slow (`Retry-After: 30`).',
}

_ERROR_BODY = {'application/dicom+json': {'schema': {'type': 'object', 'properties': {'reason': {'type': 'string'}}}}}

_DICOM_JSON_ARRAY = {'type': 'array', 'items': {'type': 'object', 'description': 'DICOM JSON dataset (PS3.18 §F.2), keyed by 8-hex-digit tags.'}}

_MULTIPART_DICOM = {'multipart/related; type="application/dicom"': {'schema': {'type': 'string', 'format': 'binary'}}}

_RENDERED_MEDIA = {media_type: {'schema': {'type': 'string', 'format': 'binary'}} for media_type in ('image/jpeg', 'image/png')}


def _uid(name: str, description: str) -> dict:
    return {'name': name, 'in': 'path', 'required': True, 'description': description, 'schema': {'type': 'string', 'pattern': _UID_PATTERN}}


_STUDY = _uid('study', 'StudyInstanceUID (0020,000D).')
_SERIES = _uid('series', 'SeriesInstanceUID (0020,000E).')
_INSTANCE = _uid('instance', 'SOPInstanceUID (0008,0018).')
_FRAMES = {
    'name': 'frames',
    'in': 'path',
    'required': True,
    'description': 'Comma-separated, 1-based frame numbers, e.g. `1,2,3`.',
    'schema': {'type': 'string', 'pattern': r'^[0-9,]+$'},
}

_QIDO_PARAMETERS = [
    {
        'name': 'filters',
        'in': 'query',
        'required': False,
        'description': 'Matching attributes, by DICOM keyword or 8-hex-digit tag, e.g. `PatientID=123` or `00100020=123`. `*` and `?` are wildcards.',
        'schema': {'type': 'object', 'additionalProperties': {'type': 'string'}},
        'style': 'form',
        'explode': True,
    },
    {'name': 'includefield', 'in': 'query', 'required': False, 'description': 'Comma-separated attributes to add to each result.', 'schema': {'type': 'string'}},
    {'name': 'fuzzymatching', 'in': 'query', 'required': False, 'description': 'Fuzzy matching of person names.', 'schema': {'type': 'boolean'}},
    {'name': 'limit', 'in': 'query', 'required': False, 'description': 'Maximum number of results.', 'schema': {'type': 'integer', 'minimum': 0}},
    {'name': 'offset', 'in': 'query', 'required': False, 'description': 'Number of results to skip.', 'schema': {'type': 'integer', 'minimum': 0}},
]

_RENDERED_PARAMETERS = [
    {'name': 'quality', 'in': 'query', 'required': False, 'description': 'Lossy quality factor.', 'schema': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
    {'name': 'viewport', 'in': 'query', 'required': False, 'description': 'Output size, `vw,vh`.', 'schema': {'type': 'string'}},
    {'name': 'window', 'in': 'query', 'required': False, 'description': 'Windowing, `center,width[,shape]` (shape is ignored).', 'schema': {'type': 'string'}},
]


def _operation(tag: str, summary: str, description: str, responses: dict, errors: tuple[str, ...], parameters: list | None = None, **extra) -> dict:
    operation = {'tags': [tag], 'summary': summary, 'description': description, 'responses': dict(responses)}
    for code in errors:
        operation['responses'][code] = {'description': _ERRORS[code], 'content': _ERROR_BODY}
    if parameters:
        operation['parameters'] = parameters
    operation.update(extra)
    return operation


def _qido(summary: str, description: str, errors: tuple[str, ...] = ('400', '401', '403', '404', '502', '503')) -> dict:
    responses = {
        '200': {'description': 'Matching datasets.', 'content': {'application/dicom+json': {'schema': _DICOM_JSON_ARRAY}}},
        '204': {'description': 'No match.'},
    }
    return _operation('QIDO-RS', summary, description, responses, errors, _QIDO_PARAMETERS)


def _wado_binary(summary: str) -> dict:
    responses = {'200': {'description': 'One part per DICOM instance (PS3.10 file).', 'content': _MULTIPART_DICOM}}
    return _operation('WADO-RS', summary, 'Accept: `multipart/related; type="application/dicom"` or `*/*`.', responses, ('400', '401', '403', '404', '502', '503'))


def _wado_metadata(summary: str) -> dict:
    responses = {'200': {'description': 'DICOM JSON metadata, without bulk data.', 'content': {'application/dicom+json': {'schema': _DICOM_JSON_ARRAY}}}}
    return _operation('WADO-RS', summary, 'Accept: `application/dicom+json` or `*/*`.', responses, ('400', '401', '403', '404', '502', '503'))


def _wado_rendered(summary: str) -> dict:
    responses = {'200': {'description': 'Rendered image: PNG when asked for, JPEG otherwise.', 'content': _RENDERED_MEDIA}}
    return _operation(
        'WADO-RS',
        summary,
        'Accept: an image media type or `*/*`. JPEG unless `image/png` is asked for.',
        responses,
        ('400', '401', '403', '404', '502', '503'),
        _RENDERED_PARAMETERS,
    )


def _stow(summary: str, description: str, errors: tuple[str, ...]) -> dict:
    store_response = {'application/dicom+json': {'schema': {'type': 'object', 'description': 'Store Response (PS3.18 §10.5.3): 00081199 stored, 00081198 failed instances.'}}}
    responses = {
        '200': {'description': 'Every instance was stored.', 'content': store_response},
        '202': {'description': 'Some instances were stored, the others are listed in the Failed SOP Sequence (00081198).', 'content': store_response},
        '409': {'description': 'No instance was stored.', 'content': store_response},
    }
    request_body = {
        'required': True,
        'description': 'A multipart body, one DICOM instance (PS3.10 file) per part. Or, with `application/dicom` (outside PS3.18), one DICOM instance as the body.',
        'content': {
            'multipart/related; type="application/dicom"': {'schema': {'type': 'string', 'format': 'binary'}},
            'application/dicom': {'schema': {'type': 'string', 'format': 'binary'}},
        },
    }
    return _operation('STOW-RS', summary, description, responses, errors, requestBody=request_body)


def openapi_schema() -> dict:
    """The OpenAPI 3.1 document of the DICOMweb endpoints. The internal frames-authorization endpoint of nginx is left out."""
    return {
        'openapi': '3.1.0',
        'info': {
            'title': TITLE,
            'version': '1.0.0',
            'description': (
                'DICOMweb services (DICOM PS3.18) of the series of one album.\n\n'
                'Authenticate with `Authorization: Bearer <token>`, using a DICOMweb token created from the album page. '
                'A token sees its album only: for reads, its series and, for a token of a sub-album that reads its parent albums, theirs; '
                'STOW-RS stores into the album itself, in a new study or one the album shows. '
                'A token restricted to a study only sees that study. GET requests need `can_read`, POST requests `can_write`. '
                'A token with metadata read access (`can_read_metadata`) only reads QIDO-RS and the three WADO-RS `.../metadata` '
                'resources, never pixel data: its other GET requests answer 403.\n\n'
                'Errors have a DICOM JSON body `{"reason": "..."}`.'
            ),
        },
        'servers': [{'url': reverse('dicomweb-capabilities').rstrip('/')}],
        'components': {'securitySchemes': {'DicomwebToken': {'type': 'http', 'scheme': 'bearer', 'description': 'DICOMweb token of an album.'}}},
        'security': [{'DicomwebToken': []}],
        'tags': [
            {'name': 'Capabilities', 'description': 'Service discovery.'},
            {'name': 'QIDO-RS', 'description': 'Search for studies, series and instances (PS3.18 §10.6).'},
            {'name': 'WADO-RS', 'description': 'Retrieve instances, metadata, frames and rendered images (PS3.18 §10.4).'},
            {'name': 'STOW-RS', 'description': 'Store instances into the album (PS3.18 §10.5).'},
        ],
        'paths': {
            '/': {
                'get': {
                    'tags': ['Capabilities'],
                    'summary': 'List the DICOMweb services',
                    'description': 'No token needed.',
                    'security': [],
                    'responses': {'200': {'description': 'The services and their URLs.', 'content': {'application/json': {'schema': {'type': 'object'}}}}},
                }
            },
            '/studies': {
                'get': _qido('Search for studies', 'Studies with at least one series in the scope of the token.', ('400', '401', '403', '502', '503')),
                'post': _stow('Store instances', 'Stores the instances in Orthanc and adds their series to the album of the token.', ('400', '401', '403', '502', '503')),
            },
            '/studies/{study}': {
                'parameters': [_STUDY],
                'get': _wado_binary('Retrieve a study'),
                'post': _stow(
                    'Store instances in a study',
                    'Like `POST /studies`, but the study must already be in the album: instances of another study are rejected.',
                    ('400', '401', '403', '404', '502', '503'),
                ),
            },
            '/studies/{study}/metadata': {'parameters': [_STUDY], 'get': _wado_metadata('Retrieve the metadata of a study')},
            '/studies/{study}/rendered': {'parameters': [_STUDY], 'get': _wado_rendered('Retrieve a rendered study')},
            '/studies/{study}/series': {'parameters': [_STUDY], 'get': _qido('Search for the series of a study', 'Series of the study in the scope of the token.')},
            '/series': {
                'get': _qido(
                    'Search for series',
                    'Every series in the scope of the token, across its studies, each with its `StudyInstanceUID` (e.g. `?Modality=SEG`).',
                    ('400', '401', '403', '502', '503'),
                )
            },
            '/studies/{study}/series/{series}': {'parameters': [_STUDY, _SERIES], 'get': _wado_binary('Retrieve a series')},
            '/studies/{study}/series/{series}/metadata': {'parameters': [_STUDY, _SERIES], 'get': _wado_metadata('Retrieve the metadata of a series')},
            '/studies/{study}/series/{series}/rendered': {'parameters': [_STUDY, _SERIES], 'get': _wado_rendered('Retrieve a rendered series')},
            '/studies/{study}/series/{series}/instances': {
                'parameters': [_STUDY, _SERIES],
                'get': _qido('Search for the instances of a series', 'Instances of the series, when it is in the scope of the token.'),
            },
            '/studies/{study}/series/{series}/instances/{instance}': {'parameters': [_STUDY, _SERIES, _INSTANCE], 'get': _wado_binary('Retrieve an instance')},
            '/studies/{study}/series/{series}/instances/{instance}/metadata': {
                'parameters': [_STUDY, _SERIES, _INSTANCE],
                'get': _wado_metadata('Retrieve the metadata of an instance'),
            },
            '/studies/{study}/series/{series}/instances/{instance}/rendered': {
                'parameters': [_STUDY, _SERIES, _INSTANCE],
                'get': _wado_rendered('Retrieve a rendered instance'),
            },
            '/studies/{study}/series/{series}/instances/{instance}/frames/{frames}': {
                'parameters': [_STUDY, _SERIES, _INSTANCE, _FRAMES],
                'get': _operation(
                    'WADO-RS',
                    'Retrieve frames of an instance',
                    'Accept: `multipart/related; type="application/octet-stream"`, with or without `transfer-syntax`. One part per frame, in the '
                    'order asked for. With `transfer-syntax=*` (or the stored one), frames go as Orthanc stores them, each part labelled with '
                    'its media type and transfer syntax (e.g. `image/jpeg; transfer-syntax=1.2.840.10008.1.2.4.70`); otherwise, uncompressed '
                    '(Explicit VR Little Endian, `transfer-syntax=1.2.840.10008.1.2.1`), transcoded by Orthanc when needed.',
                    {
                        '200': {
                            'description': 'Pixel data of each frame, in the negotiated transfer syntax.',
                            'content': {'multipart/related; type="application/octet-stream"': {'schema': {'type': 'string', 'format': 'binary'}}},
                        }
                    },
                    ('400', '401', '403', '404', '502', '503'),
                ),
            },
        },
    }


async def openapi_json(request: HttpRequest) -> JsonResponse:
    """The OpenAPI document of the DICOMweb API."""
    return JsonResponse(openapi_schema())


async def docs(request: HttpRequest) -> HttpResponse:
    """Swagger UI page of the DICOMweb API, rendered like the REST API docs."""
    settings = {**Swagger.default_settings, 'url': reverse('dicomweb-openapi')}
    context = {'swagger_settings': json.dumps(settings, indent=1), 'api': {'title': TITLE}, 'add_csrf': False}
    return render_template(request, Swagger.template, Swagger.template_cdn, context)
