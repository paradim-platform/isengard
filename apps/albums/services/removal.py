"""Unlinking series from albums, and deleting albums and projects, with the cleanup of the series no album holds any more.

A series exists in Isengard only through the albums holding it. Once no album holds it, its row is unreachable, and it
would block any later upload of the same series: linking an existing series to an album is a copy, allowed only from an
album holding it (see ``apps.core.services.ingestion.link_stored_instance``). Every action that unlinks series therefore
goes through this module, which deletes the series left in no album, then the studies left without series.

Local only: nothing is deleted in Orthanc. The files of a series removed from its last album stay in Orthanc, and a later
upload of the same series links them again.
"""

import logging
from collections.abc import Iterable

from django.db.models import QuerySet

from apps.albums.models.album import Album
from apps.albums.models.project import Project
from apps.albums.services import activity
from apps.core.models.series import Series
from apps.core.models.study import Study

logger = logging.getLogger(__name__)


async def remove_series(album: Album, series: Iterable[Series]) -> None:
    """Unlink ``series`` from ``album``, and delete the ones no other album holds."""
    series = list(series)
    if not series:
        return
    await album.series.aremove(*series)
    await activity.touch_album(album)
    await delete_orphan_series(s.pk for s in series)


async def delete_album(album: Album) -> None:
    """Delete ``album`` and its sub-albums (deleted with it by cascade), and the series no other album holds."""
    album_ids = [album.pk, *await album.adescendant_ids()]
    series_ids = await _series_ids(Series.objects.filter(album__in=album_ids))
    await album.adelete()
    await activity.touch_projects([album.project_id])
    await delete_orphan_series(series_ids)


async def delete_project(project: Project) -> None:
    """Delete ``project`` and its albums, and the series no album of another project holds."""
    series_ids = await _series_ids(Series.objects.filter(album__project=project))
    await project.adelete()
    await delete_orphan_series(series_ids)


async def delete_orphan_series(series_ids: Iterable[int]) -> None:
    """Delete, among ``series_ids``, the series no album holds, then their studies left without series.

    Only the candidates are checked, never every orphan of the database: a series an upload has just created is
    orphaned until it is linked to its album, an instant later.
    Deleting a study also deletes the tokens restricted to it (Token.study), which could not reach anything any more.
    """
    orphans = Series.objects.filter(pk__in=list(series_ids), album__isnull=True)
    study_ids = {study_id async for study_id in orphans.values_list('study_id', flat=True)}
    if not study_ids:
        return

    _, deleted_series = await orphans.adelete()
    _, deleted_studies = await Study.objects.filter(pk__in=study_ids, series__isnull=True).adelete()
    logger.info(
        'Deleted %d series held by no album, and %d studies left without series (their files stay in Orthanc).',
        deleted_series.get('core.Series', 0),
        deleted_studies.get('core.Study', 0),
    )


async def _series_ids(series: QuerySet[Series]) -> list[int]:
    return [pk async for pk in series.values_list('pk', flat=True).distinct()]
