"""Ingestion of DICOM instances, shared by the web upload and STOW-RS.

Both entry points only parse their request and format their response: each instance goes through ``ingest_instance``,
so that the same input gives the same database state and the same log lines.

An instance can weigh more than a gigabyte: it is handled as a file, never as bytes in memory, from the request to Orthanc.
"""

import asyncio
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import BinaryIO, NoReturn

import pydicom
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from pydicom.errors import InvalidDicomError

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.token import Token
from apps.albums.services import activity
from apps.albums.services.access import albums_where
from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.core.services import counters, orthanc
from apps.core.services.dicom_tags import MissingTag, read_date, read_text, read_time, required_uid

logger = logging.getLogger(__name__)


class FailureReason(IntEnum):
    """Why an instance was not ingested, as STOW-RS failure reasons (PS3.18 Table 10.5.1-1)."""

    PROCESSING_FAILURE = 0x0110
    NOT_AUTHORIZED = 0x0124  # Refused: Not authorized (PS3.7 Annex C)


@dataclass
class IngestResult:
    sop_class_uid: str
    sop_instance_uid: str
    ok: bool
    failure_code: FailureReason | None = None
    message: str = ''
    # The series this instance linked to the album for the first time, if any: what a cancelled web upload unlinks.
    added_series_id: int | None = None
    # The Orthanc ID of the series of an instance stored: whose thumbnail the upload renders in advance.
    series_orthanc_id: str = ''


class InstanceRejected(Exception):
    """The instance stored in Orthanc cannot be linked to the album."""


class SeriesNotLinkable(InstanceRejected):
    """The instance belongs to an existing series that the uploader may not add to the album."""


class UIDCollision(InstanceRejected):
    """A study or series UID of the instance is already used by another Orthanc resource (another patient's, e.g.)."""


class StudyMismatch(Exception):
    """The instance does not belong to the study the request is restricted to."""


class StudyNotInScope(StudyMismatch):
    """The instance does not belong to the study a study-scoped token is restricted to."""


# Failures due to the instance itself or refused by Orthanc, logged without a stack trace.
_EXPECTED_ERRORS = (InvalidDicomError, MissingTag, InstanceRejected, StudyMismatch, orthanc.OrthancError)

# A value longer than this is not read while the header is parsed: a forged element declaring gigabytes before the pixel
# data would otherwise be loaded whole in memory, and the worker killed with every request in flight. The tags Isengard
# copies (UIDs, dates, descriptions) are far smaller; a deferred one reads as absent (dicom_tags).
DEFERRED_VALUE_SIZE = 1024 * 1024


def temporary_file() -> tempfile.SpooledTemporaryFile:
    """A temporary file to hold one instance, the way Django holds an uploaded file: in memory up to
    FILE_UPLOAD_MAX_MEMORY_SIZE, on disk (FILE_UPLOAD_TEMP_DIR) beyond."""
    return tempfile.SpooledTemporaryFile(max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE, dir=settings.FILE_UPLOAD_TEMP_DIR)


