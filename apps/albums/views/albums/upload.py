"""The web upload of DICOM files (and ZIP archives of them) into an album.

The browser sends the files chosen in batches (FEAT-01, ``apps/albums/static/albums/upload.js``): a few requests at once,
all with the same ``X-Upload-ID`` and an ``X-Upload-Batch: i/n`` header, each answered in JSON, then asks for the report
(``upload_finish``). A batch lost on the network is sent again; what the batches stored stays, even if the page closes.
A request without ``X-Upload-Batch`` (one request for every file: ``UPLOAD_BATCHING`` off, scripts, tests) is answered with
the report itself, as before.

Every instance goes through ``apps.core.services.ingestion.ingest_instance``, a few at once (``ingest_each``, PERF-11).
Cancelling unlinks, from the album only, the series this upload linked to it; the instances stay in Orthanc.
"""

import asyncio
import logging
import uuid
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import BinaryIO

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.upload_job import UploadJob
from apps.albums.services import thumbnails
from apps.albums.services.access import get_album_for
from apps.albums.services.removal import remove_series
from apps.core.models.series import Series
from apps.core.services import orthanc
from apps.core.services.ingestion import ingest_each, ingest_instance, temporary_file

logger = logging.getLogger(__name__)

# The form fields of the file inputs of the album page, by ``source``.
SOURCE_FIELDS = {'drop': 'drop-dicom-input', 'file': 'file-dicom-input', 'dir': 'dir-dicom-input'}


async def upload_is_cancelled(upload_id) -> bool:
    return await UploadJob.objects.filter(upload_id=upload_id, cancelled=True).aexists()


def _upload_id(raw: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except (TypeError, ValueError, AttributeError):
        return None


async def _job_of(user, album: Album, upload_id: uuid.UUID) -> UploadJob:
    """The job of ``upload_id``, created by its first batch; another user's or another album's is refused (403)."""
    job, created = await UploadJob.objects.aget_or_create(upload_id=upload_id, defaults={'album': album, 'user': user})
    if not created and (job.album_id != album.pk or job.user_id != user.pk):
        raise PermissionDenied
    return job


async def upload_progress(request: HttpRequest, album_id: str, upload_id: str) -> JsonResponse:
    """The progress of the user's upload, all batches together: files received, processed, stored, failed."""
    user = await request.auser()
    upload_uuid = _upload_id(upload_id)
    if upload_uuid is None:
        return JsonResponse({'error': 'Invalid upload ID'}, status=400)
    job = await UploadJob.objects.filter(upload_id=upload_uuid, album__album_id=album_id, user=user).afirst()
    if job is None:
        return JsonResponse({'status': 'waiting', 'percent': 0, 'total': 0, 'processed': 0, 'failed': 0})
    return JsonResponse(
        {
            'status': job.status,
            'percent': round(job.processed_files / job.total_files * 100) if job.total_files else 0,
            'total': job.total_files,
            'processed': job.processed_files,
            'success': job.success_count,
            'failed': job.failed_count,
            'cancelled': job.cancelled,
        }
    )


@require_POST
async def cancel_upload(request: HttpRequest, album_id: str) -> HttpResponse:
    """Cancels the upload of ``X-Upload-ID``: its batches stop between two files, and the series it linked to the album are
    unlinked at once (and again by each batch that stops, for those it linked meanwhile)."""
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_UPLOAD)
    upload_id = _upload_id(request.headers.get('X-Upload-ID'))
    if upload_id is None:
        return HttpResponse('Missing or invalid upload ID', status=400)
    job = await _job_of(user, album, upload_id)
    if not job.cancelled:
        await UploadJob.objects.filter(pk=job.pk).aupdate(cancelled=True, status=UploadJob.Status.CANCELLED)
    await rollback_album_upload(album, job)
    logger.info('Upload %s cancelled by user %s', upload_id, user.pk)
    return HttpResponse(status=204)


