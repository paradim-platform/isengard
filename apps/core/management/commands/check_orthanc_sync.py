"""Report the studies and series Isengard lists that Orthanc no longer holds. Read-only: nothing is changed, neither here
nor in Orthanc.

Orthanc is the source of truth and sends Isengard no notification: a study deleted from Orthanc (Orthanc Explorer, a
script, a lost volume) stays listed in its albums, and its thumbnails, viewer and downloads then fail. This command finds
those rows so that an administrator can decide what to do: restore the data in Orthanc, or remove the series from
their albums. It prints identifiers only (UIDs, Orthanc IDs, album IDs), never patient data, since its output may reach
the logs.

Exits with an error when a study or series is missing, so that a scheduled run is reported as failed.

With ``--reconcile``, the command first sets the counters Isengard keeps for each series (``Series.instance_count``,
``size_bytes``, DB-03) to what Orthanc says, for ``--batch`` series never checked or checked more than ``--older-than``
days ago, oldest first; with ``--all``, for every series, batch after batch (once, after the deployment of DB-03). Local
writes only: nothing changes in Orthanc.
"""

from datetime import timedelta

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q
from django.utils import timezone

from apps.albums.models.album import Album
from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.core.services import counters, orthanc


class Command(BaseCommand):
    help = 'Report the studies and series of Isengard that Orthanc no longer holds (read-only).'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=50, help='Missing series and studies listed at most (default 50); the counts are always complete.')
        parser.add_argument('--reconcile', action='store_true', help="First set the series' instance and size counters to what Orthanc says.")
        parser.add_argument('--batch', type=int, default=500, help='Series reconciled per batch (default 500).')
        parser.add_argument('--older-than', type=int, default=7, help='Reconcile the series checked more than this many days ago, and those never checked (default 7).')
        parser.add_argument('--all', action='store_true', help='Reconcile every series, batch after batch.')

    def handle(self, *args, limit: int, reconcile: bool, batch: int, older_than: int, all: bool, **options):  # noqa: A002 (the --all option)
        if reconcile:
            self._reconcile(batch, None if all else timedelta(days=older_than))
        # Isengard first, then Orthanc: ingestion stores in Orthanc before creating the rows, so a row read here is
        # already in the Orthanc listing read afterwards, even while an upload runs.
        local_series = list(Series.objects.values_list('pk', 'orthanc_id', 'uid').order_by('uid'))
        local_studies = list(Study.objects.values_list('orthanc_id', 'uid').order_by('uid'))
        held_series_ids = set(Album.series.through.objects.values_list('series_id', flat=True))
        try:
            orthanc_series = set(async_to_sync(orthanc.all_series_ids)())
            orthanc_studies = set(async_to_sync(orthanc.all_study_ids)())
        except orthanc.OrthancError as exc:
            raise CommandError(f'Orthanc could not be read: {exc}') from exc

        missing_series = [(pk, orthanc_id, uid) for pk, orthanc_id, uid in local_series if orthanc_id not in orthanc_series]
        missing_studies = [(orthanc_id, uid) for orthanc_id, uid in local_studies if orthanc_id not in orthanc_studies]
        unmanaged = len(orthanc_series - {orthanc_id for _, orthanc_id, _ in local_series})

        self.stdout.write(f'Orthanc: {len(orthanc_studies)} studies, {len(orthanc_series)} series. Isengard: {len(local_studies)} studies, {len(local_series)} series.')
        self._report_series(missing_series, limit)
        self._report_studies(missing_studies, limit)
        orphans = sum(1 for pk, _, _ in local_series if pk not in held_series_ids)
        self.stdout.write(f'Series of Isengard held by no album: {orphans}.')
        # Not an error: Orthanc may hold data Isengard does not manage (other applications, direct C-STORE).
        self.stdout.write(f'Series of Orthanc that Isengard does not list: {unmanaged}.')

        if missing_series or missing_studies:
            raise CommandError(f'{len(missing_series)} series and {len(missing_studies)} studies of Isengard are missing from Orthanc.')
        self.stdout.write(self.style.SUCCESS('Every study and series of Isengard is in Orthanc.'))

    def _report_series(self, missing: list[tuple[int, str, str]], limit: int) -> None:
        self.stdout.write(f'Series missing from Orthanc: {len(missing)}.')
        shown = missing[:limit]
        albums: dict[int, list[str]] = {}
        for series_id, album_id in (
            Album.series.through.objects.filter(series_id__in=[pk for pk, _, _ in shown]).values_list('series_id', 'album__album_id').order_by('album__album_id')
        ):
            albums.setdefault(series_id, []).append(album_id)
        for pk, orthanc_id, uid in shown:
            self.stdout.write(f'  {uid} (Orthanc {orthanc_id}), albums: {", ".join(albums.get(pk, [])) or "none"}')
        self._more(len(missing), limit)

    def _report_studies(self, missing: list[tuple[str, str]], limit: int) -> None:
        self.stdout.write(f'Studies missing from Orthanc: {len(missing)}.')
        for orthanc_id, uid in missing[:limit]:
            self.stdout.write(f'  {uid} (Orthanc {orthanc_id})')
        self._more(len(missing), limit)

    def _more(self, count: int, limit: int) -> None:
        if count > limit:
            self.stdout.write(f'  … and {count - limit} more (--limit).')

    def _reconcile(self, batch: int, older_than: timedelta | None) -> None:
        """Reconciles the counters of the series due, ``batch`` at a time: every series when ``older_than`` is None, else one batch
        of the series never checked or checked before ``older_than`` ago, oldest first."""
        started = timezone.now()
        due = Series.objects.filter(Q(counters_synced_at__isnull=True) | Q(counters_synced_at__lt=started - (older_than or timedelta(0))))
        due = due.order_by(F('counters_synced_at').asc(nulls_first=True), 'pk').only('pk', 'orthanc_id')
        done = failed = 0
        while True:
            # A reconciled series is stamped after ``started``: it leaves ``due``, and the next batch starts after it.
            series = list(due[:batch])
            if not series:
                break
            results = async_to_sync(counters.reconcile)(series)
            failed_batch = sum(1 for result in results.values() if isinstance(result, orthanc.OrthancError))
            done += len(series) - failed_batch
            failed += failed_batch
            if older_than is not None or failed_batch == len(series):
                # One batch per scheduled run; and a batch where Orthanc described nothing would come back unchanged.
                break
            # A series Orthanc could not describe stays due: skip it in the next batches.
            due = due.exclude(pk__in=[pk for pk, result in results.items() if isinstance(result, orthanc.OrthancError)])
        self.stdout.write(f'Counters reconciled with Orthanc: {done} series, {failed} that Orthanc could not describe.')