async def ingest_instance(dicom: BinaryIO, *, album: Album, actor: Token | AbstractBaseUser, study_uid: str | None = None) -> IngestResult:
    """Store one DICOM instance in Orthanc and link its series to ``album``. A failure of the instance is returned, not raised.

    ``dicom`` is a seekable binary file (an uploaded file, a temporary file), read from its start.

    An Orthanc outage (OrthancUnavailable) is raised instead: it is not a problem of the instance, and the whole request fails.
    A failed instance is not kept in Orthanc when this very call stored it (see ``_remove_failed_instance``).

    ``actor`` is the User of a web upload or the Token of a STOW-RS request. A token links an existing series with the copy
    rights of its creator (its ``created_by`` must be loaded), whom ``dicomweb_auth`` has checked still has access to its album.
    With ``study_uid``, or a token restricted to one study (its ``study`` must be loaded), an instance of another study is refused
    before reaching Orthanc. Every attempt logs who ingested which instance into which album (UIDs and Orthanc IDs only, no patient data).
    """
    token = actor if isinstance(actor, Token) else None
    uploader = token.created_by if token is not None else actor
    dataset = stored = None
    try:
        # Headers only, in a worker thread: parsing a large file on the event loop would stall every other request.
        dataset = await asyncio.to_thread(_read_headers, dicom)
        instance_study_uid = required_uid(dataset, 'StudyInstanceUID')
        if token is not None and token.study_id is not None and instance_study_uid != token.study.uid:
            raise StudyNotInScope(f"The instance belongs to study '{instance_study_uid}', outside of the token's study.")
        if study_uid is not None and instance_study_uid != study_uid:
            raise StudyMismatch(f"The instance belongs to study '{instance_study_uid}', not '{study_uid}'.")
        size = _file_size(dicom)
        stored = await store_instance(dicom)
        series, added = await link_stored_instance(dataset, stored, album, uploader)
    except orthanc.OrthancUnavailable:
        raise
    except Exception as exc:
        result = IngestResult(*_uids(dataset), ok=False, failure_code=_failure_code(exc), message=_failure_message(exc, stored))
        log = logger.warning if isinstance(exc, _EXPECTED_ERRORS) else logger.exception
        log("Instance '%s' not ingested into album '%s' by %s: %s", result.sop_instance_uid, album.album_id, _describe(actor), exc)
        if stored is not None:
            await _remove_failed_instance(stored)
    else:
        result = IngestResult(*_uids(dataset), ok=True, added_series_id=series.pk if added else None, series_orthanc_id=series.orthanc_id)
        if stored.get('Status') == 'Success':
            # A new instance in Orthanc. "AlreadyStored" is one Orthanc had: counted already, or by the next reconciliation.
            await counters.record_stored_instance(series.pk, size)
        if added or stored.get('Status') == 'Success':
            # Sending an instance again to an album that holds its series changes nothing: no date, no new statistics.
            await activity.touch_album(album, series_changed=added)
        logger.info("Instance '%s' ingested into album '%s' (series '%s') by %s", result.sop_instance_uid, album.album_id, series.orthanc_id, _describe(actor))

    return result


def _file_size(dicom: BinaryIO) -> int:
    """The size of the instance's file, in bytes: what Orthanc stores of it (``Series.size_bytes``). Leaves the file at its start."""
    dicom.seek(0, os.SEEK_END)
    size = dicom.tell()
    dicom.seek(0)
    return size


async def ingest_each[T](
    items: AsyncIterator[T],
    ingest: Callable[[T], Awaitable[None]],
    *,
    concurrency: int | None = None,
) -> None:
    """Runs ``ingest`` on each of ``items``, at most ``concurrency`` (settings.INGEST_CONCURRENCY) at once (PERF-11).

    An instance spends most of its ingestion waiting for Orthanc (POST /instances) and for the parsing of its header in a
    worker thread: a few in flight make an upload several times faster, without flooding Orthanc. The next item is only
    taken once a slot is free, so that at most ``concurrency`` items (a temporary file each, for a ZIP member or a STOW-RS
    part) exist at once, and producing it (reading the next part of the body, extracting the next member) overlaps the
    ingestion of the previous ones. ``ingest`` must not raise for a problem of the instance (``ingest_instance`` returns
    them): an error it raises (OrthancUnavailable) cancels the others and is raised as such, not as an ExceptionGroup.
    The concurrent ingestions of a new series are safe: ``link_stored_instance`` handles the race to create it.
    """
    slots = asyncio.Semaphore(concurrency or settings.INGEST_CONCURRENCY)

    async def run(item: T) -> None:
        try:
            await ingest(item)
        finally:
            slots.release()

    try:
        async with asyncio.TaskGroup() as group:
            async for item in _taken_when_free(items, slots):
                group.create_task(run(item))
    except BaseExceptionGroup as errors:
        # The first error, unwrapped: the callers and OrthancErrorMiddleware expect OrthancUnavailable itself.
        raise errors.exceptions[0] from None


async def _taken_when_free[T](items: AsyncIterator[T], slots: asyncio.Semaphore) -> AsyncIterator[T]:
    """``items``, each taken once a slot is free (the slot passes to the item, released after its ingestion)."""
    iterator = aiter(items)
    while True:
        await slots.acquire()
        try:
            item = await anext(iterator)
        except StopAsyncIteration:
            slots.release()
            return
        except BaseException:
            slots.release()
            raise
        yield item


def _read_headers(dicom: BinaryIO):
    """The instance's tags, without its pixel data: only the start of the file is read, and no value above DEFERRED_VALUE_SIZE.

    The file stays open while the tags are read (``ingest_instance`` reads them before ``store_instance``), as pydicom needs
    to read a deferred value on access.
    """
    dicom.seek(0)
    return pydicom.dcmread(dicom, stop_before_pixels=True, defer_size=DEFERRED_VALUE_SIZE)


