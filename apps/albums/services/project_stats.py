"""Aggregated statistics shown on a project's main page.

The counters cover the series contained in the project's albums, either all of
them or only those of one album category (``acquisition``, ``algorithm``, ``human``).

Visibility is enforced: only the albums the user is allowed to see are counted
(see ``AlbumQuerySet.visible_to``).

Cached for ``CACHE_SECONDS`` in the shared cache, by set of albums seen: a write to the series of an album gives the
project's statistics a new version (``activity.touch_album``), so that a page shown after an upload, a copy or a removal
counts again, whatever the worker or pod. A change of the visible albums (membership, category, deletion) changes the set,
hence the key.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from django.core.cache import caches
from django.db.models import Count, F, Q

from apps.albums.models.album import Album
from apps.albums.models.project import Project
from apps.albums.services import access, activity

# Long enough to absorb the visits of a page, short enough to bound what a write outside of the services would leave stale.
CACHE_SECONDS = 60


@dataclass(frozen=True)
class ProjectStatistics:
    """Aggregated statistics on a project's albums.

    ``modalities`` is a list of ``{"modality": str, "count": int}`` rows, as
    produced directly by the ORM aggregation, ordered by descending count.
    """

    patient_count: int
    study_count: int
    series_count: int
    modalities: list[dict]


async def get_project_statistics(project: Project, user, category: str | None = None) -> ProjectStatistics:
    """Compute the project statistics visible to ``user``.

    Args:
        project: The displayed project.
        user: The current user, used to filter the visible albums.
        category: The album category the counters apply to (see ``Album.Category``),
            or ``None`` (the default) to count the albums of every category.

    Returns:
        ProjectStatistics: counters over the albums of the chosen category.
    """
    visible_albums = access.visible_albums(user).filter(project=project)
    if category is not None:
        visible_albums = visible_albums.filter(category=category)
    album_ids = sorted([pk async for pk in visible_albums.values_list('id', flat=True)])
    if not album_ids:
        return ProjectStatistics(patient_count=0, study_count=0, series_count=0, modalities=[])

    # The statistics depend on the set of albums seen, not on who sees them: users who see the same albums share an entry.
    # The key holds a hash of the ids, never patient data.
    digest = hashlib.sha256(','.join(map(str, album_ids)).encode()).hexdigest()
    key = f'project-stats:{await activity.statistics_version(project.pk)}:{project.pk}:{category or "all"}:{digest}'
    cache = caches[activity.SHARED_CACHE]
    if (cached := await cache.aget(key)) is not None:
        return cached
    statistics = await _compute(album_ids)
    await cache.aset(key, statistics, CACHE_SECONDS)
    return statistics


async def _compute(album_ids: list[int]) -> ProjectStatistics:
    """The statistics of the series of ``album_ids``: two queries over their link rows, whose ids the query lists (the planner
    then knows how many rows each album holds, see ``album_counts``). A series held by two albums counts once."""
    links = Album.series.through.objects.filter(album_id__in=album_ids)
    totals = await links.aaggregate(
        series_count=Count('series_id', distinct=True),
        study_count=Count('series__study', distinct=True),
        patient_count=Count('series__study__patient_id', distinct=True, filter=~Q(series__study__patient_id='')),
    )
    modalities = links.exclude(series__modality='').values(modality=F('series__modality')).annotate(count=Count('series_id', distinct=True)).order_by('-count', 'modality')
    return ProjectStatistics(modalities=[row async for row in modalities], **totals)
