import logging
from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.template.response import TemplateResponse

from apps.albums.forms.album import AlbumForm
from apps.albums.forms.errors import form_errors_html
from apps.albums.forms.token import TokenForm
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import get_album_for, get_project_for
from apps.albums.services.api_endpoints import dicomweb_url
from apps.albums.services.tokens import TokenRefused, create_album_token, read_access

logger = logging.getLogger(__name__)


async def create_album(request: HttpRequest) -> HttpResponse:
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])

    user = await request.auser()
    # Albums are created inside a project by its admins only (project stewards and superusers).
    project = await get_project_for(user, _requested_project_id(request), admin=True)

    if request.method == 'POST':
        form = AlbumForm(request.POST, project=project)

        if await sync_to_async(form.is_valid)():
            album = await sync_to_async(form.save)(commit=False)
            album.project = project
            await sync_to_async(album.save)()
            await sync_to_async(form.save_m2m)()

            return redirect('list_project_albums', project_id=project.id)

        status_code = HTTPStatus.BAD_REQUEST

    else:
        initial = {'stewards': [user.pk]}
        form = AlbumForm(initial=initial, project=project)
        status_code = HTTPStatus.OK

    return TemplateResponse(request, 'create_album.html', context={'form': form, 'project_id': project.id}, status=status_code)


async def create_sub_album(request: HttpRequest, album_id: str) -> HttpResponse:
    """A sub-album of ``album_id``, in its project: it shows the parent's series next to its own (``access.series_scope``).

    Its parent is set here once and for all: a sub-album is never re-parented.
    """
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])

    user = await request.auser()
    # Administrators of the parent hold every permission, can_create_subalbum included.
    parent = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_CREATE_SUBALBUM)

    if request.method == 'POST':
        form = AlbumForm(request.POST, project=parent.project, parent=parent)

        if await sync_to_async(form.is_valid)():
            album = await sync_to_async(form.save)(commit=False)
            album.project = parent.project
            album.parent = parent
            await sync_to_async(album.save)()
            await sync_to_async(form.save_m2m)()

            logger.info("User '%s' created the sub-album '%s' of album '%s'.", user.username, album.album_id, parent.album_id)
            return redirect('album_studies', album_id=album.album_id)

        status_code = HTTPStatus.BAD_REQUEST

    else:
        form = AlbumForm(initial={'stewards': [user.pk]}, project=parent.project, parent=parent)
        status_code = HTTPStatus.OK

    return TemplateResponse(request, 'create_album.html', context={'form': form, 'project_id': parent.project_id, 'parent': parent}, status=status_code)


def _requested_project_id(request: HttpRequest) -> int:
    """Project id sent with the form (POST) or in the query string (GET); Http404 if missing or malformed."""
    raw_project_id = request.POST.get('project') if request.method == 'POST' else request.GET.get('project')
    try:
        return int(raw_project_id)
    except (TypeError, ValueError):
        raise Http404('Project not found.') from None


async def create_token(request: HttpRequest, album_id: str) -> HttpResponse:
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_CREATE_TOKEN)
    access = await read_access(user, album)

    if request.method == 'POST':
        form = TokenForm(request.POST, access=access)
        is_valid = await sync_to_async(form.is_valid)()

        if is_valid:
            try:
                token, unhashed_token = await create_album_token(
                    user,
                    album,
                    description=form.cleaned_data['description'],
                    can_read=form.cleaned_data['can_read'],
                    can_read_metadata=form.cleaned_data['can_read_metadata'],
                    can_write=form.cleaned_data['can_write'],
                    # Absent for a root album or parents the user does not see: the token reads this album only.
                    reads_parent_albums=form.cleaned_data.get('reads_parent_albums', False),
                    expiration_date=form.cleaned_data['expiration_date'],
                )
            except TokenRefused as refused:
                # A field the form does not show (the scope, when the parents became invisible meanwhile): a form error.
                form.add_error(refused.field if refused.field in form.fields else None, refused.message)
                is_valid = False

        if is_valid:
            dialog_html = render_to_string(
                'partials/create_token_dialogue.html',
                {
                    'unhashed_token': unhashed_token,
                    'token': token,
                    'album': album,
                    'dicomweb_url': dicomweb_url(request),
                },
            )

            return HttpResponse(dialog_html)
        else:
            return HttpResponse(form_errors_html(form), status=HTTPStatus.BAD_REQUEST)

    elif request.method == 'GET':
        form = TokenForm(access=access)
        status_code = HTTPStatus.OK

    else:
        return HttpResponseNotAllowed(['GET', 'POST'])

    return TemplateResponse(
        request,
        'create_token.html',
        context={
            'form': form,
            'album': album,
        },
        status=status_code,
    )