def _uids(dataset) -> tuple[str, str]:
    """(SOPClassUID, SOPInstanceUID) of the parsed instance, blank when it could not be parsed or lacks them (a UID is 64 characters at most)."""
    if dataset is None:
        return '', ''
    return read_text(dataset, 'SOPClassUID', 64), read_text(dataset, 'SOPInstanceUID', 64)


def _failure_code(exc: Exception) -> FailureReason:
    if isinstance(exc, (SeriesNotLinkable, StudyNotInScope)):
        return FailureReason.NOT_AUTHORIZED
    return FailureReason.PROCESSING_FAILURE


def _failure_message(exc: Exception, stored: dict | None) -> str:
    """What the uploader reads. An unexpected error after Orthanc accepted the instance says that the album step failed, and why."""
    message = '; '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
    if stored is not None and not isinstance(exc, _EXPECTED_ERRORS):
        return f'Accepted by Orthanc, but could not be added to the album ({type(exc).__name__}: {message})'
    return message


async def _remove_failed_instance(stored: dict) -> None:
    """Orthanc: removes the instance this very upload has just stored and could not add to the album, and nothing else.

    A failed upload is not kept in Orthanc. Orthanc answers "AlreadyStored" for an instance it already had: that one may
    belong to data outside of Isengard, and is left untouched. Removing series from Isengard never deletes from Orthanc.
    """
    if stored.get('Status') != 'Success' or not stored.get('ID'):
        return
    try:
        await delete_orthanc_instance(stored['ID'])
    except Exception:
        logger.exception("Could not remove the failed instance '%s' from Orthanc", stored['ID'])


def _describe(actor: Token | AbstractBaseUser) -> str:
    return f'token {actor.pk}' if isinstance(actor, Token) else f"user '{actor.get_username()}'"


async def store_instance(dicom: BinaryIO) -> dict:
    """POST /instances: send a raw DICOM instance to Orthanc, streamed from the file. Returns the Orthanc dict: {ID, ParentPatient, ParentStudy, ParentSeries, Status}."""
    return await orthanc.post_instance(dicom)


async def delete_orthanc_instance(instance_orthanc_id: str) -> None:
    """DELETE /instances/{id} in Orthanc."""
    await orthanc.delete_instance(instance_orthanc_id)


async def link_stored_instance(dataset, stored: dict, album: Album, uploader=None) -> tuple[Series, bool]:
    """Create or reuse the Study and Series of an instance just stored in Orthanc, and link the series to ``album``.

    Returns the series and whether this call added it to ``album`` (False when it was already there).

    ``stored`` is Orthanc's answer to POST /instances. Rows are looked up by the Orthanc IDs it returns (ParentSeries,
    ParentStudy): a DICOM UID alone does not identify a series, as Orthanc also hashes the PatientID into its IDs.
    The instance is refused (InstanceRejected), and nothing is written (``ingest_instance`` then removes it from Orthanc), when:
    - it is a new instance of a series a frozen album holds, whatever the album it is sent to: a frozen album never changes;
    - it is a new instance of a series a parent album of ``album`` holds: the parent's series is not changed through a
      sub-album (an instance Orthanc already had is accepted, the series not being linked to ``album``);
    - it belongs to an existing series that is neither in ``album`` nor in an album ``uploader`` may copy data from,
      linking a series to another album being a copy; ``uploader`` is the web user, or the creator of the DICOMweb token;
    - it starts a new series whose study or series UID is already used by another Orthanc resource (a UID collision).

    A client may send the instances of a new series in parallel: the first ingestion to create the series links it in the
    same transaction, and the others, having lost the race to create it, look it up again and join it.
    """
    try:
        return await _link_stored_instance(dataset, stored, album, uploader)
    except IntegrityError:
        # A concurrent ingestion created this study or series between the lookup and the creation: it is committed by now.
        return await _link_stored_instance(dataset, stored, album, uploader)


