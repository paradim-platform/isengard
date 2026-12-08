"""What every write to the content of an album (its series) must also do, whatever the path: web upload, STOW-RS, copy,
removal, deletion, freeze.

- Date it (DB-03): ``Album.last_ingestion_at`` and ``Project.last_activity_at``. The series are a many-to-many, whose writes
  never touch ``updated_at`` (``auto_now`` fires on ``save()`` only), which therefore stays the date of the settings.
- Give the project's statistics a new version (``statistics_version``), so that the cached statistics of the project page
  (``project_stats``) are computed again on the next visit, by every worker of every pod.
"""

import uuid
from collections.abc import Iterable
from datetime import timedelta

from django.core.cache import caches
from django.db.models import Q
from django.utils import timezone

from apps.albums.models.album import Album
from apps.albums.models.project import Project

# The cache of the values every worker and pod must agree on (settings.CACHES).
SHARED_CACHE = 'shared'

# The dates are shown to the minute: an upload of a thousand instances writes them once a minute, not a thousand times.
DATE_RESOLUTION = timedelta(minutes=1)


def _version_key(project_id: int) -> str:
    return f'project-stats-version:{project_id}'


# The version of the content of every album at once: the cached values that span projects (the search's modality choices).
CONTENT_VERSION_KEY = 'albums-content-version'


async def _version(key: str) -> str:
    """The current version under ``key``: part of a cache key, so that a new version leaves the old entries unused (they expire
    on their own). A version lost to the cache's culling is replaced by a new one."""
    cache = caches[SHARED_CACHE]
    if (version := await cache.aget(key)) is not None:
        return version
    # add, not set: two workers creating it at once agree on the first one.
    await cache.aadd(key, uuid.uuid4().hex, timeout=None)
    return await cache.aget(key) or 'unversioned'


async def statistics_version(project_id: int) -> str:
    """The current version of the statistics of the project."""
    return await _version(_version_key(project_id))


async def content_version() -> str:
    """The current version of the content of all the albums, which any write to the series of an album changes."""
    return await _version(CONTENT_VERSION_KEY)


async def _date(queryset, field: str, now) -> None:
    """Sets ``field`` to ``now`` on the rows of ``queryset`` where it is unset or older than ``DATE_RESOLUTION``: a row already
    dated within the minute is not written again (a pod whose clock is a little late never moves a date backwards either)."""
    stale = Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__lt': now - DATE_RESOLUTION})
    await queryset.filter(stale).aupdate(**{field: now})


async def touch_projects(project_ids: Iterable[int], *, now=None) -> None:
    """The series of albums of ``project_ids`` changed, or albums were deleted: date the projects, and their statistics are stale."""
    project_ids = set(project_ids)
    await _date(Project.objects.filter(pk__in=project_ids), 'last_activity_at', now or timezone.now())
    cache = caches[SHARED_CACHE]
    for project_id in project_ids:
        await cache.aset(_version_key(project_id), uuid.uuid4().hex, timeout=None)
    await cache.aset(CONTENT_VERSION_KEY, uuid.uuid4().hex, timeout=None)


async def touch_album(album: Album, *, series_changed: bool = True) -> None:
    """Something was written to the series of ``album``: date the album and its project. ``series_changed``: a series was
    linked or unlinked, which changes the project's statistics (a new instance of a series the album holds does not)."""
    now = timezone.now()
    await _date(Album.objects.filter(pk=album.pk), 'last_ingestion_at', now)
    if series_changed:
        await touch_projects([album.project_id], now=now)
    else:
        await _date(Project.objects.filter(pk=album.project_id), 'last_activity_at', now)
