"""
QIDO-RS — Query Based on ID for DICOM Objects (PS3.18 §10.6).

Endpoints:
    GET /api/dicomweb/studies                                         search_studies
    GET /api/dicomweb/series                                          search_all_series
    GET /api/dicomweb/studies/<study_uid>/series                      search_series
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/instances  search_instances

All endpoints:
  1. Require a valid Bearer token with can_read=True, or can_read_metadata=True (metadata read access)  (@dicomweb_auth(metadata=True)).
  2. Validate the Accept header (must be application/dicom+json, application/json, or */*).
  3. Validate all query parameters against the QIDO-RS allowlist.
  4. For scoped endpoints: verify the requested study/series is within the token's scope (album, and study if set).
"""

import fnmatch
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing

from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, JsonResponse
from pydicom.datadict import keyword_for_tag

from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.core.services import orthanc
from apps.core.services.concurrency import gather_bounded
from apps.dicomweb import scope_studies
from apps.dicomweb.api.responses import to_dicom_json
from apps.dicomweb.auth import dicomweb_auth
from apps.dicomweb.exceptions import dicomweb_400
from apps.dicomweb.scope_studies import ScopeStudy
from apps.dicomweb.utils import QIDO_FIXED_PARAMS, validate_qido_accept, validate_qido_params, validate_series_in_scope, validate_study_in_scope

logger = logging.getLogger(__name__)

# The attributes a study search can match on the local Study rows and the album's series, without Orthanc: ingestion copied
# them from the instance Orthanc indexed. StudyTime is left out: a TimeField doesn't keep the DICOM text an exact match compares.
LOCAL_STUDY_ATTRIBUTES = frozenset(
    {'StudyInstanceUID', 'StudyDate', 'StudyDescription', 'AccessionNumber', 'PatientID', 'PatientName', 'ModalitiesInStudy', 'NumberOfStudyRelatedSeries'}
)
# The studies a study search first reads from the database when it matches some filters itself (ModalitiesInStudy…), to find
# those of its page; twice as many each time after.
LOCAL_SCAN_SLICE = 500
# The most study IDs one query of such a search lists: below the bound parameters of SQLite (32,766) and PostgreSQL (65,535).
LOCAL_SCAN_MAX_SLICE = 10_000
# The same for a search across series, on the local Series rows and their study. SeriesTime is left out, like StudyTime.
LOCAL_SERIES_ATTRIBUTES = frozenset({'StudyInstanceUID', 'SeriesInstanceUID', 'SeriesDate', 'SeriesDescription', 'Modality'})


@dicomweb_auth(metadata=True)
async def search_studies(request: HttpRequest) -> HttpResponse:
    """
    QIDO-RS — Search for studies (PS3.18 §10.6.1).

    Supported query parameters:
        {attributeID}=value   — match on any DICOM attribute
        includefield          — comma-separated list of attribute IDs to include in response
        fuzzymatching         — true/false, enable fuzzy patient name matching
        limit                 — maximum number of results to return
        offset                — number of results to skip

    The result set is implicitly scoped to the token: its album, narrowed to its study if it has one. Latest study first.
    Without a filter, or with filters on LOCAL_STUDY_ATTRIBUTES only, the database pages the studies and Orthanc is read for
    the studies of the page; any other filter reads every study of the scope from Orthanc. Either way, many studies a call
    (``_orthanc_study_tags``).
    """
    if err := validate_qido_accept(request):
        return err
    if err := validate_qido_params(request):
        return err
    try:
        limit, offset = _parse_pagination(request.GET)
    except ValueError:
        return dicomweb_400('limit and offset must be positive integers')

    qido_filters = _extract_filters(request.GET)
    scope = await request.dicomweb_token.scoped_series()

    if qido_filters.keys() <= LOCAL_STUDY_ATTRIBUTES:
        async with aclosing(_local_candidates(scope, qido_filters, offset, limit)) as candidates:
            page = await _study_page_from_local_rows(candidates, qido_filters, limit)
    else:
        page = await _study_page_from_orthanc(await scope_studies.all_scope_studies(scope), qido_filters, limit, offset)

    return _qido_response([to_dicom_json(info) for info in page])


