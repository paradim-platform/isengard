"""The counters of a list of albums (studies, series, sub-albums): one grouped query over the albums shown.

Two other ways were measured on the dataset of docs/roadmap-2026-11-analyse-optimisations.md (annex A, with an archive
album of 100,000 studies besides, so that ``core_series`` holds 220,000 rows), and both are slower:

- ``Count('series__study', distinct=True)`` annotated on a queryset that already joins the stewards and the memberships for
  the visibility (``AlbumQuerySet.visible_to``): the database builds series × sub-albums × stewards before removing the
  duplicates (PostgreSQL 201 ms, SQLite 20.6 ms for the 120 albums of a project);
- one correlated subquery per counter: fine on SQLite, but PostgreSQL plans the subquery once for any album, with the average
  number of series per album, and picks a full scan of ``core_series`` for each album (3.2 s).

Grouping the link rows of the albums shown, whose ids the query lists, lets the planner see how many rows each album holds
(PostgreSQL 34 ms, SQLite 7.5 ms, two queries).

The counters cover the album's own series, not those a sub-album inherits from its parent albums (``access.series_scope``),
and every direct sub-album, visible or not, as the album tree always showed.
"""

from collections.abc import Iterable

from django.db.models import Count

from apps.albums.models.album import Album


async def album_counts(album_ids: Iterable[int], *, sub_albums: bool = False) -> dict[int, dict[str, int]]:
    """``{album pk: {'study_count', 'series_count'[, 'child_album_count']}}`` for each of ``album_ids``, 0 for an empty album."""
    album_ids = list(album_ids)
    names = ('study_count', 'series_count', 'child_album_count') if sub_albums else ('study_count', 'series_count')
    counts = {pk: dict.fromkeys(names, 0) for pk in album_ids}
    if not album_ids:
        return counts
    # A series is linked once to an album: only its studies need DISTINCT.
    links = (
        Album.series.through.objects.filter(album_id__in=album_ids)
        .values('album_id')
        .annotate(studies=Count('series__study', distinct=True), linked=Count('series_id'))
        .order_by()
        .values_list('album_id', 'studies', 'linked')
    )
    async for album_id, studies, linked in links:
        counts[album_id].update(study_count=studies, series_count=linked)
    if sub_albums:
        children = Album.objects.filter(parent_id__in=album_ids).values('parent_id').annotate(children=Count('pk')).order_by().values_list('parent_id', 'children')
        async for parent_id, children_count in children:
            counts[parent_id]['child_album_count'] = children_count
    return counts


async def attach_counts(albums: list[Album], *, sub_albums: bool = False) -> list[Album]:
    """Sets ``study_count``, ``series_count`` and, with ``sub_albums``, ``child_album_count`` on each of ``albums``; returns them."""
    counts = await album_counts((album.pk for album in albums), sub_albums=sub_albums)
    for album in albums:
        for name, value in counts[album.pk].items():
            setattr(album, name, value)
    return albums
