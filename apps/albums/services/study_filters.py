import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from django.db import connection
from django.db.models import Aggregate, CharField, Count, Exists, F, Max, Min, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce, Lower
from django.http import QueryDict

from apps.albums.services.sorting import Sort
from apps.core.models.series import Series
from apps.core.models.study import Study

# The columns of the study table, by ``sort`` key: what the database orders the studies by. ``modalities`` (None) is the
# list of the distinct modalities of the study's series in the album, built by the database too (``_modalities_key``). A
# study without a date comes first in the ascending order.
STUDY_SORT_KEYS = {
    'patient_id': Lower('patient_id'),
    'patient_name': Lower('patient_name'),
    'date': F('date'),
    'description': Lower('description'),
    'modalities': None,
    'series': F('nb_of_series'),
}
DEFAULT_STUDY_SORT = Sort(key='patient_id')
# The order of ``filtered_album_studies``, which ties keep. ``pk`` last: the order must not change from one request to the
# next, or the pages of the list would overlap.
STUDY_ORDER = ('patient_id', '-date', 'pk')
# Studies per page of the album page: the next pages are loaded as the list scrolls (infinite scroll).
STUDY_PAGE_SIZE = 50

# The columns of the patient view of the album page (FEAT-07), by ``sort`` key: what the database orders the patients by,
# annotations of the grouped query of ``album_patient_rows`` (``_patient_groups``). A patient without a name or a date
# comes first in the ascending order; ties keep the order of the patient IDs.
PATIENT_SORT_KEYS = {
    'patient_id': Lower('patient_id'),
    'patient_name': F('name_key'),
    'studies': F('study_count'),
    'series': F('series_count'),
    'first_date': F('first_date'),
    'last_date': F('last_date'),
    'modalities': F('modalities_key'),
}
DEFAULT_PATIENT_SORT = Sort(key='patient_id')
# The studies of a patient of the patient view, once it is expanded: latest first, ties in ``STUDY_ORDER``.
PATIENT_STUDY_SORT = Sort(key='date', descending=True)
# Patients per page of the patient view, as the studies of the study view.
PATIENT_PAGE_SIZE = 50
# The series the rows of a page of the patient view carry for the selection (~135 bytes each in the page), in the order of
# the page: past it, a row only carries the URL of its selection. One patient of thousands of studies (every study of an
# anonymised album, without patient ID) made a page of 1.5 MB.
PATIENT_PAGE_INLINE_SERIES = 400


@dataclass(frozen=True)
class StudyPage:
    """One page of the study list of an album page."""

    rows: list[dict]
    has_next: bool


@dataclass(frozen=True)
class PatientRow:
    """A patient of the patient view: the listed studies of one patient ID (those matching the filters), summed up."""

    # '' for the studies without patient ID, one row for all of them.
    patient_id: str
    # The distinct names of its studies, case-insensitively sorted: more than one tells that the patient ID is not consistent.
    names: list[str]
    study_count: int
    series_count: int
    first_date: date | None
    last_date: date | None
    modalities: list[str]
    # Its studies, latest first, and their series, as the selection of the page holds them:
    # ``{'orthanc_id': …, 'series': [[uid, orthanc_id], …]}``. None past the budget of the page (PATIENT_PAGE_INLINE_SERIES).
    studies: list[dict] | None

    @property
    def selection_json(self) -> str | None:
        """``studies`` for the patient's checkbox, which selects them all without loading their rows; None when the row does
        not carry them (the page then fetches them from ``album_study_selection``)."""
        return None if self.studies is None else json.dumps(self.studies, separators=(',', ':'))


@dataclass(frozen=True)
class PatientPage:
    """One page of the patient view of an album page."""

    rows: list[PatientRow]
    has_next: bool


