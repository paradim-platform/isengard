import logging
import re
from datetime import datetime

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseBadRequest, HttpResponseBase, StreamingHttpResponse
from django.views.decorators.http import require_POST

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import get_album_for, scoped_series
from apps.core.db import release_db_connection
from apps.core.services import orthanc

logger = logging.getLogger(__name__)


@require_POST
async def download_series(request: HttpRequest, album_id: str) -> HttpResponseBase:
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_DOWNLOAD)

    requested_orthanc_ids = {orthanc_id for item in request.POST.getlist('selected_series_orthanc_ids') for orthanc_id in item.split(',') if orthanc_id}
    if not requested_orthanc_ids:
        return HttpResponseBadRequest('No series selected.')

    # Only series this album shows are downloaded: an id that is not one of them (another album's, or unknown) rejects the
    # whole request before anything is requested from Orthanc. A series inherited from a parent album also requires
    # can_download on a parent album holding it: without it, it is left out of the archive (ticking a study of a sub-album
    # selects its inherited series too), and the request is refused if nothing is left.
    selected_series = await scoped_series(user, album, orthanc_ids=requested_orthanc_ids, permission=AlbumMembership.Permissions.CAN_DOWNLOAD)
    album_series = [series for series in selected_series if series.permitted]
    if not album_series:
        raise PermissionDenied
    series_orthanc_ids_list = sorted(series.orthanc_id for series in album_series)

    # Orthanc builds the archive and it is relayed as it comes: nothing lands on disk nor piles up in memory. The first
    # chunk is pulled before answering, so that an Orthanc failure still gets its own status (OrthancErrorMiddleware).
    archive = orthanc.stream_archive(series_orthanc_ids_list)
    first_chunk = await anext(archive, b'')

    async def content():
        await release_db_connection()
        try:
            yield first_chunk
            async for chunk in archive:
                yield chunk
        finally:
            # A browser that leaves mid-download must not keep the Orthanc connection open.
            await archive.aclose()

    filename = re.sub(r'[^a-zA-Z0-9_\-.]', '', f'{album.name}_selected_series_{datetime.now()}.zip')
    response = StreamingHttpResponse(content(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    logger.info(
        "User '%s' downloaded the series %s from album '%s' (%d inherited series left out).",
        user.username,
        series_orthanc_ids_list,
        album.name,
        len(selected_series) - len(album_series),
    )
    return response
