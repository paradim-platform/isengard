import logging
from collections.abc import Sequence

from django.contrib.auth.models import AbstractBaseUser
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils.cache import add_never_cache_headers, patch_cache_control
from django.views.decorators.http import require_GET, require_safe

from apps.albums.models import Album
from apps.albums.services.access import get_album_for
from apps.external_viewer import launch
from apps.external_viewer.cors import allow_viewer_origin

logger = logging.getLogger(__name__)

# How long a viewer, or a proxy, may keep the discovery document.
DISCOVERY_MAX_AGE = 3600


async def launch_viewer(request: HttpRequest, album_id: str) -> HttpResponse:
    """Open the album in the external viewer: the redirect carries a one-time launchToken, never the JWT (apps.external_viewer.launch)."""
    if not launch.enabled():
        raise Http404('The external viewer is not configured')
    user = await request.auser()
    album = await get_album_for(user, album_id)
    return await redirect_to_viewer(user, album)


async def redirect_to_viewer(user: AbstractBaseUser, album: Album, study_uids: Sequence[str] = ()) -> HttpResponse:
    """The redirect that launches the external viewer on ``album``, or on its studies ``study_uids`` only, for ``user``, who
    sees them: the first is the current study of a viewer that compares several.

    Also the album pages' viewer when the external viewer is configured (apps.albums.views.series.viewer: the eye icon of a
    study, of a patient).
    """
    launch_token = await launch.create_launch(user, album, study_uids)
    if len(study_uids) == 1:
        logger.info('External viewer launched by user %s on study %s of album %s', user.pk, study_uids[0], album.album_id)
    elif study_uids:
        # By count: the studies of a patient, logged together, would tie them to one another.
        logger.info('External viewer launched by user %s on %d studies of album %s', user.pk, len(study_uids), album.album_id)
    else:
        logger.info('External viewer launched by user %s on album %s', user.pk, album.album_id)

    response = HttpResponseRedirect(launch.external_viewer_url(launch_token, study_uids=study_uids))
    # The URL holds a launchToken: neither the browser nor a proxy keeps it.
    add_never_cache_headers(response)
    return response


@allow_viewer_origin
@require_GET
async def viewer_config(request: HttpRequest) -> HttpResponse:
    """GET /api/viewer-config?launchToken=<uuid>, called by the external viewer: its configuration, served once (fixed format).

    Public (no session: the external viewer runs on another origin); the launchToken is the credential. 404 when it is unknown,
    expired (settings.EXTERNAL_VIEWER['LAUNCH_TTL']) or already used.
    """
    config = await launch.consume_launch(request.GET.get('launchToken', ''))
    response = JsonResponse(config) if config is not None else JsonResponse({'error': 'Unknown, expired or already used launchToken'}, status=404)
    # The answer holds the JWT.
    add_never_cache_headers(response)
    return response


@require_safe
async def launch_discovery(request: HttpRequest) -> HttpResponse:
    """GET /.well-known/dicomweb-launch: where a viewer launched with ``?iss=<this Isengard>`` fetches its configuration.

    Public metadata, the same for everyone: any origin may read it (CORS ``*``, without credentials), as an OpenID
    discovery document. 404 while the external viewer is not configured.
    """
    if not launch.enabled():
        response = JsonResponse({'error': 'The external viewer is not configured'}, status=404)
    else:
        response = JsonResponse(launch.discovery_document())
        patch_cache_control(response, public=True, max_age=DISCOVERY_MAX_AGE)
    response['Access-Control-Allow-Origin'] = '*'
    return response
