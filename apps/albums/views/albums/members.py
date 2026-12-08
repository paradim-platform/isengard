from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.urls import reverse

from apps.albums.models import AlbumMembership
from apps.albums.services.access import get_album_for
from apps.albums.views.albums.edit import settings_next_url


async def manage_album_members(request: HttpRequest, album_id: str) -> HttpResponse:
    """The members are managed in the access table of the settings page (``edit_album``): an old link opens it."""
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    album = await get_album_for(await request.auser(), album_id, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS)
    query = urlencode({'next': settings_next_url(request, album)})
    return HttpResponseRedirect(f'{reverse("edit_album", args=[album.album_id])}?{query}#members')
