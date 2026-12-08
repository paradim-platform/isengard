"""
STOW-RS — Store Over the Web (PS3.18 §10.5).

Endpoints:
    POST /api/dicomweb/studies                  store_instances
    POST /api/dicomweb/studies/<study_uid>      store_instances_in_study

All endpoints:
  1. Require a valid Bearer token with can_write=True  (@dicomweb_auth).
  2. Validate Content-Type: multipart/related; type="application/dicom", or application/dicom for a body that is
     a single instance (an Isengard extension, so that a plain HTTP POST of a .dcm file does).
  3. For the scoped endpoint: verify the study is within the token's scope. A study-scoped token
     can only store instances of its study.
  4. Ingest each instance through apps.core.services.ingestion, shared with the web upload:
     stored in Orthanc, then its series linked to the token's album. A series that already
     exists is only accepted if the token's album already holds it, or if the token's creator
     may copy data out of an album holding it; a UID collision is refused.
  5. Return a DICOM JSON body listing stored and failed instances (PS3.18 §10.5.3).
"""

import asyncio
import re
from collections.abc import AsyncIterator
from typing import BinaryIO

from django.http import HttpRequest, HttpResponse, JsonResponse

from apps.albums.services import thumbnails
from apps.core.services.ingestion import IngestResult, ingest_each, ingest_instance, temporary_file
from apps.dicomweb.api.responses import FailedInstance, StoredInstance
from apps.dicomweb.auth import dicomweb_auth
from apps.dicomweb.exceptions import dicomweb_400
from apps.dicomweb.utils import STOW_SINGLE_INSTANCE, stow_media_type, validate_stow_content_type, validate_study_in_scope

_BOUNDARY_RE = re.compile(r'boundary="?([^";]+)"?', re.IGNORECASE)


def _extract_boundary(content_type: str) -> str | None:
    """Extract the boundary from the Content-Type header, or None if absent."""
    match = _BOUNDARY_RE.search(content_type)
    return match.group(1) if match else None


# Bytes read from the request body at a time.
_READ_SIZE = 1024 * 1024
# A part whose headers run longer than this is malformed: skipped, so that it is never buffered whole.
_MAX_HEADERS_SIZE = 64 * 1024
_HEADERS_END = b'\r\n\r\n'


async def _iter_stow_parts(request: HttpRequest, boundary: str) -> AsyncIterator[BinaryIO]:
    """
    Split the multipart/related body into DICOM instances, each written to a temporary file as it is read.

    The body is read from the request stream, not request.body: request.body is capped by
    DATA_UPLOAD_MAX_MEMORY_SIZE (2.5 MB) and would hold the whole study in memory. An instance can weigh
    more than a gigabyte: memory stays at one chunk, and disk at one instance, whatever the size of the request.
    Each file is the caller's: it closes it, and so deletes it, once ingested (``_store`` ingests a few at once, ingest_each).
    """
    reader = _PartReader(request, boundary)
    # The reads and writes run in a worker thread: a large body would otherwise stall every other request of this event loop.
    while (part := await asyncio.to_thread(reader.next_part)) is not None:
        yield part


async def _iter_single_instance(request: HttpRequest) -> AsyncIterator[BinaryIO]:
    """The application/dicom body, one instance, written to a temporary file as it is read (see _iter_stow_parts). An empty body yields nothing."""
    instance = await asyncio.to_thread(_read_single_instance, request)
    if instance is not None:
        yield instance


def _read_single_instance(stream) -> BinaryIO | None:
    """The whole body, rewound, or None when it is empty."""
    instance = temporary_file()
    while chunk := stream.read(_READ_SIZE):
        instance.write(chunk)
    if not instance.tell():
        instance.close()
        return None
    instance.seek(0)
    return instance


