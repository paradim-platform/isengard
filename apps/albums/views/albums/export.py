import logging
import re
from datetime import date

from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import get_album_for, permitted_series_scope
from apps.albums.services.album_export import XLSX_CONTENT_TYPE, album_series_csv, album_series_xlsx
from apps.albums.services.study_filters import StudyFilters

logger = logging.getLogger(__name__)

# Extension of the file -> (builder of its content, content type).
EXPORT_FORMATS = {
    'csv': (album_series_csv, 'text/csv; charset=utf-8'),
    'xlsx': (album_series_xlsx, XLSX_CONTENT_TYPE),
}


async def _export_album(request: HttpRequest, album_id: str, extension: str) -> HttpResponse:
    """The series of the album page as a file, with the filters of the page (query string, see ``StudyFilters``).

    A bulk export of patient identifiers: it requires can_export, on the album and, for its inherited series, on the
    parent album holding them, as the archive download does with can_download.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_EXPORT)

    filters = StudyFilters.from_query(request.GET)
    series = await permitted_series_scope(user, album, AlbumMembership.Permissions.CAN_EXPORT, inherited=not filters.own_only)
    build, content_type = EXPORT_FORMATS[extension]
    content, count = await build(album, series, filters)

    filename = re.sub(r'[^a-zA-Z0-9_\-.]', '', f'{album.name.replace(" ", "_")}_{album.album_id}_{date.today().isoformat()}.{extension}')
    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    # The names of the filters set, not their values: a patient ID or name typed in them must not reach the logs.
    active_filters = sorted(name for name, value in vars(filters).items() if value)
    logger.info("User '%s' exported %d series of album '%s' as %s (filters: %s).", user.username, count, album.name, extension.upper(), ', '.join(active_filters) or 'none')
    return response


@require_safe
async def export_album_csv(request: HttpRequest, album_id: str) -> HttpResponse:
    return await _export_album(request, album_id, 'csv')


@require_safe
async def export_album_xlsx(request: HttpRequest, album_id: str) -> HttpResponse:
    return await _export_album(request, album_id, 'xlsx')
