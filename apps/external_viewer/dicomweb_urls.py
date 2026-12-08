"""The DICOMweb endpoints of one album for the external viewer, mounted at /dicomweb/<album_id>/ (config/urls.py):

    qido/   searches     — the qidoRoot of the viewer's configuration
    wado/   retrievals   — its wadoRoot
    frames-authorization/studies/<study>/series/<series>   asked by nginx before it sends frames itself (not DICOMweb)

STOW-RS (``POST {root}/studies``, ``POST {root}/studies/{study}``) answers on both roots: DICOMweb has one base URL for
its three services, and the configuration has no stowRoot. It needs the dicomweb.write scope (apps.external_viewer.auth).

Each view is the one of apps.dicomweb, without its dicomweb_auth (``view.__wrapped__``) and behind the external viewer
JWT instead (apps.external_viewer.auth): the scope rules and the DICOMweb formats stay in apps.dicomweb.
"""

from collections.abc import Callable

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.urls import include, path, re_path
from django.views.decorators.csrf import csrf_exempt

from apps.dicomweb.api import qido, stow, wado
from apps.dicomweb.auth import dicomweb_auth
from apps.dicomweb.exceptions import dicomweb_400
from apps.dicomweb.urls import _FRAMES, _UID
from apps.external_viewer.auth import require_jwt_for_collection
from apps.external_viewer.cors import allow_viewer_origin

_STUDY = rf'studies/(?P<study_uid>{_UID})'
_SERIES = rf'{_STUDY}/series/(?P<series_uid>{_UID})'
_INSTANCE = rf'{_SERIES}/instances/(?P<instance_uid>{_UID})'
# Every wrapper dicomweb_auth returns runs this code: how a view decorated by dicomweb_auth, and by nothing else, is recognized.
_DICOMWEB_AUTH_WRAPPER = dicomweb_auth(lambda request: None).__code__


def _behind_jwt(view: Callable, write: bool = False) -> Callable:
    """``view``, a view of apps.dicomweb, behind the external viewer JWT instead of its dicomweb_auth."""
    if view.__code__ is not _DICOMWEB_AUTH_WRAPPER:
        raise ImproperlyConfigured(f'{view.__qualname__} must be decorated by dicomweb_auth only')
    return require_jwt_for_collection(view.__wrapped__, write=write)


def _endpoint(get: Callable | None = None, post: Callable | None = None) -> Callable:
    """One URL of the album: ``get`` (a read, also answering HEAD) and ``post`` (a STOW-RS write), views of apps.dicomweb."""
    views = {method: _behind_jwt(view, write=method == 'POST') for method, view in (('GET', get), ('POST', post)) if view}
    allowed = ', '.join([*(['GET', 'HEAD'] if get else []), *(['POST'] if post else []), 'OPTIONS'])

    async def dispatch(request: HttpRequest, album_id: str, **kwargs) -> HttpResponse:
        view = views.get('GET' if request.method == 'HEAD' else request.method)
        if view is None:
            response = dicomweb_400(f'Method not allowed. Allowed: {allowed}')
            response.status_code = 405
            response['Allow'] = allowed
            return response
        return await view(request, album_id, **kwargs)

    dispatch.allowed_methods = allowed
    # Authenticated by the Bearer JWT only, never by the session cookie: no CSRF to guard against.
    return csrf_exempt(allow_viewer_origin(dispatch))


qido_patterns = [
    re_path(rf'^{_SERIES}/instances$', _endpoint(get=qido.search_instances), name='external-viewer-qido-instances'),
    re_path(rf'^{_STUDY}/series$', _endpoint(get=qido.search_series), name='external-viewer-qido-series'),
    re_path(rf'^{_STUDY}$', _endpoint(post=stow.store_instances_in_study), name='external-viewer-qido-study'),
    re_path(r'^studies$', _endpoint(get=qido.search_studies, post=stow.store_instances), name='external-viewer-qido-studies'),
    re_path(r'^series$', _endpoint(get=qido.search_all_series), name='external-viewer-qido-all-series'),
]

wado_patterns = [
    re_path(rf'^{_INSTANCE}/frames/(?P<frames>{_FRAMES})$', _endpoint(get=wado.retrieve_frames), name='external-viewer-wado-frames'),
    re_path(rf'^{_INSTANCE}/rendered$', _endpoint(get=wado.retrieve_instance_rendered), name='external-viewer-wado-instance-rendered'),
    re_path(rf'^{_INSTANCE}/metadata$', _endpoint(get=wado.retrieve_instance_metadata), name='external-viewer-wado-instance-metadata'),
    re_path(rf'^{_INSTANCE}$', _endpoint(get=wado.retrieve_instance), name='external-viewer-wado-instance'),
    re_path(rf'^{_SERIES}/rendered$', _endpoint(get=wado.retrieve_series_rendered), name='external-viewer-wado-series-rendered'),
    re_path(rf'^{_SERIES}/metadata$', _endpoint(get=wado.retrieve_series_metadata), name='external-viewer-wado-series-metadata'),
    re_path(rf'^{_SERIES}$', _endpoint(get=wado.retrieve_series), name='external-viewer-wado-series'),
    re_path(rf'^{_STUDY}/rendered$', _endpoint(get=wado.retrieve_study_rendered), name='external-viewer-wado-study-rendered'),
    re_path(rf'^{_STUDY}/metadata$', _endpoint(get=wado.retrieve_study_metadata), name='external-viewer-wado-study-metadata'),
    re_path(rf'^{_STUDY}$', _endpoint(get=wado.retrieve_study, post=stow.store_instances_in_study), name='external-viewer-wado-study'),
    re_path(r'^studies$', _endpoint(post=stow.store_instances), name='external-viewer-wado-studies'),
]

urlpatterns = [
    path('qido/', include(qido_patterns)),
    path('wado/', include(wado_patterns)),
    # Not DICOMweb: nginx asks whether the JWT may read the frames of a series (apps/external_viewer/nginx.py).
    re_path(rf'^frames-authorization/{_SERIES}$', _endpoint(get=wado.authorize_frames), name='external-viewer-frames-authorization'),
]
