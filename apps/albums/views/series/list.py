import asyncio
import time

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, HttpResponseNotModified, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.templatetags.static import static
from django.views.decorators.http import require_safe

from apps.albums.models.album import Album
from apps.albums.services import thumbnails
from apps.albums.services.access import get_album_for, scoped_study, series_scope, visible_lineage_ids
from apps.albums.services.study_search import other_albums_holding
from apps.core.models.series import Series
from apps.core.services import counters, orthanc


async def list_study_series(request: HttpRequest, album_id: str, study_id: str) -> HttpResponse:
    """The series thumbnails of a study, loaded by HTMX into the accordion of its row in the album page.

    ``own=1`` (the own series filter of the album page) leaves out the series a sub-album inherits from its parents.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)
    study = await scoped_study(user, album, study_id)

    scope = await series_scope(user, album, inherited=request.GET.get('own') != '1')
    series = [s async for s in scope.filter(study=study).order_by('modality', 'description')]

    await _set_instance_counts(series)
    sources = await _source_album_names(user, album, series)
    for s in series:
        s.source_album = sources.get(s.pk)
        # The access was just checked: the signed URL of the thumbnail stands for it, for this browser, for an hour.
        s.thumbnail_url = thumbnails.thumbnail_url(request, s)

    other_albums = await other_albums_holding(user, album, study)

    return TemplateResponse(request, 'partials/study_series.html', {'album': album, 'study': study, 'series': series, 'other_albums': other_albums})


async def _source_album_names(user, album: Album, series: list[Series]) -> dict[int, str]:
    """For each inherited series of ``series``, the name of the nearest parent album holding it. Own series are left out."""
    if album.parent_id is None or not series:
        return {}
    lineage = await visible_lineage_ids(user, album)
    holders: dict[int, dict[int, str]] = {}
    rows = Album.series.through.objects.filter(album_id__in=lineage, series_id__in=[s.pk for s in series]).values_list('series_id', 'album_id', 'album__name')
    async for series_id, album_id, album_name in rows:
        holders.setdefault(series_id, {})[album_id] = album_name
    return {
        series_id: next(albums[album_id] for album_id in lineage if album_id in albums)  # lineage: nearest first
        for series_id, albums in holders.items()
        if album.pk not in albums
    }


async def _set_instance_counts(series: list[Series]) -> None:
    """Sets ``instances_count`` on each of ``series``: the counter Isengard keeps (DB-03), without calling Orthanc, once it was
    checked against Orthanc; else Orthanc's count, a few series at a time, which is saved as checked. None when Orthanc
    cannot tell: the page still lists the series."""
    for s in series:
        s.instances_count = s.instance_count
    unchecked = [s for s in series if counters.needs_orthanc(s)]
    if not unchecked:
        return
    reconciled = await counters.reconcile(unchecked)
    for s in unchecked:
        result = reconciled[s.pk]
        s.instances_count = None if isinstance(result, orthanc.OrthancError) else result.instance_count


@require_safe
async def series_thumbnail(request: HttpRequest, series_id: str, version: int) -> HttpResponse:
    """The thumbnail of a series, by the signed URL ``list_study_series`` issued (``services.thumbnails``): public (``config/urls.py``),
    the signature standing for the access checked when it was issued, to this browser's session. No query: neither the session
    nor the user is loaded. 403 for a URL forged, expired, or issued to another session.

    nginx sends the file (X-Accel-Redirect) unless ``settings.THUMBNAILS['VIA_NGINX']`` is off; a thumbnail not on disk yet is
    rendered by Orthanc first. The URL changes with the series' version: the browser keeps the image until the URL expires.
    """
    expires = request.GET.get('e')
    if not thumbnails.check(request, series_id, version, expires, request.GET.get('s')):
        return HttpResponseForbidden()
    tag = thumbnails.etag(series_id, version)
    headers = {'Cache-Control': f'private, max-age={max(int(expires) - int(time.time()), 0)}, immutable', 'ETag': tag}
    if request.headers.get('If-None-Match') == tag:
        return HttpResponseNotModified(headers=headers)
    path = await thumbnails.ensure(series_id, version)
    if path is None:
        response = HttpResponseRedirect(static(thumbnails.FALLBACK_IMAGE))
        response['Cache-Control'] = headers['Cache-Control']
        return response
    if settings.THUMBNAILS['VIA_NGINX']:
        return HttpResponse(content_type='image/jpeg', headers={**headers, 'X-Accel-Redirect': f'/_thumbnails/{path.name}'})
    try:
        content = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:  # Pruned meanwhile: rendered again.
        content = await asyncio.to_thread((await thumbnails.ensure(series_id, version)).read_bytes)
    return HttpResponse(content, content_type='image/jpeg', headers=headers)
