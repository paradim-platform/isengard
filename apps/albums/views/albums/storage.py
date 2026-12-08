from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from apps.albums.services.access import get_album_for, series_scope
from apps.albums.services.album_storage import album_storage


async def album_storage_view(request: HttpRequest, album_id: str) -> HttpResponse:
    """The storage of the series the album shows (inherited ones included), in Orthanc: a fragment the album page loads on demand."""
    user = await request.auser()
    album = await get_album_for(user, album_id)
    storage = await album_storage(await series_scope(user, album))
    response = TemplateResponse(request, 'partials/album_storage.html', {'storage': storage})
    response['Cache-Control'] = 'private, no-store'
    return response