@require_POST
async def upload_finish(request: HttpRequest, album_id: str, upload_id: str) -> HttpResponse:
    """The report of an upload once all its batches have answered (or to close one a closed page left behind), and the end of
    its job. A cancelled upload is rolled back (204)."""
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_UPLOAD)
    upload_uuid = _upload_id(upload_id)
    job = await UploadJob.objects.filter(upload_id=upload_uuid, album=album, user=user).afirst() if upload_uuid else None
    if job is None:
        # Already finished (a second call), or never started: nothing to report.
        return HttpResponse(status=204)
    if job.cancelled:
        await rollback_album_upload(album, job)
        await job.adelete()
        return HttpResponse(status=204)
    added_series = [orthanc_id async for orthanc_id in job.added_series.values_list('orthanc_id', flat=True)]
    await job.adelete()
    logger.info("Upload %s into album '%s' finished: %d of %d files stored, %d series added", job.upload_id, album.album_id, job.success_count, job.total_files, len(added_series))
    return _report(request, success_count=job.success_count, total_count=job.total_files, failed_files=job.errors, failed_count=job.failed_count)


@dataclass
class _Batch:
    """What one request of an upload ingested."""

    success_count: int = 0
    processed: int = 0
    failures: list[dict] = field(default_factory=list)
    added_series_ids: set[int] = field(default_factory=set)
    # The Orthanc IDs of the series it stored instances of: their thumbnails are rendered in advance.
    stored_series: set[str] = field(default_factory=set)
    cancelled: bool = False


async def upload_dicom(request: HttpRequest, album_id: str) -> HttpResponse:
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_UPLOAD)

    upload_id = _upload_id(request.headers.get('X-Upload-ID'))
    if upload_id is None:
        return HttpResponse('Missing or invalid upload ID', status=400)
    batched = 'X-Upload-Batch' in request.headers
    batches_total = _batches_total(request.headers.get('X-Upload-Batch'))

    job = await _job_of(user, album, upload_id)
    if job.cancelled:
        if not batched:
            await job.adelete()
        return HttpResponse(status=204)

    uploaded_files = request.FILES.getlist(SOURCE_FIELDS.get(request.GET.get('source', 'file'), SOURCE_FIELDS['file']))
    if not uploaded_files:
        if batched:
            return JsonResponse({'error': 'No files selected'}, status=400)
        return HttpResponse("""
                <div class="bg-red-500/20 border border-red-500 rounded-lg p-3">
                    ❌ No files selected
                </div> """)

    logger.info(
        'UPLOAD %s: %d files, %.1f MB (batch %s)', upload_id, len(uploaded_files), sum(f.size for f in uploaded_files) / 1024 / 1024, request.headers.get('X-Upload-Batch', '1/1')
    )

    # Counted before anything is ingested, so that the progress of the whole upload is real.
    file_count = await asyncio.to_thread(_count_files, uploaded_files)
    await UploadJob.objects.filter(pk=job.pk).aupdate(
        status=UploadJob.Status.PROCESSING, total_files=F('total_files') + file_count, batches_total=max(batches_total, job.batches_total)
    )

    batch = _Batch()

    async def ingest(item: tuple[int, str, BinaryIO, bool]) -> None:
        index, name, dicom, temporary = item
        try:
            result = await ingest_instance(dicom, album=album, actor=user)
        finally:
            if temporary:
                dicom.close()
        if result.ok:
            batch.success_count += 1
            batch.stored_series.add(result.series_orthanc_id)
            if result.added_series_id is not None and result.added_series_id not in batch.added_series_ids:
                batch.added_series_ids.add(result.added_series_id)
                await job.added_series.aadd(result.added_series_id)
            await _processed(job, failed=False)
        else:
            await _fail(job, batch, index, name, result.message)

    try:
        await ingest_each(_instances(uploaded_files, job, batch), ingest)
    except orthanc.OrthancUnavailable:
        # An outage is not a problem of the files: the upload stops, answered 503 by OrthancErrorMiddleware. What was stored stays.
        if not batched:
            await job.adelete()
        raise

    if batch.cancelled or await upload_is_cancelled(upload_id):
        await rollback_album_upload(album, job)
        if not batched:
            await job.adelete()
        logger.info("Upload %s cancelled and rolled back from album '%s'", upload_id, album.album_id)
        return HttpResponse(status=204)

    await _record_batch(job, batch)
    # After each batch, not at the report: a page closed before the end still gets its thumbnails rendered.
    await thumbnails.schedule_pregeneration(batch.stored_series)
    if batched:
        return JsonResponse({'success': batch.success_count, 'processed': batch.processed, 'failures': batch.failures})

    await job.adelete()
    return _report(request, success_count=batch.success_count, total_count=file_count, failed_files=batch.failures, failed_count=len(batch.failures))