async def _orthanc_study_tags(studies: list[ScopeStudy]) -> list[dict | None]:
    """The Orthanc tags of each of ``studies``, in their order; None for a study Orthanc no longer has.

    The study tags (MainDicomTags) AND the patient tags (PatientMainDicomTags — Orthanc stores them at the Patient level, not
    Study). Read with one POST /tools/find for many studies (``orthanc.studies_tags``); a study the find leaves out is then
    read alone, a few at a time: Orthanc no longer has it (_unless_lost leaves it out), or it cut the find short (its
    LimitFindResults option), or the local UID is not Orthanc's: the latter two are logged, every search then costing one
    call per such study. Any other Orthanc error fails the search.
    """
    found = await orthanc.studies_tags([(scope_study.study.orthanc_id, scope_study.study.uid) for scope_study in studies])
    if missed := [scope_study.study.orthanc_id for scope_study in studies if scope_study.study.orthanc_id not in found]:
        read_alone = dict(zip(missed, await gather_bounded(_unless_lost(orthanc.study_tags), missed), strict=True))
        if held := sum(tags is not None for tags in read_alone.values()):
            logger.warning(
                "QIDO-RS: %d of %d studies read one by one, left out of the Orthanc find (LimitFindResults below %d, or a local UID that is not Orthanc's)",
                held,
                len(studies),
                orthanc.STUDY_FIND_BATCH,
            )
        found = found | read_alone
    return [found.get(scope_study.study.orthanc_id) for scope_study in studies]


async def _study_page_from_orthanc(studies: list[ScopeStudy], qido_filters: dict[str, str], limit: int, offset: int) -> list[dict]:
    """The page of the studies whose Orthanc tags match ``qido_filters``: every study of the scope is read from Orthanc."""
    orthanc_infos = await _orthanc_study_tags(studies)

    results = []
    for scope_study, orthanc_info in zip(studies, orthanc_infos, strict=True):
        if orthanc_info is None:
            continue
        info = _build_study_qido_result(orthanc_info, scope_study)
        if _matches(info, qido_filters):
            results.append(info)

    results.sort(key=lambda info: (info.get('StudyDate', ''), info.get('StudyTime', ''), info.get('StudyInstanceUID', '')), reverse=True)
    return results[offset : offset + limit]


async def _local_candidates(scope: QuerySet[Series], qido_filters: dict[str, str], offset: int, limit: int) -> AsyncIterator[ScopeStudy]:
    """The studies of the scope whose local rows match ``qido_filters`` (LOCAL_STUDY_ATTRIBUTES only), latest first, from
    the ``offset``-th one on, read from the database as the page asks for them.

    When the database matches every filter (``scope_studies.database_condition``), it also skips the first ``offset``
    studies and reads the page only. Otherwise the IDs of the studies it matched are read in order (one light query), then
    their rows a slice at a time, the filters it left matched here: the slices double from LOCAL_SCAN_SLICE studies, so that
    a search whose page is found in the first studies stays fast, and one matching few studies, or none, still reads the
    rows of the album in a few queries (never more than LOCAL_SCAN_MAX_SLICE IDs a query).
    """
    condition, in_python = scope_studies.database_condition(scope, qido_filters)
    studies = scope_studies.ordered_studies(scope).filter(condition)
    if not in_python:
        position = offset
        while page := await scope_studies.with_series(scope, [study async for study in studies[position : position + limit]]):
            position += len(page)
            for scope_study in page:
                yield scope_study
        return

    study_ids = [study_id async for study_id in studies.values_list('pk', flat=True)]
    skip, start, size = offset, 0, max(limit, LOCAL_SCAN_SLICE)
    while start < len(study_ids):
        chunk = await scope_studies.by_ids(scope, study_ids[start : start + size])
        start, size = start + size, min(2 * size, LOCAL_SCAN_MAX_SLICE)
        for scope_study in chunk:
            if not _matches(_local_study_tags(scope_study), in_python):
                continue
            if skip:
                skip -= 1
                continue
            yield scope_study


