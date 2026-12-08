"""Search of the studies of every album a user can see, by patient, description or accession number (the search page).

A study is found when one of its series is held by an album the user sees (``access.visible_albums``). A sub-album only
extends the ancestors the user also sees (``access.series_scope``), so a study shown by a sub-album is also held by a
visible album: searching the albums that hold series misses nothing. Each hit lists those albums, and no other; their
sub-albums, which show the study too, are not listed.
"""

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.cache import caches
from django.db.models import Q
from django.db.models.functions import Lower

from apps.albums.models.album import Album
from apps.albums.services import activity
from apps.albums.services.access import visible_albums, visible_lineage_ids
from apps.albums.services.study_filters import parse_date
from apps.core.models.study import Study

# Shorter queries match most of the database and say little: the page asks for more.
MIN_QUERY_LENGTH = 2
# Hits shown at most; the page then asks to refine the search.
SEARCH_LIMIT = 50
SEARCHED_FIELDS = ('patient_id', 'patient_name', 'description', 'accession_number')
# The modality choices of the search: they change only with a write, which gives them a new version (searchable_modalities).
MODALITIES_CACHE_SECONDS = 600


@dataclass
class StudyHit:
    study: Study
    albums: list[Album] = field(default_factory=list)
    modalities: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SearchFilters:
    """Filters of the study search, besides the searched words: the studies with a series of one of ``modalities`` (in an
    album the user sees), dated between ``date_from`` and ``date_to``."""

    modalities: tuple[str, ...] = ()
    date_from: date | None = None
    date_to: date | None = None

    @classmethod
    def from_query(cls, query) -> 'SearchFilters':
        """Read from the query string of the search page; invalid dates are ignored, the page always renders."""
        return cls(
            modalities=tuple(sorted({modality.strip() for modality in query.getlist('modality') if modality.strip()})),
            date_from=parse_date(query.get('date_from', '')),
            date_to=parse_date(query.get('date_to', '')),
        )

    @property
    def active(self) -> bool:
        return bool(self.modalities or self.date_from or self.date_to)


def search_terms(query: str) -> list[str]:
    """The words of ``query``. DICOM names are stored as "DOE^JOHN": "^" separates words like a space, so "john doe" matches."""
    return [term for term in re.split(r'[\s^]+', query) if term]


def is_searchable(query: str, filters: SearchFilters | None = None) -> bool:
    """Whether the search runs: a query of ``MIN_QUERY_LENGTH`` characters at least, or none at all with an active filter."""
    query = query.strip()
    if filters is not None and filters.active and not query:
        return True
    return len(query) >= MIN_QUERY_LENGTH


async def search_studies(user: AbstractBaseUser, query: str, limit: int = SEARCH_LIMIT, filters: SearchFilters | None = None) -> tuple[list[StudyHit], bool]:
    """The studies matching ``query`` and ``filters`` that ``user`` can see, at most ``limit``, and whether more match.

    Every word of ``query`` must appear, case-insensitively, in one of ``SEARCHED_FIELDS`` (not necessarily the same one).
    ``filters`` alone, without any word, also searches (e.g. every PT study of 2024). Three queries whatever the number of
    hits: the studies, then the albums and modalities of their series.
    """
    filters = filters or SearchFilters()
    terms = search_terms(query)
    if not is_searchable(query, filters) or not (terms or filters.active):
        return [], False

    held = Album.series.through.objects.filter(album__in=visible_albums(user))
    studies = Study.objects.filter(pk__in=held.values('series__study_id'))
    if filters.modalities:
        # Through a series an album the user sees holds: a series of another album must not reveal the study.
        studies = studies.filter(pk__in=held.filter(series__modality__in=filters.modalities).values('series__study_id'))
    if filters.date_from:
        studies = studies.filter(date__gte=filters.date_from)
    if filters.date_to:
        studies = studies.filter(date__lte=filters.date_to)
    for term in terms:
        studies = studies.filter(Q.create([(f'{name}__icontains', term) for name in SEARCHED_FIELDS], connector=Q.OR))
    # ``pk`` last: a stable order, like the study list of an album.
    found = [study async for study in studies.order_by('patient_id', '-date', 'pk')[: limit + 1]]
    has_more = len(found) > limit
    hits = {study.pk: StudyHit(study=study) for study in found[:limit]}

    album_ids_by_study: dict[int, set[int]] = defaultdict(set)
    modalities_by_study: dict[int, set[str]] = defaultdict(set)
    async for album_id, study_id, modality in held.filter(series__study_id__in=list(hits)).values_list('album_id', 'series__study_id', 'series__modality'):
        album_ids_by_study[study_id].add(album_id)
        if modality:
            modalities_by_study[study_id].add(modality)

    all_album_ids = set().union(*album_ids_by_study.values())
    albums = {album.pk: album async for album in Album.objects.filter(pk__in=all_album_ids).select_related('project')}
    for study_id, hit in hits.items():
        hit.albums = sorted((albums[pk] for pk in album_ids_by_study[study_id]), key=lambda album: (album.project.name.lower(), album.name.lower()))
        hit.modalities = sorted(modalities_by_study[study_id])
    return list(hits.values()), has_more


async def searchable_modalities(user: AbstractBaseUser) -> list[str]:
    """The modalities of the series of the albums ``user`` sees: the choices of the search's modality filter.

    Reading them joins every series of every visible album (83 ms on PostgreSQL for 220,000 series): kept
    ``MODALITIES_CACHE_SECONDS`` in the shared cache, by set of visible albums (hashed: no patient data in the key) and
    version of the albums' content, which any write to an album's series changes (``activity.touch_album``). Two light
    queries on a hit: the visible albums, the cache.
    """
    album_ids = sorted([pk async for pk in visible_albums(user).values_list('pk', flat=True)])
    digest = hashlib.sha256(','.join(map(str, album_ids)).encode()).hexdigest()
    key = f'search-modalities:{await activity.content_version()}:{digest}'
    cache = caches[activity.SHARED_CACHE]
    if (modalities := await cache.aget(key)) is not None:
        return modalities
    held = Album.series.through.objects.filter(album_id__in=album_ids).exclude(series__modality='')
    modalities = [modality async for modality in held.order_by('series__modality').values_list('series__modality', flat=True).distinct()]
    await cache.aset(key, modalities, MODALITIES_CACHE_SECONDS)
    return modalities


async def other_albums_holding(user: AbstractBaseUser, album: Album, study: Study) -> list[Album]:
    """The albums ``user`` sees, other than ``album``, that hold a series of ``study``, ordered by project then name.

    The parent albums ``album`` shows the study from are left out: their series already say where they come from. One
    query for a root album, whatever the number of albums holding the study.
    """
    lineage = await visible_lineage_ids(user, album)
    holders = Album.series.through.objects.filter(album__in=visible_albums(user), series__study=study).exclude(album_id__in=lineage).values('album_id')
    albums = Album.objects.filter(pk__in=holders).select_related('project').order_by(Lower('project__name'), Lower('name'), 'pk')
    return [other async for other in albums]