def _batches_total(header: str | None) -> int:
    """``n`` of an ``X-Upload-Batch: i/n`` header, 1 without one."""
    try:
        return max(int((header or '1/1').split('/')[1]), 1)
    except (IndexError, ValueError):
        return 1


def _count_files(uploaded_files) -> int:
    """The files of a batch, each member of a ZIP counted apart (an unreadable archive counts as one, which will fail)."""
    count = 0
    for file in uploaded_files:
        file.seek(0)
        if zipfile.is_zipfile(file):
            try:
                file.seek(0)
                with zipfile.ZipFile(file) as archive:
                    count += sum(1 for info in archive.infolist() if not info.is_dir())
            except zipfile.BadZipFile:
                count += 1
        else:
            count += 1
        file.seek(0)
    return count


async def _instances(uploaded_files, job: UploadJob, batch: _Batch) -> AsyncIterator[tuple[int, str, BinaryIO, bool]]:
    """The instances of a batch, as (index of the uploaded file, name, file, whether it is a temporary file to close).

    A ZIP is read member by member: each one decompressed to a temporary file in a worker thread, only once a slot of
    ``ingest_each`` is free, so that at most a few members are on disk at once. An instance can weigh more than a gigabyte:
    it is passed on as a file, never read into memory. Stops at the first item past a cancellation.
    """
    for index, file in enumerate(uploaded_files):
        if await upload_is_cancelled(job.upload_id):
            batch.cancelled = True
            return
        file.seek(0)
        is_zip = await asyncio.to_thread(zipfile.is_zipfile, file)
        file.seek(0)
        if not is_zip:
            if file.size > settings.UPLOAD_MAX_INSTANCE_SIZE:
                await _refuse_too_large(job, batch, index, file.name)
            else:
                # A DICOM file: Django already holds it on disk beyond FILE_UPLOAD_MAX_MEMORY_SIZE.
                yield index, file.name, file, False
            continue
        try:
            archive = await asyncio.to_thread(zipfile.ZipFile, file)
        except zipfile.BadZipFile:
            await _fail(job, batch, index, file.name, _('Invalid or corrupted ZIP file'))
            continue
        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if await upload_is_cancelled(job.upload_id):
                    batch.cancelled = True
                    return
                try:
                    member = await asyncio.to_thread(_extract_member, archive, info)
                except MemberTooLarge:
                    await _refuse_too_large(job, batch, index, info.filename)
                    continue
                except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
                    logger.warning("Could not read member '%s' of ZIP '%s': %s", info.filename, file.name, exc)
                    await _fail(job, batch, index, info.filename, _('Error reading ZIP: %(error)s') % {'error': exc})
                    continue
                yield index, info.filename, member, True


async def _processed(job: UploadJob, *, failed: bool) -> None:
    """One more file processed: the progress every batch and the progress view read."""
    if failed:
        await UploadJob.objects.filter(pk=job.pk).aupdate(processed_files=F('processed_files') + 1, failed_count=F('failed_count') + 1)
    else:
        await UploadJob.objects.filter(pk=job.pk).aupdate(processed_files=F('processed_files') + 1, success_count=F('success_count') + 1)