@dataclass(frozen=True)
class StudyTotals:
    """The totals of the whole filtered study list of an album page, shown above its first page."""

    study_count: int
    series_count: int
    # Distinct patient IDs of the listed studies; a study without patient ID counts for none.
    patient_count: int = 0
    # Listed studies without patient ID: one more row of the patient view (FEAT-07) when there is any.
    without_patient_id: int = 0
    # Dates of the earliest and latest listed studies; None when no study has a date.
    first_date: date | None = None
    last_date: date | None = None

    @property
    def patient_row_count(self) -> int:
        """The rows of the patient view: one per patient ID, and one for the studies without patient ID."""
        return self.patient_count + (1 if self.without_patient_id else 0)


@dataclass(frozen=True)
class StudyFilters:
    """Filters of the study list of an album page, read from the query string."""

    patient_id: str = ''
    patient_name: str = ''
    date_from: date | None = None
    date_to: date | None = None
    description: str = ''
    modalities: tuple[str, ...] = ()
    # On a sub-album: only its own series, without those inherited from its parent albums.
    own_only: bool = False
    # One patient ID exactly, case-sensitively, '' for the studies without one; None: no such filter. The studies of a row of
    # the patient view (``patient`` in the query string, FEAT-07), where the substring of ``patient_id`` would mix PAT-1 and PAT-10.
    exact_patient_id: str | None = None

    @classmethod
    def from_query(cls, query: QueryDict) -> 'StudyFilters':
        """Invalid dates are ignored rather than rejected: the page always renders."""
        return cls(
            patient_id=query.get('patient_id', '').strip(),
            patient_name=query.get('patient_name', '').strip(),
            date_from=parse_date(query.get('date_from', '')),
            date_to=parse_date(query.get('date_to', '')),
            description=query.get('description', '').strip(),
            modalities=tuple(sorted({modality.strip() for modality in query.getlist('modality') if modality.strip()})),
            own_only=query.get('own') == '1',
            # As given: the page writes the ID as stored, and an ID may start or end with a space.
            exact_patient_id=query.get('patient'),
        )

    @property
    def active(self) -> bool:
        return any((self.patient_id, self.patient_name, self.date_from, self.date_to, self.description, self.modalities, self.own_only)) or self.exact_patient_id is not None


