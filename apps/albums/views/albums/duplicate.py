from http import HTTPStatus

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _

from apps.albums.forms.duplicate import DuplicateAlbumForm
from apps.albums.services import album_duplication
from apps.albums.services.access import get_album_for, is_project_admin


async def duplicate_album_view(request: HttpRequest, album_id: str) -> HttpResponse:
    """Duplicate the album into a new album of its project (``services.album_duplication``), by the project stewards.

    The copies link the album's series: Orthanc is untouched. The page then opens the copy of the album.
    """
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])

    user = await request.auser()
    album = await get_album_for(user, album_id)
    # The stewards of the project, not those of the album: a duplicate is a new album of the project, which only they create.
    if not await is_project_admin(user, album.project):
        raise PermissionDenied
    # A folder holds no series, and its sub-albums are not duplicated: there is nothing to copy.
    if album.is_folder:
        raise PermissionDenied

    preview = await album_duplication.preview(user, album)
    taken = await album_duplication.taken_names(album.project_id)
    form = DuplicateAlbumForm(request.POST if request.method == 'POST' else None, source=album, parents=preview.parents, taken=taken)
    status_code = HTTPStatus.OK
    if request.method == 'POST':
        # The form queries nothing (``taken`` is read above): no sync_to_async needed.
        if form.is_valid():
            try:
                duplicate = await album_duplication.duplicate_album(
                    user,
                    album,
                    name=form.cleaned_data['name'],
                    mode=form.cleaned_data['mode'],
                    category=form.cleaned_data['category'],
                    parent_names=form.cleaned_data['parent_names'],
                )
            except album_duplication.DuplicationRefused:
                # The form checked every rule: only a name taken meanwhile by another album gets here.
                form.add_error(None, _('An album with one of these names was created meanwhile in this project: choose another name.'))
            else:
                return redirect('album_studies', album_id=duplicate.album.album_id)
        status_code = HTTPStatus.BAD_REQUEST

    return TemplateResponse(
        request,
        'duplicate_album.html',
        context={'form': form, 'album': album, 'preview': preview, 'modes': album_duplication.Mode},
        status=status_code,
    )