async def _link_stored_instance(dataset, stored: dict, album: Album, uploader) -> tuple[Series, bool]:
    series = await Series.objects.filter(orthanc_id=stored['ParentSeries']).afirst()
    if series is not None:
        if stored.get('Status') != 'AlreadyStored' and await series.album_set.filter(frozen_at__isnull=False).aexists():
            # A frozen album (apps.albums.services.freeze) is a dataset that never changes: a new instance of one of its
            # series, through whatever album, would change it. Sending an instance again changes nothing.
            await _refuse(SeriesNotLinkable('This series belongs to a frozen album: it can no longer receive new instances.'), dataset, album)
        if await album.series.filter(pk=series.pk).aexists():
            return series, False
        if series.pk in await album.aheld_by_ancestors([series.pk]):
            # A sub-album already shows the series of its parent albums: it is never linked to the sub-album, which only
            # holds its own results. Sending an instance again changes nothing; a new instance would change the parent's
            # series, and goes to the parent album.
            if stored.get('Status') == 'AlreadyStored':
                return series, False
            await _refuse(SeriesNotLinkable('This series belongs to a parent album: upload its new instances to that album.'), dataset, album)
        if not await _may_copy(series, uploader):
            await _refuse(SeriesNotLinkable('This series already exists in an album the uploader is not allowed to copy data from.'), dataset, album)
        await album.series.aadd(series)
        return series, True

    study_uid, series_uid = required_uid(dataset, 'StudyInstanceUID'), required_uid(dataset, 'SeriesInstanceUID')
    # A study or series with these Orthanc IDs is not a collision: a concurrent ingestion of the same series created it.
    if await Study.objects.filter(uid=study_uid).exclude(orthanc_id=stored['ParentStudy']).aexists():
        await _refuse(UIDCollision(f"Study UID '{study_uid}' is already used by another study."), dataset, album)
    if await Series.objects.filter(uid=series_uid).exclude(orthanc_id=stored['ParentSeries']).aexists():
        await _refuse(UIDCollision(f"Series UID '{series_uid}' is already used by another series."), dataset, album)
    return await sync_to_async(_create_series)(dataset, stored, album, study_uid, series_uid), True


@transaction.atomic
def _create_series(dataset, stored: dict, album: Album, study_uid: str, series_uid: str) -> Series:
    """Create the series, and its study if new, and link it to ``album``, in one transaction: a concurrent ingestion never
    sees the series outside of its album, which it would take for a series of another album. Raises IntegrityError when a
    concurrent ingestion created the same study or series first."""
    # Orthanc accepted the instance: its descriptive tags are read leniently (blank when empty or malformed), so that a
    # cosmetic tag never leaves an instance in Orthanc that no album shows.
    study = Study.objects.filter(orthanc_id=stored['ParentStudy']).first()
    if study is None:
        study = Study.objects.create(
            orthanc_id=stored['ParentStudy'],
            uid=study_uid,
            accession_number=read_text(dataset, 'AccessionNumber', _max_length(Study, 'accession_number')),
            date=read_date(dataset, 'StudyDate'),
            time=read_time(dataset, 'StudyTime'),
            description=read_text(dataset, 'StudyDescription', _max_length(Study, 'description')),
            patient_id=read_text(dataset, 'PatientID', _max_length(Study, 'patient_id')),
            patient_name=read_text(dataset, 'PatientName', _max_length(Study, 'patient_name')),
        )
        logger.info("Created Study '%s' in album '%s'", study_uid, album.album_id)
    series = Series.objects.create(
        orthanc_id=stored['ParentSeries'],
        uid=series_uid,
        date=read_date(dataset, 'SeriesDate'),
        time=read_time(dataset, 'SeriesTime'),
        description=read_text(dataset, 'SeriesDescription', _max_length(Series, 'description')),
        modality=read_text(dataset, 'Modality', _max_length(Series, 'modality')),
        study=study,
    )
    album.series.add(series)
    logger.info("Created Series '%s' (study '%s') in album '%s'", series_uid, study_uid, album.album_id)
    return series


def _max_length(model, field: str) -> int:
    return model._meta.get_field(field).max_length


async def _may_copy(series: Series, uploader) -> bool:
    """Linking an existing series to another album is a copy: allowed if ``uploader`` may copy data out of an album holding it."""
    if uploader is None:
        return False
    return await albums_where(uploader, AlbumMembership.Permissions.CAN_COPY_DATA).filter(series=series).aexists()


async def _refuse(error: InstanceRejected, dataset, album: Album) -> NoReturn:
    logger.warning("Instance '%s' refused for album '%s': %s", _uids(dataset)[1], album.album_id, error)
    raise error