async def _study_page_from_local_rows(candidates: AsyncIterator[ScopeStudy], qido_filters: dict[str, str], limit: int) -> list[dict]:
    """The page of ``candidates`` (``_local_candidates``): Orthanc is read for the studies of the page only, not for every
    study of the scope.

    Same order as ``_study_page_from_orthanc``, on the local date, time and UID. A study of the page that Orthanc no longer
    has (_unless_lost), or whose Orthanc tags no longer match (changed in Orthanc after its ingestion), gives its place to
    the next one: a page is short only when it is the last.
    """
    page = []
    while len(page) < limit:
        batch = [scope_study async for scope_study in _first(candidates, limit - len(page))]
        if not batch:
            break
        orthanc_infos = await _orthanc_study_tags(batch)
        for scope_study, orthanc_info in zip(batch, orthanc_infos, strict=True):
            if orthanc_info is None:
                continue
            info = _build_study_qido_result(orthanc_info, scope_study)
            if _matches(info, qido_filters):
                page.append(info)
    return page


async def _first[T](iterator: AsyncIterator[T], count: int) -> AsyncIterator[T]:
    """The next ``count`` items of ``iterator`` at most; the rest stays in it."""
    for _ in range(count):
        try:
            yield await anext(iterator)
        except StopAsyncIteration:
            return


def _local_study_tags(scope_study: ScopeStudy) -> dict:
    """The LOCAL_STUDY_ATTRIBUTES of a study, from its row and the album's series: what Orthanc would answer, a blank field
    standing for an absent tag."""
    study = scope_study.study
    return {
        'StudyInstanceUID': study.uid,
        'StudyDate': study.date.strftime('%Y%m%d') if study.date else '',
        'StudyDescription': study.description,
        'AccessionNumber': study.accession_number,
        'PatientID': study.patient_id,
        'PatientName': study.patient_name,
        **_album_aggregates(scope_study),
    }


@dicomweb_auth(metadata=True)
async def search_all_series(request: HttpRequest) -> HttpResponse:
    """
    QIDO-RS — Search for series, across studies (PS3.18 §10.6.1, resource ``{service}/series``).

    Supported query parameters: same as search_studies, ``StudyInstanceUID`` included.

    Every series in the scope of the token, each with the Study Instance UID it belongs to (required at the root level).
    Ordered by study (UID), then as Orthanc lists the series of the study. Without a filter, or with filters on
    LOCAL_SERIES_ATTRIBUTES only, Orthanc is read for the studies holding the series of the page; any other filter reads
    every study of the scope from Orthanc. A few calls at a time (``gather_bounded``); a study Orthanc no longer has is left
    out (``_unless_lost``).
    """
    if err := validate_qido_accept(request):
        return err
    if err := validate_qido_params(request):
        return err
    try:
        limit, offset = _parse_pagination(request.GET)
    except ValueError:
        return dicomweb_400('limit and offset must be positive integers')

    qido_filters = _extract_filters(request.GET)

    scope = await request.dicomweb_token.scoped_series()
    scope_series_by_study: dict[Study, list[Series]] = defaultdict(list)
    async for series in scope.select_related('study').order_by('study__uid'):
        scope_series_by_study[series.study].append(series)

    if qido_filters.keys() <= LOCAL_SERIES_ATTRIBUTES:
        page = await _series_page_from_local_rows(scope_series_by_study, qido_filters, limit, offset)
    else:
        page = await _series_page_from_orthanc(scope_series_by_study, qido_filters, limit, offset)

    return _qido_response([to_dicom_json(tags) for tags in page])


