"""The storage an album takes in Orthanc: the size of the DICOM files of its series and their number of instances.

Summed in SQL from the counters Isengard keeps for each series (``Series.size_bytes``, ``instance_count``, DB-03), once they
were checked against Orthanc. A series never checked (``counters_synced_at`` None, e.g. right after the migration) is asked
to Orthanc (``/series/{id}/statistics``, a few series at a time), and its counters saved as checked: the next visit no
longer asks Orthanc for it. The nightly ``check_orthanc_sync --reconcile`` keeps the checked counters in step with Orthanc.
"""

from dataclasses import dataclass
from datetime import datetime

from django.db.models import Min, QuerySet, Sum

from apps.core.models.series import Series
from apps.core.services import counters, orthanc


@dataclass(frozen=True)
class AlbumStorage:
    # Bytes of the DICOM files of the series known.
    size: int
    instance_count: int
    # Series Orthanc could not describe (missing, or Orthanc failing): left out of the totals.
    unavailable_count: int
    # The oldest check against Orthanc of the counters summed (None when Orthanc described every series just now).
    checked_at: datetime | None = None


async def album_storage(series: QuerySet[Series]) -> AlbumStorage:
    """The storage of ``series`` (an album's ``series_scope``). A series Orthanc fails to describe is counted apart, without
    failing the whole: the page still shows the size of the others. Two queries, plus one Orthanc call per series never checked."""
    checked = await series.filter(counters_synced_at__isnull=False).aaggregate(size=Sum('size_bytes'), instances=Sum('instance_count'), checked_at=Min('counters_synced_at'))
    unchecked = [one async for one in series.filter(counters_synced_at__isnull=True).only('pk', 'orthanc_id')]
    reconciled = (await counters.reconcile(unchecked)).values() if unchecked else []
    described = [result for result in reconciled if not isinstance(result, orthanc.OrthancError)]
    return AlbumStorage(
        size=(checked['size'] or 0) + sum(result.size_bytes for result in described),
        instance_count=(checked['instances'] or 0) + sum(result.instance_count for result in described),
        unavailable_count=len(reconciled) - len(described),
        checked_at=checked['checked_at'],
    )