def _iter_instances(request: HttpRequest) -> AsyncIterator[BinaryIO] | HttpResponse:
    """The instances of the body, read according to its Content-Type, or a 400 response when the multipart boundary is missing."""
    if stow_media_type(request) == STOW_SINGLE_INSTANCE:
        return _iter_single_instance(request)
    boundary = _extract_boundary(request.META.get('CONTENT_TYPE', ''))
    if not boundary:
        return dicomweb_400('Missing multipart boundary in Content-Type')
    return _iter_stow_parts(request, boundary)


class _PartReader:
    """Reads a multipart body (PS3.18 §8.6.1.2) part after part, each part's content to a temporary file.

    The preamble, the closing delimiter, a part without content and a part with oversized headers yield nothing.
    The CRLF that precedes a delimiter belongs to it, not to the content.
    """

    def __init__(self, stream, boundary: str):
        self._stream = stream
        self._delimiter = b'--' + boundary.encode()
        self._buffer = bytearray()
        self._at_delimiter = False  # the buffer starts with a delimiter
        self._done = False

    def next_part(self) -> BinaryIO | None:
        """The next part's content, rewound, or None at the end of the body."""
        while not self._done:
            if not self._at_delimiter and not self._skip_to_delimiter():
                break
            del self._buffer[: len(self._delimiter)]
            self._at_delimiter = False
            while len(self._buffer) < 2 and self._read():
                pass
            if self._buffer[:2] in (b'--', b'', b'-'):  # the closing delimiter, or the end of the body
                break
            if (part := self._read_part()) is not None:
                return part
        self._done = True
        return None

    def _read(self) -> bool:
        chunk = self._stream.read(_READ_SIZE)
        self._buffer += chunk
        return bool(chunk)

    def _skip_to_delimiter(self) -> bool:
        """Drop everything up to the next delimiter; False when there is none left."""
        while (index := self._buffer.find(self._delimiter)) == -1:
            # A delimiter can straddle two chunks: keep what could be its start.
            del self._buffer[: max(0, len(self._buffer) - len(self._delimiter) + 1)]
            if not self._read():
                return False
        del self._buffer[:index]
        self._at_delimiter = True
        return True

    def _read_part(self) -> BinaryIO | None:
        """The content of the part the buffer starts with (right after its delimiter), up to the next delimiter."""
        while True:
            headers_end = self._buffer.find(_HEADERS_END)
            delimiter = self._buffer.find(self._delimiter)
            if delimiter != -1 and (headers_end == -1 or delimiter < headers_end):
                del self._buffer[:delimiter]
                self._at_delimiter = True
                return None
            if headers_end != -1:
                del self._buffer[: headers_end + len(_HEADERS_END)]
                break
            if len(self._buffer) > _MAX_HEADERS_SIZE or not self._read():
                return None

        part = temporary_file()
        # Holds back what could be the CRLF and the start of the next delimiter.
        held_back = len(self._delimiter) + 2
        while (delimiter := self._buffer.find(self._delimiter)) == -1:
            if len(self._buffer) > held_back:
                part.write(self._buffer[:-held_back])
                del self._buffer[:-held_back]
            if not self._read():
                self._done = True
                delimiter = len(self._buffer)
                break
        else:
            self._at_delimiter = True
        tail = self._buffer[:delimiter]
        part.write(tail[:-2] if tail.endswith(b'\r\n') else tail)
        del self._buffer[:delimiter]

        if not part.tell():
            part.close()
            return None
        part.seek(0)
        return part


@dicomweb_auth
async def store_instances(request: HttpRequest) -> HttpResponse:
    """
    STOW-RS — Store one or more DICOM instances (PS3.18 §10.5.1).

    Content-Type: multipart/related; type="application/dicom", or application/dicom

    The request body is a MIME multipart stream where each part contains one
    DICOM instance (binary .dcm), or, with application/dicom, a single instance.

    Instances are stored in the album associated with the Bearer token.
    If an instance belongs to a study or series not yet known to Isengard, the
    corresponding Study and Series records will be created automatically.

    On success, returns 200 with a DICOM JSON body (PS3.18 §10.5.3) listing:
        - 00081199 Referenced SOP Sequence — successfully stored instances
        - 00081198 Failed SOP Sequence     — instances that could not be stored
    """
    if err := validate_stow_content_type(request):
        return err

    return await _store(request)