async def _series_page_from_orthanc(scope_series_by_study: dict[Study, list[Series]], qido_filters: dict[str, str], limit: int, offset: int) -> list[dict]:
    """The page of the series whose Orthanc tags match ``qido_filters``: one Orthanc call per study of the scope."""
    studies = list(scope_series_by_study)
    orthanc_series_by_study = await gather_bounded(_unless_lost(orthanc.series_of_study), [study.orthanc_id for study in studies])

    results = []
    for study, orthanc_series in zip(studies, orthanc_series_by_study, strict=True):
        scope_orthanc_ids = {series.orthanc_id for series in scope_series_by_study[study]}
        results.extend(_series_qido_results(study, orthanc_series, scope_orthanc_ids, qido_filters))
    return results[offset : offset + limit]


async def _series_page_from_local_rows(scope_series_by_study: dict[Study, list[Series]], qido_filters: dict[str, str], limit: int, offset: int) -> list[dict]:
    """The page of the series whose local rows match ``qido_filters`` (LOCAL_SERIES_ATTRIBUTES only): Orthanc is read for the
    studies holding the series of the page only, not for every study of the scope.

    Same order as ``_series_page_from_orthanc``. The series of the earlier pages are counted on the local rows, so that the
    page starts at the right study, and at the right series of that study. A study of the page that Orthanc no longer has
    (_unless_lost), or a series whose Orthanc tags no longer match (changed in Orthanc after its ingestion), gives its place
    to the next series: a page is short only when it is the last.
    """
    # The studies holding a matching series, each with the Orthanc IDs of those series.
    candidates = []
    for study, scope_series in scope_series_by_study.items():
        if matching_orthanc_ids := {series.orthanc_id for series in scope_series if _matches(_local_series_tags(study, series), qido_filters)}:
            candidates.append((study, matching_orthanc_ids))

    # The first study of the page, and how many of its series the earlier pages hold.
    position, skip = 0, offset
    while position < len(candidates) and skip >= len(candidates[position][1]):
        skip -= len(candidates[position][1])
        position += 1

    page = []
    while len(page) < limit and position < len(candidates):
        # Enough studies to fill the rest of the page, as counted on the local rows.
        batch, needed = [], skip + limit - len(page)
        while position < len(candidates) and needed > 0:
            batch.append(candidates[position])
            needed -= len(candidates[position][1])
            position += 1
        orthanc_series_by_study = await gather_bounded(_unless_lost(orthanc.series_of_study), [study.orthanc_id for study, _ in batch])
        for (study, matching_orthanc_ids), orthanc_series in zip(batch, orthanc_series_by_study, strict=True):
            page.extend(_series_qido_results(study, orthanc_series, matching_orthanc_ids, qido_filters)[skip:])
            skip = 0
    return page[:limit]


def _series_qido_results(study: Study, orthanc_series: list[dict] | None, scope_orthanc_ids: set[str], qido_filters: dict[str, str]) -> list[dict]:
    """The QIDO results of the series of ``study`` that Orthanc lists (``orthanc_series``, None when it no longer has the
    study), among ``scope_orthanc_ids``, whose Orthanc tags match ``qido_filters``; in Orthanc's order."""
    results = []
    for series in orthanc_series or []:
        # Only the series of the scope: Orthanc lists every series of the study, those of other albums included.
        if series['ID'] not in scope_orthanc_ids:
            continue
        tags = {'StudyInstanceUID': study.uid, **series['MainDicomTags']}
        tags['NumberOfSeriesRelatedInstances'] = len(series.get('Instances', []))
        if _matches(tags, qido_filters):
            results.append(tags)
    return results


