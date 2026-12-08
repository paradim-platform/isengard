from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse

from apps.albums.forms.freeze import FreezeAlbumForm
from apps.albums.services.access import ADMIN, get_album_for
from apps.albums.services.freeze import freeze_album


async def freeze_album_view(request: HttpRequest, album_id: str) -> HttpResponse:
    """Freeze the album into a new, read-only album (``services.freeze``), by its administrators. Orthanc is untouched."""
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])

    user = await request.auser()
    album = await get_album_for(user, album_id, ADMIN)
    # A frozen album is not frozen again; a folder holds no series of its own to freeze.
    if album.series_locked:
        raise PermissionDenied

    if request.method == 'POST':
        form = FreezeAlbumForm(request.POST, source=album, user=user)
        if await sync_to_async(form.is_valid)():
            members = await sync_to_async(list)(form.cleaned_data['members'])
            snapshot = await freeze_album(user, album, name=form.cleaned_data['name'], members=members)
            return redirect('album_studies', album_id=snapshot.album_id)
        status_code = HTTPStatus.BAD_REQUEST
    else:
        form = FreezeAlbumForm(source=album, user=user)
        status_code = HTTPStatus.OK

    return TemplateResponse(request, 'freeze_album.html', context={'form': form, 'album': album}, status=status_code)
