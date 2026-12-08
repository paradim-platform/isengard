"""The studies of a QIDO-RS study search, read from Isengard's database: those having a series in the scope of the token, in
the order of the search, filtered and cut in pages by the database wherever it matches exactly as the search does.

An album can hold a hundred thousand studies: the search reads the rows of its page, never every series of the scope (each
built as an object, then grouped in Python, which took seconds before the first study was read from Orthanc).
"""

import operator
import re
from dataclasses import dataclass
from datetime import datetime
from functools import reduce

from django.db import connection
from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet
from django.db.models.functions import Collate

from apps.core.models import Series, Study

# The attributes of LOCAL_STUDY_ATTRIBUTES matched as text, by the Study column holding them.
TEXT_COLUMNS = {
    'StudyInstanceUID': 'uid',
    'StudyDescription': 'description',
    'AccessionNumber': 'accession_number',
    'PatientID': 'patient_id',
    'PatientName': 'patient_name',
}
_DICOM_DATE = re.compile(r'\d{8}')


@dataclass(frozen=True)
class ScopeStudy:
    """A study of the scope, with the modality of each of its series the scope holds (the album's series, not Orthanc's)."""

    study: Study
    modalities: list[str]


def ordered_studies(scope: QuerySet[Series]) -> QuerySet[Study]:
    """The studies having a series in ``scope``, latest first: StudyDate, then StudyTime, then StudyInstanceUID, each
    descending, a study without a date or a time after those with one.

    The order ``qido._study_page_from_orthanc`` sorts the Orthanc tags in, as text: the dates and times of the rows compare as
    their DICOM text does, and the UIDs byte by byte (``COLLATE "C"`` on PostgreSQL, whose locale would skip the dots).
    """
    uid = Collate(F('uid'), 'C') if connection.vendor == 'postgresql' else F('uid')
    return Study.objects.filter(pk__in=scope.values('study_id')).order_by(F('date').desc(nulls_last=True), F('time').desc(nulls_last=True), uid.desc())


def database_condition(scope: QuerySet[Series], qido_filters: dict[str, str]) -> tuple[Q, dict[str, str]]:
    """``qido_filters`` (LOCAL_STUDY_ATTRIBUTES only) as a condition on the Study rows, and the filters it leaves to Python.

    The condition matches as ``qido._matches`` does on ``qido._local_study_tags``: a value exactly, case included; with ``*``
    or ``?``, a pattern of the whole value, case ignored; a StudyDate range ``YYYYMMDD-YYYYMMDD`` (either bound may be left
    out) on the text of the date, a study without a date matching only a range without a start; ModalitiesInStudy on the
    modalities of the study's series in ``scope``, one of them matching one of the values asked for; NumberOfStudyRelatedSeries
    on the number of those series. Left to Python, as the database would not match them exactly the same: a pattern holding
    ``[`` (a set of characters for fnmatch), a StudyDate pattern or a range whose bound is not a date, and a pattern of
    NumberOfStudyRelatedSeries.
    """
    condition = Q()
    in_python = {}
    for keyword, expected in qido_filters.items():
        if keyword == 'StudyDate':
            column_condition = _date_condition(expected)
        elif keyword in TEXT_COLUMNS:
            column_condition = _text_condition(TEXT_COLUMNS[keyword], expected)
        elif keyword == 'ModalitiesInStudy':
            column_condition = _modalities_condition(scope, expected)
        elif keyword == 'NumberOfStudyRelatedSeries':
            column_condition = _series_count_condition(scope, expected)
        else:
            column_condition = None
        if column_condition is None:
            in_python[keyword] = expected
        else:
            condition &= column_condition
    return condition, in_python


def _text_condition(column: str, expected: str) -> Q | None:
    if '*' not in expected and '?' not in expected:
        return Q(**{column: expected})
    if '[' in expected:
        return None
    pattern = ''.join('.*' if char == '*' else '.' if char == '?' else re.escape(char) for char in expected)
    return Q(**{f'{column}__iregex': f'^{pattern}$'})


def _modalities_condition(scope: QuerySet[Series], expected: str) -> Q | None:
    """One of the study's series in ``scope`` has one of the modalities of ``expected`` (separated by backslashes)."""
    modality_conditions = [_text_condition('modality', wanted) for wanted in expected.split('\\')]
    if None in modality_conditions:
        return None
    return Q(Exists(scope.filter(study_id=OuterRef('pk')).filter(reduce(operator.or_, modality_conditions))))


def _series_count_condition(scope: QuerySet[Series], expected: str) -> Q | None:
    """The study has ``expected`` series in ``scope``: a number written as Python writes it, or no study."""
    if '*' in expected or '?' in expected:
        return None
    if not (expected.isascii() and expected.isdigit() and str(int(expected)) == expected):
        return Q(pk__in=[])
    # One grouped query over the scope, not one count per study.
    return Q(pk__in=scope.order_by().values('study_id').annotate(count=Count('pk')).filter(count=int(expected)).values('study_id'))


def _date_condition(expected: str) -> Q | None:
    if '*' in expected or '?' in expected:
        return None
    if '-' not in expected:
        if not expected:
            return Q(date__isnull=True)
        # A value that is not a date matches no study: none has it as the text of its date.
        return Q(date=day) if (day := _dicom_date(expected)) else Q(pk__in=[])
    start, _, end = expected.partition('-')
    if (start and not (start_day := _dicom_date(start))) or (end and not (end_day := _dicom_date(end))):
        return None
    condition = Q()
    if start:
        condition &= Q(date__gte=start_day)
    if end:
        # The text of a missing date is '', before any end: such a study matches a range without a start.
        condition &= Q(date__lte=end_day) if start else Q(date__lte=end_day) | Q(date__isnull=True)
    return condition


def _dicom_date(value: str):
    """The date of ``YYYYMMDD``, or None for any other text, whose comparison as text would not be the dates'."""
    if not _DICOM_DATE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, '%Y%m%d').date()
    except ValueError:
        return None


async def with_series(scope: QuerySet[Series], studies: list[Study]) -> list[ScopeStudy]:
    """``studies``, in their order, each with its series in ``scope``: one query, which lists their IDs (a page or a slice)."""
    modalities: dict[int, list[str]] = {study.pk: [] for study in studies}
    async for study_id, modality in scope.filter(study_id__in=list(modalities)).values_list('study_id', 'modality'):
        modalities[study_id].append(modality)
    return [ScopeStudy(study, modalities[study.pk]) for study in studies]


async def by_ids(scope: QuerySet[Series], study_ids: list[int]) -> list[ScopeStudy]:
    """The studies of ``study_ids``, in that order, each with its series in ``scope``: two queries, which list the IDs."""
    studies = {study.pk: study async for study in Study.objects.filter(pk__in=study_ids)}
    return await with_series(scope, [studies[study_id] for study_id in study_ids if study_id in studies])


async def all_scope_studies(scope: QuerySet[Series]) -> list[ScopeStudy]:
    """Every study of ``scope``, with its series in it: two queries, the series read as (study, modality) pairs only."""
    modalities: dict[int, list[str]] = {}
    async for study_id, modality in scope.values_list('study_id', 'modality'):
        modalities.setdefault(study_id, []).append(modality)
    return [ScopeStudy(study, modalities[study.pk]) async for study in Study.objects.filter(pk__in=scope.values('study_id'))]