def _local_series_tags(study: Study, series: Series) -> dict:
    """The LOCAL_SERIES_ATTRIBUTES of a series, from its row and its study's: what Orthanc would answer, a blank field
    standing for an absent tag."""
    return {
        'StudyInstanceUID': study.uid,
        'SeriesInstanceUID': series.uid,
        'SeriesDate': series.date.strftime('%Y%m%d') if series.date else '',
        'SeriesDescription': series.description,
        'Modality': series.modality,
    }


@dicomweb_auth(metadata=True)
async def search_series(request: HttpRequest, study_uid: str) -> HttpResponse:
    """
    QIDO-RS — Search for series within a study (PS3.18 §10.6.2).

    Path parameters:
        study_uid — DICOM StudyInstanceUID (e.g. 1.2.840.10008.5.1.4.1.1.2)

    Supported query parameters: same as search_studies.

    The study must exist and have at least one series linked to the token's album.
    """
    if err := validate_qido_accept(request):
        return err
    if err := validate_qido_params(request):
        return err
    if err := await validate_study_in_scope(study_uid, request.dicomweb_token):
        return err

    try:
        limit, offset = _parse_pagination(request.GET)
    except ValueError:
        return dicomweb_400('limit and offset must be positive integers')

    qido_filters = _extract_filters(request.GET)

    study = await Study.objects.aget(uid=study_uid)

    # A single Orthanc call: GET /studies/{id}/series returns the DETAILED
    # list of series (ID, MainDicomTags, Instances), not just IDs.
    orthanc_series = await orthanc.series_of_study(study.orthanc_id)
    visible_orthanc_ids = set()
    scope = await request.dicomweb_token.scoped_series()
    visible_series_orthanc_ids_qs = scope.filter(study=study).values_list('orthanc_id', flat=True)

    async for orthanc_id in visible_series_orthanc_ids_qs:
        visible_orthanc_ids.add(orthanc_id)

    results = []
    for series in orthanc_series:
        if series['ID'] not in visible_orthanc_ids:
            continue
        tags = dict(series['MainDicomTags'])
        tags['NumberOfSeriesRelatedInstances'] = len(series.get('Instances', []))
        if not _matches(tags, qido_filters):
            continue

        results.append(tags)

    page = results[offset : offset + limit]
    return _qido_response([to_dicom_json(tags) for tags in page])