def parse_date(value: str) -> date | None:
    """A date of a query string in ISO format (``<input type="date">``), or None when it is missing or invalid."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def filtered_album_studies(series: QuerySet[Series], filters: StudyFilters) -> QuerySet[Study]:
    """The studies having at least one of ``series`` (the series an album shows, see ``access.series_scope``) and matching ``filters``."""
    queryset = Study.objects.filter(pk__in=series.values('study_id'))

    if filters.patient_id:
        queryset = queryset.filter(patient_id__icontains=filters.patient_id)
    if filters.exact_patient_id is not None:
        queryset = queryset.filter(patient_id=filters.exact_patient_id)

    # DICOM names are stored as "DOE^JOHN": every word typed must appear, in any order, so "john doe" matches.
    for term in re.split(r'[\s^]+', filters.patient_name):
        if term:
            queryset = queryset.filter(patient_name__icontains=term)

    if filters.date_from:
        queryset = queryset.filter(date__gte=filters.date_from)
    if filters.date_to:
        queryset = queryset.filter(date__lte=filters.date_to)

    if filters.description:
        queryset = queryset.filter(description__icontains=filters.description)

    if filters.modalities:
        # Only the series the album shows count: a study must not match through a series held by an unrelated album.
        queryset = queryset.filter(Exists(series.filter(study=OuterRef('pk'), modality__in=filters.modalities)))

    return queryset.order_by(*STUDY_ORDER)


async def album_study_rows(series: QuerySet[Series], filters: StudyFilters, sort: Sort = DEFAULT_STUDY_SORT, page: int = 1) -> StudyPage:
    """The rows of page ``page`` of the album page, and whether a next page follows.

    Each row is a matching study with the uids, Orthanc IDs and modalities of its ``series``; the rows are ordered by ``sort``
    and cut in pages of ``STUDY_PAGE_SIZE`` studies by the database, ties keeping the order of ``filtered_album_studies``.
    Two queries whatever the number of studies: the studies of the page (one more, to tell whether a next page follows), then
    their series. A study row always carries all its series shown by the album, the modality filter only selects which
    studies are listed. The totals of the whole list are ``album_study_totals``.
    """
    studies_queryset = filtered_album_studies(series, filters)
    start = (page - 1) * STUDY_PAGE_SIZE
    if sort.key == 'modalities' and not sorted_aggregates_supported():
        # SQLite before 3.44 (Debian bookworm's) has no ordered aggregate: the former sort in Python.
        page_ids = await _page_ids_by_modalities(series, studies_queryset, sort, start)
        studies_by_id = {study.pk: study async for study in Study.objects.filter(pk__in=page_ids)}
        studies = [studies_by_id[pk] for pk in page_ids]
    else:
        studies = [study async for study in _sorted_by(studies_queryset, series, sort)[start : start + STUDY_PAGE_SIZE + 1]]
    has_next = len(studies) > STUDY_PAGE_SIZE
    studies = studies[:STUDY_PAGE_SIZE]

    series_by_study_id: dict[int, list[dict]] = defaultdict(list)
    page_series = series.filter(study__in=studies).order_by('modality', 'description').values('study_id', 'uid', 'orthanc_id', 'modality')
    async for row in page_series:
        series_by_study_id[row['study_id']].append(row)

    rows = []
    for study in studies:
        series_list = series_by_study_id[study.pk]
        study.nb_of_series = len(series_list)
        rows.append(
            {
                'study': study,
                'modalities': sorted({series_row['modality'] for series_row in series_list if series_row['modality']}),
                'series_uids': [series_row['uid'] for series_row in series_list],
                'series_orthanc_ids': [series_row['orthanc_id'] for series_row in series_list],
            }
        )
    return StudyPage(rows=rows, has_next=has_next)


def _sorted_by(studies_queryset: QuerySet[Study], series: QuerySet[Series], sort: Sort) -> QuerySet[Study]:
    """``studies_queryset`` ordered by the column of ``sort``, then by ``STUDY_ORDER``: Python's stable sort did the same."""
    if sort.key == 'series':
        studies_queryset = studies_queryset.annotate(nb_of_series=_series_count(series))
    if sort.key == 'modalities':
        studies_queryset = studies_queryset.annotate(modalities_key=_modalities_key(series))
        expression = F('modalities_key')
        return studies_queryset.order_by(expression.desc() if sort.descending else expression.asc(), *STUDY_ORDER)
    expression = STUDY_SORT_KEYS[sort.key]
    return studies_queryset.order_by(expression.desc(nulls_last=True) if sort.descending else expression.asc(nulls_first=True), *STUDY_ORDER)


def _series_count(series: QuerySet[Series]) -> Subquery:
    """The number of ``series`` of the study of the outer query."""
    return Subquery(series.filter(study=OuterRef('pk')).order_by().values('study_id').annotate(count=Count('pk')).values('count'))


def sorted_aggregates_supported() -> bool:
    """Whether the database can sort the values it aggregates (``SortedModalities``): PostgreSQL, and SQLite from 3.44."""
    if connection.vendor == 'sqlite':
        return sqlite3.sqlite_version_info >= (3, 44)
    return connection.vendor == 'postgresql'


async def _page_ids_by_modalities(series: QuerySet[Series], studies_queryset: QuerySet[Study], sort: Sort, start: int) -> list[int]:
    """The IDs of the studies of the page starting at ``start`` (and of the next one), sorted by their modalities in ``series``,
    in Python: the IDs of every matching study and their modalities are read (two light queries, no Study built), ties keeping
    ``STUDY_ORDER``. Only where the database has no ordered aggregate (``sorted_aggregates_supported``): same order as SQL.
    """
    study_ids = [pk async for pk in studies_queryset.values_list('pk', flat=True)]
    modalities_by_study_id: dict[int, set[str]] = defaultdict(set)
    async for study_id, modality in series.filter(study__in=studies_queryset.values('pk')).exclude(modality='').values_list('study_id', 'modality'):
        modalities_by_study_id[study_id].add(modality)
    study_ids.sort(key=lambda pk: ','.join(sorted(modalities_by_study_id[pk])), reverse=sort.descending)
    return study_ids[start : start + STUDY_PAGE_SIZE + 1]


