"""DICOMweb frames, sent by nginx straight from Orthanc's DICOMweb plugin once Django has said that the token may read the series.

A viewer asks for every frame of a series, one request each. With ``settings.ORTHANC['NGINX_FRAMES']`` on, nginx asks Django
whether the token may read the series (auth_request to ``wado.authorize_frames``), keeps a yes for that token and series
(``wado.FRAMES_AUTHORIZATION_TTL``, in memory: the key holds the token) and fetches the frames from Orthanc itself. Django
only sees the first frame of a series, then one every few minutes. A refusal, an error of Django or Orthanc, or another method
than GET goes to Django, which answers the request the usual way (``wado.retrieve_frames``).

The directives are written at start-up by ``manage.py write_nginx_dicomweb_conf`` (docker/entrypoint.sh), into the two files
docker/nginx.conf includes. With the switch off, both are empty: every frame goes to Django.
"""

import logging

from django.conf import settings
from django.urls import reverse

from apps.core.services import orthanc

logger = logging.getLogger(__name__)

HTTP_CONF = 'dicomweb_http.conf'
SERVER_CONF = 'dicomweb_server.conf'

_UPSTREAM = 'orthanc_dicomweb'
# A DICOM UID, dot-separated digits; frames, comma-separated numbers. Nothing else ever reaches Orthanc's URL.
_UID = r'[0-9]+(?:\.[0-9]+)*'
_FRAMES = r'[0-9]+(?:,[0-9]+)*'

# Those of Orthanc's answer are never passed on (frames_locations).
_CORS_HEADERS = (
    'Access-Control-Allow-Origin',
    'Access-Control-Allow-Credentials',
    'Access-Control-Allow-Methods',
    'Access-Control-Allow-Headers',
    'Access-Control-Expose-Headers',
    'Access-Control-Max-Age',
    'Timing-Allow-Origin',
)

_GENERATED = "# Written at start-up by manage.py write_nginx_dicomweb_conf (apps/dicomweb/nginx.py): don't edit it.\n"
_OFF = _GENERATED + "# settings.ORTHANC['NGINX_FRAMES'] is off: every frame goes to Django.\n"


def enabled() -> bool:
    return bool(settings.ORTHANC.get('NGINX_FRAMES'))


def http_conf() -> str:
    """Directives of the http block: which requests the access log keeps and, with the switch on, Orthanc's upstream and the
    memory that keeps Django's answers."""
    if not enabled():
        return _OFF + access_log_conf()
    return f"""{_GENERATED}{access_log_conf()}
{orthanc.nginx_upstream(_UPSTREAM)}
# Django's answers, for each token and series: in memory (/dev/shm), never on disk, as their key holds the token.
proxy_cache_path /dev/shm/dicomweb_authz levels=1:2 keys_zone=dicomweb_authz:1m max_size=16m inactive=10m use_temp_path=off;
"""


def server_conf() -> str:
    """Directives of the server block: the frames location, the question nginx asks Django, and the way back to Django."""
    if not enabled():
        return _OFF
    root = reverse('dicomweb-capabilities')
    return (
        frames_locations(
            prefix=root,
            authorization='/_dicomweb_authz',
            authorization_path=f'{root}frames-authorization/studies/$dicomweb_study/series/$dicomweb_series',
            cache_key='$http_authorization|$dicomweb_study|$dicomweb_series',
        )
        + DJANGO_FALLBACK
    )


def access_log_conf() -> str:
    """$access_loggable, the condition of docker/nginx.conf's access_log. A viewer asks for every frame of a series, one request
    each: hundreds of lines for a study. A frame answered (2xx, 3xx), by nginx or by Django, its CORS preflight included, is only
    logged when this module logs at DEBUG (LOG_LEVEL=DEBUG, config/logging.py); a frame that fails always is. Whatever the switch.
    """
    frames = '1' if logger.isEnabledFor(logging.DEBUG) else '0'
    return f"""
# The frames answered are logged only at LOG_LEVEL=DEBUG (apps/dicomweb/nginx.py, access_log_conf).
map "$status $uri" $access_loggable {{
    "~^[23][0-9][0-9] .*/frames/{_FRAMES}$"  {frames};
    default  1;
}}
"""