@dicomweb_auth
async def store_instances_in_study(request: HttpRequest, study_uid: str) -> HttpResponse:
    """
    STOW-RS — Store instances into a specific study (PS3.18 §10.5.1).

    Path parameters:
        study_uid — DICOM StudyInstanceUID

    Content-Type: multipart/related; type="application/dicom", or application/dicom

    Behaves like store_instances but constrains the operation to a single study.
    If any instance in the request body belongs to a different study, it is
    rejected and listed in the Failed SOP Sequence of the response.

    The study must already be linked to the album associated with the token.
    """
    if err := validate_stow_content_type(request):
        return err
    # A study the album shows the token's creator, inherited from a parent album included, whatever the token reads.
    if err := await validate_study_in_scope(study_uid, request.dicomweb_token, write=True):
        return err

    return await _store(request, study_uid)


async def _store(request: HttpRequest, study_uid: str | None = None) -> HttpResponse:
    """Ingest every instance of the body into the token's album, on behalf of request.dicomweb_actor, and answer with the Store Response."""
    instances = _iter_instances(request)
    if isinstance(instances, HttpResponse):
        return instances
    # A few instances in flight while the next parts of the body are read (ingest_each); the answer keeps the order of the body.
    by_position: dict[int, IngestResult] = {}

    async def ingest(item: tuple[int, BinaryIO]) -> None:
        position, dicom = item
        with dicom:
            by_position[position] = await ingest_instance(dicom, album=request.dicomweb_album, actor=request.dicomweb_actor, study_uid=study_uid)

    await ingest_each(_numbered(instances), ingest)
    results = [by_position[position] for position in sorted(by_position)]
    await thumbnails.schedule_pregeneration(r.series_orthanc_id for r in results if r.ok)
    if not results:
        return dicomweb_400('No DICOM instances found in request body')

    stored = [StoredInstance(sop_class_uid=r.sop_class_uid, sop_instance_uid=r.sop_instance_uid) for r in results if r.ok]
    failed = [FailedInstance(reason=r.failure_code, sop_class_uid=r.sop_class_uid, sop_instance_uid=r.sop_instance_uid) for r in results if not r.ok]
    return _stow_response(stored, failed)


async def _numbered(instances: AsyncIterator[BinaryIO]) -> AsyncIterator[tuple[int, BinaryIO]]:
    position = 0
    async for dicom in instances:
        yield position, dicom
        position += 1


def _stow_response(stored: list[StoredInstance], failed: list[FailedInstance]) -> HttpResponse:
    """Assemble the HTTP response: 200 all stored · 409 nothing stored · 202 partial."""
    status = 200 if not failed else (409 if not stored else 202)
    return JsonResponse(
        build_stow_response(stored, failed),
        content_type='application/dicom+json',
        status=status,
    )


def build_stow_response(stored: list[StoredInstance], failed: list[FailedInstance]) -> dict:
    """Store Response DICOM+JSON (PS3.18 §10.5.3)."""
    body: dict = {}
    if stored:
        body['00081199'] = {'vr': 'SQ', 'Value': [{'00081150': {'vr': 'UI', 'Value': [s.sop_class_uid]}, '00081155': {'vr': 'UI', 'Value': [s.sop_instance_uid]}} for s in stored]}
    if failed:
        body['00081198'] = {
            'vr': 'SQ',
            'Value': [
                {'00081150': {'vr': 'UI', 'Value': [f.sop_class_uid]}, '00081155': {'vr': 'UI', 'Value': [f.sop_instance_uid]}, '00081197': {'vr': 'US', 'Value': [f.reason]}}
                for f in failed
            ],
        }
    return body
