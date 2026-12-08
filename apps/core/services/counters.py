"""The counters of a series' instances as known to Isengard (DB-03): ``Series.instance_count``, ``size_bytes``,
``last_instance_at``, ``counters_synced_at``.

Orthanc stays the source of truth (decision D-02 of docs/roadmap-2026-11-analyse-optimisations.md): these columns are a
cache of what Orthanc holds, so that a page can show a number of instances or a size without one Orthanc call per series.

- Each instance an ingestion has just stored (Orthanc answered ``Success``, not ``AlreadyStored``) adds one instance and the
  size of its file (``record_stored_instance``).
- A reconciliation sets them to what Orthanc says (``/series/{id}/statistics``) and stamps ``counters_synced_at``
  (``reconcile``): the nightly ``check_orthanc_sync --reconcile``, and any page that had to ask Orthanc anyway.

They can drift when Orthanc receives or loses instances outside of Isengard (a direct C-STORE, a deletion in Orthanc
Explorer): the next reconciliation corrects them. A series never reconciled (``counters_synced_at`` None, e.g. every series
right after the migration) may lack the instances Orthanc held before Isengard knew it: readers ask Orthanc for those
(``needs_orthanc``). Nothing here writes to Orthanc.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import F
from django.utils import timezone

from apps.core.models.series import Series
from apps.core.services import orthanc
from apps.core.services.concurrency import gather_bounded

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SeriesCounters:
    instance_count: int
    size_bytes: int


def needs_orthanc(series: Series) -> bool:
    """Whether the counters of ``series`` were never checked against Orthanc: then only Orthanc can tell."""
    return series.counters_synced_at is None


async def record_stored_instance(series_id: int, size: int) -> None:
    """An ingestion has just stored a new instance of the series in Orthanc: one instance more, ``size`` bytes more. Atomic,
    concurrent ingestions of the same series each add theirs."""
    await Series.objects.filter(pk=series_id).aupdate(instance_count=F('instance_count') + 1, size_bytes=F('size_bytes') + size, last_instance_at=timezone.now())


def counters_from_statistics(statistics: dict) -> SeriesCounters:
    """The counters in Orthanc's ``/series/{id}/statistics``. DicomDiskSize: the DICOM files only; DiskSize, of older Orthanc
    versions, also counts their attachments."""
    return SeriesCounters(
        instance_count=int(statistics.get('CountInstances', 0)),
        size_bytes=int(statistics.get('DicomDiskSize', statistics.get('DiskSize', 0))),
    )


async def save_reconciled(series_id: int, counters: SeriesCounters) -> None:
    """Writes the counters Orthanc gave for the series, now checked."""
    await Series.objects.filter(pk=series_id).aupdate(instance_count=counters.instance_count, size_bytes=counters.size_bytes, counters_synced_at=timezone.now())


async def reconcile(series: Iterable[Series]) -> dict[int, SeriesCounters | orthanc.OrthancError]:
    """Reads the statistics of each of ``series`` in Orthanc (a few at a time, ``gather_bounded``) and saves them.

    Returns, by series pk, the counters saved or the Orthanc error that prevented reading them (the series is then left as
    it was: an outage never resets a counter). A series Orthanc no longer holds is reported by ``check_orthanc_sync``.
    """
    series = list(series)

    async def fetch(one: Series) -> SeriesCounters | orthanc.OrthancError:
        try:
            counters = counters_from_statistics(await orthanc.series_statistics(one.orthanc_id))
        except orthanc.OrthancError as exc:
            return exc
        await save_reconciled(one.pk, counters)
        return counters

    results = await gather_bounded(fetch, series)
    if failures := [result for result in results if isinstance(result, orthanc.OrthancError)]:
        # One line for the whole batch: with Orthanc down, a line per series would flood the logs.
        logger.warning('Orthanc could not describe %d of %d series to reconcile (first error: %s)', len(failures), len(series), failures[0])
    return {one.pk: result for one, result in zip(series, results, strict=True)}