@dicomweb_auth(metadata=True)
async def search_instances(request: HttpRequest, study_uid: str, series_uid: str) -> HttpResponse:
    """
    QIDO-RS — Search for instances within a series (PS3.18 §10.6.3).

    Path parameters:
        study_uid  — DICOM StudyInstanceUID
        series_uid — DICOM SeriesInstanceUID

    Supported query parameters: same as search_studies.

    Both the study and series must exist and be linked to the token's album.
    """
    if err := validate_qido_accept(request):
        return err
    if err := validate_qido_params(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err

    try:
        limit, offset = _parse_pagination(request.GET)
    except ValueError:
        return dicomweb_400('limit and offset must be positive integers')

    qido_filters = _extract_filters(request.GET)

    series = await Series.objects.aget(uid=series_uid)

    orthanc_instances = await orthanc.series_instances(series.orthanc_id)

    results = []
    for instance in orthanc_instances:
        tags = dict(instance['MainDicomTags'])
        if not _matches(tags, qido_filters):
            continue
        results.append(tags)

    page = results[offset : offset + limit]
    return _qido_response([to_dicom_json(tags) for tags in page])


def _unless_lost[R](fetch: Callable[[str], Awaitable[R]]) -> Callable[[str], Awaitable[R | None]]:
    """``fetch`` of a study by its Orthanc ID, or None, logged, when Orthanc no longer has it (deleted outside Isengard).

    The searches across the studies of the scope leave such a study out instead of failing whole: one lost study would
    otherwise hide all the others (404). An outage or a refusal of Orthanc (503, 502) still fails the search.
    manage.py check_orthanc_sync lists what Orthanc no longer has.
    """

    async def fetch_unless_lost(study_orthanc_id: str) -> R | None:
        try:
            return await fetch(study_orthanc_id)
        except orthanc.OrthancNotFound:
            logger.warning("QIDO-RS: study '%s' is in Isengard but no longer in Orthanc, left out of the search", study_orthanc_id)
            return None

    return fetch_unless_lost


def _extract_filters(params) -> dict[str, str]:
    """
    Extract DICOM attribute filters from the QIDO query parameters.

    Fixed parameters (limit, offset...) are discarded. Tags given in
    hexadecimal form ("00100020") are normalized to their keyword
    ("PatientID") so that matching works on a single canonical form.
    """
    filters = {}
    for name, value in params.items():
        if name in QIDO_FIXED_PARAMS:
            continue
        if len(name) == 8 and all(c in '0123456789abcdefABCDEF' for c in name):
            name = keyword_for_tag(int(name, 16)) or name
        filters[name] = value
    return filters


def _parse_pagination(params) -> tuple[int, int]:
    """Parse the limit/offset QIDO parameters. Raises ValueError if invalid."""
    limit = int(params.get('limit', 100))
    offset = int(params.get('offset', 0))
    if limit <= 0 or offset < 0:
        raise ValueError
    return limit, offset


def _matches(tags: dict, filters: dict[str, str]) -> bool:
    """
    Apply the QIDO filters to a dict of tags {keyword: value}.

    Supported semantics (basic version):
      - strict equality
      - wildcards * and ? (case-insensitive)
      - date range "YYYYMMDD-YYYYMMDD" on *Date attributes
      - a multi-valued attribute (a list: ModalitiesInStudy) matches when one of its values matches one of the values
        asked for, separated by backslashes: ModalitiesInStudy=CT, or CT\\MR (PS3.4 C.2.2.2)
    Fuzzy matching is not supported (the standard allows ignoring it).
    """
    for keyword, expected in filters.items():
        actual = tags.get(keyword, '')
        if isinstance(actual, list):
            if not any(_value_matches(keyword, str(value), wanted) for value in actual for wanted in expected.split('\\')):
                return False
        elif not _value_matches(keyword, str(actual), expected):
            return False
    return True


def _value_matches(keyword: str, actual: str, expected: str) -> bool:
    if keyword.endswith('Date') and '-' in expected:
        start, _, end = expected.partition('-')
        return not ((start and actual < start) or (end and actual > end))
    if '*' in expected or '?' in expected:
        return fnmatch.fnmatchcase(actual.upper(), expected.upper())
    return actual == expected


def _build_study_qido_result(orthanc_info: dict, scope_study: ScopeStudy) -> dict:
    """
    Build the QIDO result for a study: DICOM tags from Orthanc,
    aggregates recomputed from the album's series.

    Important guarantee: ModalitiesInStudy and NumberOfStudyRelatedSeries
    reflect only the series visible in the album, never the full total
    present in Orthanc.
    """
    # Merge patient tags + study tags (patient tags live in
    # PatientMainDicomTags, see _orthanc_study_tags).
    info = {
        **orthanc_info.get('PatientMainDicomTags', {}),
        **orthanc_info.get('MainDicomTags', {}),
    }

    # Aggregates at the album scale, NOT the full Orthanc scope.
    info.update(_album_aggregates(scope_study))
    return info


def _album_aggregates(scope_study: ScopeStudy) -> dict:
    return {'ModalitiesInStudy': sorted(set(scope_study.modalities)), 'NumberOfStudyRelatedSeries': len(scope_study.modalities)}


def _qido_response(results: list[dict]) -> HttpResponse:
    """
    Build the HTTP response for a QIDO-RS endpoint.

    Returns 200 with a JSON array of DICOM+JSON datasets,
    or 204 No Content if there are no results (PS3.18 §10.6.2).
    """
    if not results:
        return HttpResponse(status=204)
    return JsonResponse(results, safe=False, content_type='application/dicom+json')