async def _fail(job: UploadJob, batch: _Batch, index: int, name: str, message: str) -> None:
    batch.failures.append({'name': name, 'error': message, 'file': index})
    await _processed(job, failed=True)


async def _refuse_too_large(job: UploadJob, batch: _Batch, index: int, name: str) -> None:
    """A file, or a ZIP member by its declared size, above UPLOAD_MAX_INSTANCE_SIZE: never decompressed, never parsed."""
    logger.warning('UPLOAD: a file of the upload exceeds UPLOAD_MAX_INSTANCE_SIZE (%d bytes), refused', settings.UPLOAD_MAX_INSTANCE_SIZE)
    await _fail(job, batch, index, name, _('File too large: an instance may weigh %(size)d GB at most.') % {'size': settings.UPLOAD_MAX_INSTANCE_SIZE // 1024**3})


async def _record_batch(job: UploadJob, batch: _Batch) -> None:
    """Adds the failures of the batch to the job's report (the first MAX_ERRORS), and counts the batch done. The batches of an
    upload end concurrently: the row is locked for the read and write of its failures."""

    @transaction.atomic
    def record():
        locked = UploadJob.objects.select_for_update().get(pk=job.pk)
        room = UploadJob.MAX_ERRORS - len(locked.errors)
        locked.errors = [*locked.errors, *({'name': f['name'], 'error': f['error']} for f in batch.failures[: max(room, 0)])]
        locked.batches_done = F('batches_done') + 1
        locked.save(update_fields=['errors', 'batches_done'])

    batch.processed = batch.success_count + len(batch.failures)
    await sync_to_async(record)()


def _report(request: HttpRequest, *, success_count: int, total_count: int, failed_files: list[dict], failed_count: int) -> TemplateResponse:
    """The report of an upload (partials/upload_results.html): stored, failed, the first failures."""
    context = {'success_count': success_count, 'failed_files': failed_files, 'failed_count': failed_count, 'total_count': total_count, 'error_message': ''}
    if success_count == total_count and not failed_count:
        context['type'] = 'success'
    elif success_count > 0:
        context['type'] = 'partial'
    else:
        context['type'] = 'error'
        context['error_message'] = _('All files failed to upload') if failed_count else _('Unknown error')
    return TemplateResponse(request, 'partials/upload_results.html', context=context)


class MemberTooLarge(Exception):
    """A ZIP member larger than settings.UPLOAD_MAX_INSTANCE_SIZE, by its header or by its content."""


def _extract_member(zip_file: zipfile.ZipFile, info: zipfile.ZipInfo) -> BinaryIO:
    """One member of the archive, decompressed chunk by chunk to a temporary file, rewound; never more than the cap on disk.

    A ZIP bomb declares its real size in its header (a decompressor stops at it): a member above the cap is refused before
    a byte is decompressed. The count while writing covers a header that understates the size.
    """
    limit = settings.UPLOAD_MAX_INSTANCE_SIZE
    if info.file_size > limit:
        raise MemberTooLarge(info.filename)
    extracted = temporary_file()
    written = 0
    with zip_file.open(info) as member:
        while chunk := member.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                extracted.close()
                raise MemberTooLarge(info.filename)
            extracted.write(chunk)
    extracted.seek(0)
    return extracted


async def rollback_album_upload(album: Album, job: UploadJob) -> None:
    """Unlinks from ``album`` the series ``job`` linked to it, and deletes from Isengard those no other album holds.

    Local only: the instances already sent stay in Orthanc. Run again harmlessly: a series already unlinked is skipped.
    """
    series_to_remove = [series async for series in Series.objects.filter(pk__in=job.added_series.values('pk'), album=album)]
    if not series_to_remove:
        return
    await remove_series(album, series_to_remove)
    logger.info("Rolled back %d Series from album '%s'", len(series_to_remove), album.album_id)