class SortedModalities(Aggregate):
    """The distinct values of a column, sorted and joined by ``,``: ``CT,MR,SEG``. PostgreSQL orders them byte by byte
    (``COLLATE "C"``), as SQLite does and as Python sorted them, whatever the database's locale. Requires SQLite 3.44."""

    function = 'GROUP_CONCAT'
    template = '%(function)s(DISTINCT %(expressions)s ORDER BY %(expressions)s)'
    output_field = CharField()

    postgresql_template = '%(function)s(DISTINCT (%(expressions)s)::text COLLATE "C", \',\' ORDER BY (%(expressions)s)::text COLLATE "C")'

    def as_postgresql(self, compiler, connection, **extra_context):
        # A copy rather than template=: Aggregate.as_sql passes its own template when it adds the FILTER clause.
        clone = self.copy()
        clone.function, clone.template = 'STRING_AGG', self.postgresql_template
        return super(SortedModalities, clone).as_sql(compiler, connection, **extra_context)


def _modalities_key(series: QuerySet[Series]) -> Coalesce:
    """Annotation: the sorted distinct modalities of the study's ``series`` (the album's scope), '' for none.

    One grouped query over the studies and their series, the series of the scope kept by a ``FILTER`` the database runs as a
    hashed lookup: no list of every study read in Python (PERF-07).
    """
    in_scope = Q(series__in=series.values('pk')) & ~Q(series__modality='')
    return Coalesce(SortedModalities('series__modality', filter=in_scope), Value(''))


async def album_patient_rows(series: QuerySet[Series], filters: StudyFilters, sort: Sort = DEFAULT_PATIENT_SORT, page: int = 1) -> PatientPage:
    """The rows of page ``page`` of the patient view of the album page, and whether a next page follows.

    The filters select the studies, then the studies are grouped by patient ID (FEAT-07, choice A): a patient comes with its
    matching studies only, and is not listed without any. The patients are ordered by ``sort`` and cut in pages of
    ``PATIENT_PAGE_SIZE`` by the database, ties in patient ID order. Three queries whatever the number of studies: the
    patient IDs of the page (one more, to tell whether a next page follows), their summaries, then the ``series`` of the
    patients whose rows carry them, within ``PATIENT_PAGE_INLINE_SERIES`` series for the page in its order; a fourth for the
    names and modalities of the others (``PatientRow.studies`` None), whose selection the page fetches when it needs it.
    """
    studies_queryset = filtered_album_studies(series, filters)
    start = (page - 1) * PATIENT_PAGE_SIZE
    if sort.key == 'modalities' and not sorted_aggregates_supported():
        # SQLite before 3.44 has no ordered aggregate: sorted in Python, as the studies are.
        patient_ids = await _patient_ids_by_modalities(series, studies_queryset, sort, start)
    else:
        patient_ids = [group['patient_id'] async for group in _patient_groups(studies_queryset, series, sort)[start : start + PATIENT_PAGE_SIZE + 1]]
    has_next = len(patient_ids) > PATIENT_PAGE_SIZE
    patient_ids = patient_ids[:PATIENT_PAGE_SIZE]
    if not patient_ids:
        return PatientPage(rows=[], has_next=False)

    page_studies = studies_queryset.filter(patient_id__in=patient_ids)
    summaries = {
        summary['patient_id']: summary
        async for summary in page_studies.order_by()
        .values('patient_id')
        .annotate(
            study_count=Count('pk', distinct=True),
            series_count=Count('series', filter=Q(series__in=series.values('pk'))),
            first_date=Min('date'),
            last_date=Max('date'),
        )
    }

    # The rows that carry their series, in the order of the page, within the budget of the page.
    carried, budget = [], PATIENT_PAGE_INLINE_SERIES
    for patient_id in patient_ids:
        if summaries[patient_id]['series_count'] <= budget:
            carried.append(patient_id)
            budget -= summaries[patient_id]['series_count']
    others = [patient_id for patient_id in patient_ids if patient_id not in carried]

    names: dict[str, set[str]] = defaultdict(set)
    modalities: dict[str, set[str]] = defaultdict(set)
    studies: dict[str, dict[int, dict]] = {patient_id: {} for patient_id in carried}
    if carried:
        carried_series = (
            series.filter(study__in=page_studies.filter(patient_id__in=carried).values('pk'))
            # The order of the studies once the patient is expanded (album_patient_studies), and of their series in a study row.
            .order_by(F('study__date').desc(nulls_last=True), 'study_id', 'modality', 'description', 'pk')
            .values_list('study__patient_id', 'study_id', 'study__orthanc_id', 'study__patient_name', 'uid', 'orthanc_id', 'modality')
        )
        async for patient_id, study_id, study_orthanc_id, patient_name, uid, orthanc_id, modality in carried_series:
            study = studies[patient_id].setdefault(study_id, {'orthanc_id': study_orthanc_id, 'series': []})
            study['series'].append([uid, orthanc_id])
            names[patient_id] |= {patient_name} - {''}
            modalities[patient_id] |= {modality} - {''}
    if others:
        other_series = series.filter(study__in=page_studies.filter(patient_id__in=others).values('pk')).order_by()
        async for patient_id, patient_name, modality in other_series.values_list('study__patient_id', 'study__patient_name', 'modality').distinct():
            names[patient_id] |= {patient_name} - {''}
            modalities[patient_id] |= {modality} - {''}

    rows = [
        PatientRow(
            patient_id=patient_id,
            names=sorted(names[patient_id], key=lambda name: (name.casefold(), name)),
            study_count=summaries[patient_id]['study_count'],
            series_count=summaries[patient_id]['series_count'],
            first_date=summaries[patient_id]['first_date'],
            last_date=summaries[patient_id]['last_date'],
            modalities=sorted(modalities[patient_id]),
            studies=list(studies[patient_id].values()) if patient_id in studies else None,
        )
        for patient_id in patient_ids
    ]
    return PatientPage(rows=rows, has_next=has_next)


