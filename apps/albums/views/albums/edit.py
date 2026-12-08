import logging
from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from apps.albums.forms.access import AlbumAccessForm
from apps.albums.forms.album import AlbumDetailsForm
from apps.albums.models import Album, AlbumMembership
from apps.albums.services.access import ADMIN, get_album_for, is_project_admin, permission_flags

logger = logging.getLogger(__name__)


def settings_next_url(request: HttpRequest, album: Album) -> str:
    """The page the settings page goes back to (album page or album list), passed as ?next= and kept by its form. Only local URLs are followed."""
    next_url = request.POST.get('next') or request.GET.get('next', '')
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        next_url = reverse('list_project_albums', args=[album.project_id])
    return next_url


def _forms(
    album: Album, can_edit_details: bool, is_admin: bool, grantable: frozenset[str] | None, joins_parent_albums: bool, data=None
) -> tuple[AlbumDetailsForm | None, AlbumAccessForm | None]:
    """The details form (to whoever manages the settings) and the access table (to whoever manages the members, ``grantable`` given)."""
    form = AlbumDetailsForm(data, instance=album) if can_edit_details else None
    access = None
    if grantable is not None:
        access = AlbumAccessForm(data, album=album, is_admin=is_admin, grantable=grantable, joins_parent_albums=joins_parent_albums)
    return form, access


def _save(form: AlbumDetailsForm | None, access: AlbumAccessForm | None) -> bool:
    """Validates and saves the details and the access table together."""
    if not ((form is None or form.is_valid()) & (access is None or access.is_valid())):
        return False
    with transaction.atomic():
        if form is not None:
            form.save()
        if access is not None:
            access.save()
    return True


async def edit_album(request: HttpRequest, album_id: str) -> HttpResponse:
    """The settings page of an album: its details and its access table, saved together.

    It opens to whoever manages the settings or the members (an admin holds both). Whoever manages the settings edits the
    details; whoever manages the members edits the access table, where only an admin sets the stewards and the others only
    set the permissions they hold themselves. On a sub-album, a project administrator adds any member of the project, who
    also becomes a member of the parent albums (``AlbumAccessForm.joins_parent_albums``).
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)
    flags = await permission_flags(user, album)
    can_edit_details = flags[AlbumMembership.Permissions.CAN_MANAGE_SETTINGS]
    can_manage_members = flags[AlbumMembership.Permissions.CAN_MANAGE_MEMBERS]
    if not (can_edit_details or can_manage_members):
        raise PermissionDenied
    is_admin = flags[ADMIN]
    grantable = frozenset(name for name in AlbumMembership.GRANTABLE_PERMISSIONS if flags[name]) if can_manage_members else None
    joins_parent_albums = can_manage_members and album.parent_id is not None and await is_project_admin(user, album.project)
    next_url = settings_next_url(request, album)

    if request.method == 'POST':
        form, access = await sync_to_async(_forms)(album, can_edit_details, is_admin, grantable, joins_parent_albums, request.POST)
        if await sync_to_async(_save)(form, access):
            logger.info("User '%s' edited album with the associated ID: '%s'", user.username, album.album_id)
            return redirect(next_url)
        status = HTTPStatus.BAD_REQUEST
    elif request.method == 'GET':
        form, access = await sync_to_async(_forms)(album, can_edit_details, is_admin, grantable, joins_parent_albums)
        status = HTTPStatus.OK
    else:
        return HttpResponseNotAllowed(['GET', 'POST'])

    context = {
        'album': album,
        'is_admin': is_admin,
        'form': form,
        'access': access,
        'rows': await sync_to_async(access.rows)() if access is not None else [],
        'permission_labels': [AlbumMembership.PERMISSION_LABELS[name] for name in access.permissions] if access is not None else [],
        'next_url': next_url,
    }
    return TemplateResponse(request, 'edit_album.html', context, status=status)
