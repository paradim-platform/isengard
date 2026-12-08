from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_POST

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import get_album_for
from apps.albums.services.series_copy import CopyRefused, copy_series


@require_POST
async def copy_data_to_album(request: HttpRequest, album_id: str) -> HttpResponse:
    """Copies the selected series to the chosen album, local only (``apps.albums.services.series_copy``); answers a notification."""
    user = await request.auser()
    album_main = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_COPY_DATA)

    requested_uids = {series_uid for item in request.POST.getlist('selected_series') for series_uid in item.split(',') if series_uid}
    if not requested_uids:
        return HttpResponseBadRequest('No series selected.')

    # The destination must be visible to the user, who must be allowed to upload to it, and belong to the album's project:
    # the destination list offers no other album, only a forged request gets the 400.
    album_transfer = await get_album_for(user, request.POST.get('album_transfer'), AlbumMembership.Permissions.CAN_UPLOAD)
    try:
        result = await copy_series(user, album_main, album_transfer, requested_uids)
    except CopyRefused as refused:
        return HttpResponseBadRequest(refused.message)

    left_out = []
    if not_permitted_count := len(result.not_permitted):
        left_out.append(
            ngettext(
                '%(count)d series of a parent album not copied: you need the "Copy data" permission on that album.',
                '%(count)d series of a parent album not copied: you need the "Copy data" permission on that album.',
                not_permitted_count,
            )
            % {'count': not_permitted_count}
        )
    if already_shown_count := len(result.already_shown):
        left_out.append(
            ngettext(
                '%(count)d series already shown by %(album)s through its parent albums.',
                '%(count)d series already shown by %(album)s through its parent albums.',
                already_shown_count,
            )
            % {'count': already_shown_count, 'album': album_transfer.name}
        )

    # A series the destination held already counts as added, as it always has: it is in the destination after the copy.
    added = result.in_destination
    if not added:
        return TemplateResponse(
            request,
            'partials/toast_notif.html',
            context={'type': 'warning', 'title': _('Nothing copied'), 'message': _('None of the selected series can be copied.'), 'details': ' '.join(left_out)},
        )

    return TemplateResponse(
        request,
        'partials/toast_notif.html',
        context={
            'type': 'success',
            'title': _('Success!'),
            'message': _('The selected series were copied successfully.'),
            'details': ' '.join(
                [
                    ngettext('%(count)d series added to %(album)s.', '%(count)d series added to %(album)s.', len(added)) % {'count': len(added), 'album': album_transfer.name},
                    *left_out,
                ]
            ),
        },
    )