def _patient_groups(studies_queryset: QuerySet[Study], series: QuerySet[Series], sort: Sort) -> QuerySet:
    """The patient IDs of ``studies_queryset``, one per group, ordered by the column of ``sort``, then by patient ID.

    Only the annotation the sort needs joins the series: the default sort reads the studies alone.
    """
    annotations = {'study_count': Count('pk', distinct=True)}
    if sort.key == 'patient_name':
        annotations['name_key'] = Min(Lower('patient_name'), filter=~Q(patient_name=''))
    elif sort.key == 'series':
        annotations['series_count'] = Count('series', filter=Q(series__in=series.values('pk')))
    elif sort.key == 'first_date':
        annotations['first_date'] = Min('date')
    elif sort.key == 'last_date':
        annotations['last_date'] = Max('date')
    elif sort.key == 'modalities':
        annotations['modalities_key'] = _modalities_key(series)
    expression = PATIENT_SORT_KEYS[sort.key]
    ordering = expression.desc(nulls_last=True) if sort.descending else expression.asc(nulls_first=True)
    return studies_queryset.order_by().values('patient_id').annotate(**annotations).order_by(ordering, 'patient_id')


async def _patient_ids_by_modalities(series: QuerySet[Series], studies_queryset: QuerySet[Study], sort: Sort, start: int) -> list[str]:
    """The patient IDs of the page starting at ``start`` (and of the next one), sorted by the modalities of their ``series``
    in Python, ties in patient ID order: where the database has no ordered aggregate (``sorted_aggregates_supported``)."""
    patient_ids = [patient_id async for patient_id in studies_queryset.order_by('patient_id').values_list('patient_id', flat=True).distinct()]
    modalities_by_patient_id: dict[str, set[str]] = defaultdict(set)
    async for patient_id, modality in series.filter(study__in=studies_queryset.values('pk')).exclude(modality='').values_list('study__patient_id', 'modality'):
        modalities_by_patient_id[patient_id].add(modality)
    patient_ids.sort(key=lambda patient_id: ','.join(sorted(modalities_by_patient_id[patient_id])), reverse=sort.descending)
    return patient_ids[start : start + PATIENT_PAGE_SIZE + 1]


