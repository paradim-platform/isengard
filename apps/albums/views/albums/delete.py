import logging

from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect

from apps.albums.services.access import ADMIN, get_album_for
from apps.albums.services.removal import delete_album as delete_album_and_orphans

logger = logging.getLogger(__name__)


async def delete_album(request: HttpRequest, album_id: str) -> HttpResponse:
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    user = await request.auser()
    album = await get_album_for(user, album_id, ADMIN)

    project_id = album.project_id
    # Local only: the series no other album holds are deleted from Isengard, their files stay in Orthanc.
    await delete_album_and_orphans(album)
    logger.info("User '%s' deleted album with the associated ID: '%s'", user.username, album_id)

    return redirect('list_project_albums', project_id=project_id)
