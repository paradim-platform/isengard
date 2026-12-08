import logging

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, QueryDict
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_http_methods

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import get_album_for, scoped_series
from apps.albums.services.removal import remove_series

logger = logging.getLogger(__name__)


def _removed_details(series_count: int, study_count: int, album_name: str) -> str:
    studies = ngettext('%(count)d study', '%(count)d studies', study_count) % {'count': study_count}
    return ngettext(
        '%(count)d series (%(studies)s) removed from %(album)s.',
        '%(count)d series (%(studies)s) removed from %(album)s.',
        series_count,
    ) % {'count': series_count, 'studies': studies, 'album': album_name}


@require_http_methods(['DELETE'])
async def remove_series_from_album(request: HttpRequest, album_id: str) -> HttpResponse:
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_REMOVE)

    # The page sends the selection in the body: a whole album (its "select all") is more series than a URL holds. Django only
    # parses a POST body, so a DELETE one is read here, within the same size and field limits. The query string still works.
    body = QueryDict(request.body) if request.content_type == 'application/x-www-form-urlencoded' else QueryDict()
    items = [*request.GET.getlist('selected_series'), *body.getlist('selected_series')]
    requested_uids = {series_uid for item in items for series_uid in item.split(',') if series_uid}
    if not requested_uids:
        return HttpResponseBadRequest('No series selected.')

    # Unlinks the series from this album: they stay in the other albums holding them. A series no album holds any more is
    # deleted from Isengard only, its files stay in Orthanc.
    # The series a sub-album inherits from its parent albums are kept: they belong to the parent, and ticking a study of a
    # sub-album selects them too, so they are skipped rather than failing the whole request.
    selected_series = await scoped_series(user, album, uids=requested_uids)
    own_series = [s for s in selected_series if not s.inherited]
    kept_count = len(selected_series) - len(own_series)
    kept_details = (
        ngettext('%(count)d series of a parent album was kept.', '%(count)d series of a parent album were kept.', kept_count) % {'count': kept_count} if kept_count else ''
    )

    if not own_series:
        return TemplateResponse(
            request,
            'partials/toast_notif.html',
            {
                'type': 'warning',
                'title': _('Nothing removed'),
                'message': _('The selected series belong to a parent album: remove them from that album.'),
                'details': kept_details,
            },
        )

    await remove_series(album, own_series)
    for s in own_series:
        logger.info("User '%s' removed '%s' from album '%s'.", user.username, s, album.name)

    study_count = len({s.study_id for s in own_series})
    return TemplateResponse(
        request,
        'partials/toast_notif.html',
        {
            'type': 'success',
            'title': _('Success!'),
            'message': _('The selected series were removed successfully.'),
            'details': f'{_removed_details(len(own_series), study_count, album.name)} {kept_details}'.strip(),
        },
    )
