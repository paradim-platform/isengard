"""
DICOMweb URL routing — every endpoint.

Prefix: /api/dicomweb/  (set in config/urls.py)

DICOM UIDs contain only digits and dots (e.g. 1.2.840.10008.5.1.4.1.1.2).
The regex [0-9.]+ is used for all UID captures to avoid conflicts between
endpoint paths that share a common prefix (e.g. /studies/<uid> vs /studies/<uid>/rendered).

URLs shared between QIDO-RS (GET) and STOW-RS (POST):
  - /studies         → GET: search_studies   POST: store_instances
  - /studies/<uid>   → GET: retrieve_study   POST: store_instances_in_study

Method dispatch is handled inside each dispatcher view (studies_dispatcher,
study_dispatcher) rather than via separate URL patterns, because Django URL
routing is method-agnostic.

ORDERING IS CRITICAL: Django resolves patterns in declaration order.
More-specific paths (with additional path segments) must appear BEFORE less-specific ones.
Within the same specificity level, non-UID suffixes (/rendered, /metadata, etc.) must
appear before the bare UID pattern.

Declaration order:
  1.  /                                                         Capabilities
  1b. /openapi.json, /docs/                                     API reference (not DICOMweb)
  2.  /studies/<study>/<series>/<instance>/frames/<frames>      WADO-RS frames
  3.  /studies/<study>/<series>/<instance>/rendered             WADO-RS instance rendered
  4.  /studies/<study>/<series>/<instance>/metadata             WADO-RS instance metadata
  5.  /studies/<study>/<series>/<instance>                      WADO-RS instance
  6.  /studies/<study>/<series>/instances                       QIDO-RS instances
  7.  /studies/<study>/<series>/rendered                        WADO-RS series rendered
  8.  /studies/<study>/<series>/metadata                        WADO-RS series metadata
  9.  /studies/<study>/<series>                                 WADO-RS series
  10. /studies/<study>/series                                   QIDO-RS series
  11. /studies/<study>/rendered                                 WADO-RS study rendered
  12. /studies/<study>/metadata                                 WADO-RS study metadata
  13. /studies/<study>         GET → WADO retrieve  POST → STOW store-in-study
  14. /studies                 GET → QIDO search    POST → STOW store
  15. /series                                                   QIDO-RS series of every study
"""

from django.http import HttpRequest, HttpResponse
from django.urls import re_path
from django.views.decorators.csrf import csrf_exempt

from apps.dicomweb.api.capabilities import capabilities
from apps.dicomweb.api.openapi import docs, openapi_json
from apps.dicomweb.api.qido import search_all_series, search_instances, search_series, search_studies
from apps.dicomweb.api.stow import store_instances, store_instances_in_study
from apps.dicomweb.api.wado import (
    authorize_frames,
    retrieve_frames,
    retrieve_instance,
    retrieve_instance_metadata,
    retrieve_instance_rendered,
    retrieve_series,
    retrieve_series_metadata,
    retrieve_series_rendered,
    retrieve_study,
    retrieve_study_metadata,
    retrieve_study_rendered,
)
from apps.dicomweb.exceptions import dicomweb_400

# DICOM UID segment: digits and dots only.
_UID = r'[0-9.]+'
# Frames segment: comma-separated positive integers (e.g. "1", "1,2,3").
_FRAMES = r'[0-9,]+'


def _method_not_allowed(allowed: str) -> HttpResponse:
    response = dicomweb_400(f'Method not allowed. Allowed: {allowed}')
    response.status_code = 405
    response['Allow'] = allowed
    return response


@csrf_exempt
async def studies_dispatcher(request: HttpRequest) -> HttpResponse:
    """
    Dispatch GET → QIDO-RS search_studies, POST → STOW-RS store_instances.
    Both services share the /studies URL (PS3.18 §10.5 and §10.6).
    """
    if request.method == 'GET':
        return await search_studies(request)
    if request.method == 'POST':
        return await store_instances(request)
    return _method_not_allowed('GET, POST')


@csrf_exempt
async def study_dispatcher(request: HttpRequest, study_uid: str) -> HttpResponse:
    """
    Dispatch GET → WADO-RS retrieve_study, POST → STOW-RS store_instances_in_study.
    Both services share the /studies/<study_uid> URL (PS3.18 §10.4 and §10.5).
    """
    if request.method == 'GET':
        return await retrieve_study(request, study_uid)
    if request.method == 'POST':
        return await store_instances_in_study(request, study_uid)
    return _method_not_allowed('GET, POST')


urlpatterns = [
    # 1. Capabilities — no auth required.
    re_path(r'^$', capabilities, name='dicomweb-capabilities'),
    # 1b. Not DICOMweb: the OpenAPI document of these endpoints and its Swagger UI page — no auth required.
    re_path(r'^openapi\.json$', openapi_json, name='dicomweb-openapi'),
    re_path(r'^docs/$', docs, name='dicomweb-docs'),
    # 2. WADO-RS — frames (deepest instance-level path, must come first).
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/instances/(?P<instance_uid>{_UID})/frames/(?P<frames>{_FRAMES})$',
        retrieve_frames,
        name='wado-instance-frames',
    ),
    # 2b. Not DICOMweb: nginx asks whether a token may read the frames of a series (apps/dicomweb/nginx.py).
    re_path(
        rf'^frames-authorization/studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})$',
        authorize_frames,
        name='dicomweb-frames-authorization',
    ),
    # 3. WADO-RS — instance rendered.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/instances/(?P<instance_uid>{_UID})/rendered$',
        retrieve_instance_rendered,
        name='wado-instance-rendered',
    ),
    # 4. WADO-RS — instance metadata.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/instances/(?P<instance_uid>{_UID})/metadata$',
        retrieve_instance_metadata,
        name='wado-instance-metadata',
    ),
    # 5. WADO-RS — retrieve single instance.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/instances/(?P<instance_uid>{_UID})$',
        retrieve_instance,
        name='wado-instance',
    ),
    # 6. QIDO-RS — search instances in a series.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/instances$',
        search_instances,
        name='qido-instances',
    ),
    # 7. WADO-RS — series rendered.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/rendered$',
        retrieve_series_rendered,
        name='wado-series-rendered',
    ),
    # 8. WADO-RS — series metadata.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})/metadata$',
        retrieve_series_metadata,
        name='wado-series-metadata',
    ),
    # 9. WADO-RS — retrieve entire series.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series/(?P<series_uid>{_UID})$',
        retrieve_series,
        name='wado-series',
    ),
    # 10. QIDO-RS — search series in a study.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/series$',
        search_series,
        name='qido-series',
    ),
    # 11. WADO-RS — study rendered.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/rendered$',
        retrieve_study_rendered,
        name='wado-study-rendered',
    ),
    # 12. WADO-RS — study metadata.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})/metadata$',
        retrieve_study_metadata,
        name='wado-study-metadata',
    ),
    # 13. GET → WADO retrieve study  /  POST → STOW store in study.
    re_path(
        rf'^studies/(?P<study_uid>{_UID})$',
        study_dispatcher,
        name='dicomweb-study',
    ),
    # 14. GET → QIDO search studies  /  POST → STOW store.
    re_path(r'^studies$', studies_dispatcher, name='dicomweb-studies'),
    # 15. QIDO-RS — search series across the studies of the scope.
    re_path(r'^series$', search_all_series, name='qido-all-series'),
]
