"""The external viewer's frames, sent by nginx straight from Orthanc's DICOMweb plugin once Django has said that the JWT may
read the series: the fast path of the album tokens' frames (apps.dicomweb.nginx), on /dicomweb/<album_id>/wado/.../frames/....

nginx asks Django (auth_request to ``external-viewer-frames-authorization``, behind the JWT) and keeps a yes for that JWT, album
and series (``wado.FRAMES_AUTHORIZATION_TTL``, never beyond the JWT's expiration): removing the user from the album reaches
the frames of a series already open within that delay, as for an album token. A refusal, an error, or another method than GET goes to
Django, which answers the usual way.

nginx also answers CORS itself: the headers of ``cors.allow_viewer_origin``, and the preflight a browser sends before each
frame URL (the Authorization header is not "simple"), which would otherwise bring every frame to Django.

Written into dicomweb_server.conf, after the album tokens' frames, by ``manage.py write_nginx_dicomweb_conf``. Empty unless both
settings.ORTHANC['NGINX_FRAMES'] and the external viewer are on.
"""

from django.urls import reverse

from apps.core.services.orthanc import _nginx_quote
from apps.dicomweb import nginx as dicomweb_nginx
from apps.external_viewer import launch
from apps.external_viewer.cors import PREFLIGHT_HEADERS, viewer_origin

# An album's ID (Album._generate_album_id): any other path goes to Django.
_ALBUM_ID = r'[A-Za-z0-9]{8}'


def enabled() -> bool:
    return dicomweb_nginx.enabled() and launch.enabled()


def server_conf() -> str:
    """Directives of the server block: the external viewer's frames location and the question nginx asks Django."""
    if not enabled():
        return ''
    # /dicomweb/$viewer_album/: the DICOMweb endpoints of the album the URL names.
    album_root = reverse('external-viewer-qido-studies', kwargs={'album_id': '$viewer_album'}).removesuffix('qido/studies')
    cors = _headers({'Access-Control-Allow-Origin': viewer_origin(), 'Timing-Allow-Origin': viewer_origin()})
    preflight = _headers({'Access-Control-Allow-Origin': viewer_origin(), 'Timing-Allow-Origin': viewer_origin(), **PREFLIGHT_HEADERS}, indent=8)
    headers = f"""    # The preflight a browser sends before each frame URL: answered here, as cors.allow_viewer_origin would.
    if ($request_method = OPTIONS) {{
{preflight}        return 204;
    }}
{cors}"""
    return dicomweb_nginx.frames_locations(
        prefix=album_root.replace('$viewer_album', f'(?<viewer_album>{_ALBUM_ID})') + 'wado/',
        authorization='/_viewer_frames_authz',
        authorization_path=f'{album_root}frames-authorization/studies/$dicomweb_study/series/$dicomweb_series',
        cache_key='$http_authorization|$viewer_album|$dicomweb_study|$dicomweb_series',
        headers=headers,
        # Not limit_except GET alone: nginx would switch a preflight to the limit_except block, which doesn't inherit the if
        # that answers it, and send it to Django.
        methods='GET OPTIONS',
    )


def _headers(values: dict[str, str], indent: int = 4) -> str:
    # Quoted as the URL of Orthanc: the origin comes from the EXTERNAL_VIEWER_URL setting.
    return ''.join(f'{" " * indent}add_header {name} {_nginx_quote(value)} always;\n' for name, value in values.items())