# Where a frame request goes when nginx doesn't send it itself: Django answers it, the usual way.
DJANGO_FALLBACK = """
location @dicomweb_django {
    proxy_pass http://127.0.0.1:8000;
}
"""


def frames_locations(*, prefix: str, authorization: str, authorization_path: str, cache_key: str, headers: str = '', methods: str = 'GET') -> str:
    """The location that sends the frames under ``prefix`` (a regex, which may capture nginx variables) straight from Orthanc,
    once Django has said yes at ``authorization_path`` (the internal location ``authorization``), a yes being kept for each
    ``cache_key``. ``headers``: directives added to the frames location, before the rest. ``methods``: those nginx handles,
    any other going to Django. Needs ``http_conf`` and the ``@dicomweb_django`` location (DJANGO_FALLBACK).
    """
    frames = 'studies/$dicomweb_study/series/$dicomweb_series/instances/$dicomweb_instance/frames/$dicomweb_frames'
    # The regex is quoted: unquoted, nginx would read the { of a quantifier ({8}) as the start of the block.
    to_orthanc = '\n    '.join(orthanc.nginx_proxy(_UPSTREAM, f'{orthanc.DICOMWEB_PLUGIN_ROOT}/{frames}'))
    cors_hidden = '\n    '.join(f'proxy_hide_header {header};' for header in _CORS_HEADERS)
    return f"""{_GENERATED}
location ~ "^{prefix}studies/(?<dicomweb_study>{_UID})/series/(?<dicomweb_series>{_UID})/instances/(?<dicomweb_instance>{_UID})/frames/(?<dicomweb_frames>{_FRAMES})$" {{
{headers}    limit_except {methods} {{ deny all; }}
    auth_request {authorization};

    # Orthanc's credentials in place of the client's token.
    {to_orthanc}
    proxy_method GET;
    proxy_set_header Cookie "";
    # CORS on Isengard's URLs is Isengard's: an Orthanc behind a proxy of its own may add its headers (Access-Control-Allow-Origin: *),
    # which the browser would see next to Isengard's, and refuse.
    {cors_hidden}
    # Passed on as Orthanc sends them, never through a temporary file on the pod's disk.
    proxy_max_temp_file_size 0;
    proxy_read_timeout 5m;

    # Orthanc stores an instance as it arrives, most often uncompressed, and never compresses a multipart answer: gzip's fastest
    # level takes about a third off an uncompressed CT or MR frame, for little CPU next to what a slow link saves, and next to
    # nothing off one already compressed (JPEG, JPEG 2000…). No BREACH: a frame holds no secret.
    gzip on;
    gzip_comp_level 1;
    gzip_proxied any;
    gzip_vary on;
    # Any type: nginx compares the whole Content-Type of a proxied answer, parameters included unless one is a charset, so
    # "multipart/related; type=...; boundary=..." never matches multipart/related. This location only sends frames.
    gzip_types *;

    # A refusal (401, 403), Django or Orthanc failing (500, 502, 503, 504), or the plugin not finding the instance in the
    # series (404) or not serving the Accept header (400, 406): Django answers the request, the usual way.
    proxy_intercept_errors on;
    error_page 400 401 403 404 406 500 502 503 504 = @dicomweb_django;
}}

location = {authorization} {{
    internal;
    proxy_pass http://127.0.0.1:8000{authorization_path};
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $forwarded_proto;

    # Only a yes is kept, as long as Django's X-Accel-Expires says, for each value of the key below. The frames asked for
    # at once, before that, all ask Django: nginx's cache lock would hold them back by 500 ms.
    proxy_cache dicomweb_authz;
    proxy_cache_key "{cache_key}";
    proxy_ignore_headers Cache-Control Expires Set-Cookie Vary;
}}
"""