async def album_patient_study_uids(series: QuerySet[Series], filters: StudyFilters, limit: int) -> list[str]:
    """The StudyInstanceUIDs of the first ``limit`` matching studies of the patient ``filters.exact_patient_id``, in the order
    of the patient's expanded row (``PATIENT_STUDY_SORT``, latest first): what the eye icon of the patient opens. One query."""
    studies = _sorted_by(filtered_album_studies(series, filters), series, PATIENT_STUDY_SORT)
    return [uid async for uid in studies.values_list('uid', flat=True)[:limit]]


async def album_study_selection(series: QuerySet[Series], filters: StudyFilters) -> list[dict]:
    """Every study of the album page matching ``filters``, with the uids and Orthanc IDs of its ``series``: the "select all"
    of the whole list, past the pages loaded so far.

    What the checkboxes of the rows of ``album_study_rows`` carry, for every page: the Orthanc ID and the patient ID of the
    study, and its series as ``[uid, orthanc_id]`` pairs. In the order of ``filtered_album_studies``. One query.
    """
    studies_queryset = filtered_album_studies(series, filters)
    rows = (
        series.filter(study__in=studies_queryset.values('pk'))
        .order_by('study__patient_id', '-study__date', 'study_id', 'modality', 'description', 'pk')
        .values_list('study_id', 'study__orthanc_id', 'study__patient_id', 'uid', 'orthanc_id')
    )
    studies: dict[int, dict] = {}
    async for study_id, study_orthanc_id, patient_id, uid, orthanc_id in rows:
        study = studies.setdefault(study_id, {'orthanc_id': study_orthanc_id, 'patient_id': patient_id, 'series': []})
        study['series'].append([uid, orthanc_id])
    return list(studies.values())


async def album_study_totals(series: QuerySet[Series], filters: StudyFilters) -> StudyTotals:
    """The number of studies, series and patients of the album page matching ``filters``, and their first and last dates.

    Counted by the database, two queries whatever the number of studies.
    """
    studies_queryset = filtered_album_studies(series, filters)
    totals = await studies_queryset.order_by().aaggregate(
        study_count=Count('pk'),
        patient_count=Count('patient_id', distinct=True, filter=~Q(patient_id='')),
        without_patient_id=Count('pk', filter=Q(patient_id='')),
        first_date=Min('date'),
        last_date=Max('date'),
    )
    series_count = await series.filter(study__in=studies_queryset.values('pk')).acount()
    return StudyTotals(series_count=series_count, **totals)


async def album_study_slice(series: QuerySet[Series], filters: StudyFilters, offset: int, limit: int) -> tuple[list[Study], int]:
    """Studies ``offset`` to ``offset + limit`` of those ``series`` hold that match ``filters``, and how many match in all.

    For the REST API, which pages through the whole list: the order is that of ``filtered_album_studies`` (patient ID,
    latest first), stable from one call to the next. Each study gets ``modalities`` and ``series_count``, those of its
    ``series`` only. Three queries whatever the number of studies.
    """
    studies_queryset = filtered_album_studies(series, filters)
    count = await studies_queryset.acount()
    studies = [study async for study in studies_queryset[offset : offset + limit]]

    modalities_by_study_id: dict[int, list[str]] = defaultdict(list)
    async for study_id, modality in series.filter(study__in=studies).values_list('study_id', 'modality'):
        modalities_by_study_id[study_id].append(modality)
    for study in studies:
        modalities = modalities_by_study_id[study.pk]
        study.series_count = len(modalities)
        study.modalities = sorted({modality for modality in modalities if modality})
    return studies, count


async def album_modalities(series: QuerySet[Series]) -> dict[str, int]:
    """The modalities of ``series`` and how many series have each, by modality: the choices of the modality filter. One query."""
    queryset = series.exclude(modality='').values('modality').annotate(count=Count('pk')).order_by('modality')
    return {row['modality']: row['count'] async for row in queryset}
