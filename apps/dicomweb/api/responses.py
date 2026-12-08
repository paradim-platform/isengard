"""
Conversion of Orthanc tags (keyword -> value) to DICOM+JSON (PS3.18 annex F).

Orthanc returns MainDicomTags as {"StudyDate": "20260101", ...}.
The standard requires {"00080020": {"vr": "DA", "Value": ["20260101"]}, ...}.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from django.http import HttpResponse, StreamingHttpResponse
from pydicom.datadict import dictionary_VR, tag_for_keyword

from apps.core.db import release_db_connection
from apps.core.services.ingestion import FailureReason
from apps.core.services.orthanc import FileStream


@dataclass
class StoredInstance:
    """A DICOM instance successfully stored (PS3.18 §10.5.3)."""

    sop_class_uid: str
    sop_instance_uid: str


@dataclass
class FailedInstance:
    """A DICOM instance that could not be stored (PS3.18 §10.5.3)."""

    reason: FailureReason
    sop_class_uid: str = ''
    sop_instance_uid: str = ''


def to_dicom_json(tags: dict) -> dict:
    """Convert a keyword->value dict into a DICOM+JSON dataset."""
    result = {}
    for keyword, value in tags.items():
        tag = tag_for_keyword(keyword)
        if tag is None:
            continue
        vr = dictionary_VR(tag)
        attribute = {'vr': vr}
        values = _encode_values(vr, value)
        if values:
            attribute['Value'] = values
        result[f'{tag:08X}'] = attribute
    return result


def _encode_values(vr: str, value) -> list:
    """
    Encode a raw Orthanc value into a "Value" list per annex F.

    Rules applied:
      - DICOM multi-valued string: split on backslashes ("CT\\SR" -> ["CT", "SR"])
      - SQ (Sequence): each item is a nested dataset, encoded recursively via to_dicom_json
      - PN (PersonName): each value becomes an {"Alphabetic": ...} object
      - IS (Integer String) / DS (Decimal String): encoded as JSON numbers
      - empty/None value: empty list
    """
    if value is None or value == '':
        return []
    if isinstance(value, list):
        parts = value
    elif isinstance(value, str):
        parts = value.split('\\')
    else:
        parts = [value]

    parts = [p for p in parts if p not in (None, '')]
    if vr == 'SQ':
        return [to_dicom_json(p) for p in parts]
    if vr == 'PN':
        return [{'Alphabetic': str(p)} for p in parts]
    if vr == 'IS':
        return [int(p) for p in parts]
    if vr == 'DS':
        return [float(p) for p in parts]
    return [p if isinstance(p, (int, float)) else str(p) for p in parts]


def multipart_related_response(parts: list[bytes], part_content_type: str) -> HttpResponse:
    """
    Build a WADO-RS multipart/related response (PS3.18 §8.7.3).
    Each element of `parts` becomes a part with the given Content-Type.
    The boundary is a random UUID to avoid any collision with the binary data.
    """
    boundary = uuid.uuid4().hex
    body = bytearray()
    for part in parts:
        body += (f'--{boundary}\r\nContent-Type: {part_content_type}\r\nContent-Length: {len(part)}\r\n\r\n').encode()
        body += part
        body += b'\r\n'
    body += f'--{boundary}--'.encode()
    return HttpResponse(
        bytes(body),
        content_type=f'multipart/related; type="{part_content_type}"; boundary={boundary}',
    )


def multipart_related_stream(parts: AsyncIterator[bytes], part_content_type: str) -> StreamingHttpResponse:
    """
    Stream a WADO-RS multipart/related response (PS3.18 §8.7.3).
    """
    boundary = uuid.uuid4().hex

    async def body():
        await release_db_connection()
        async for part in parts:
            yield (f'--{boundary}\r\nContent-Type: {part_content_type}\r\nContent-Length: {len(part)}\r\n\r\n').encode()
            yield part
            yield b'\r\n'
        yield f'--{boundary}--'.encode()

    return StreamingHttpResponse(
        body(),
        content_type=f'multipart/related; type="{part_content_type}"; boundary={boundary}',
    )


def multipart_related_file_stream(files: AsyncIterator[FileStream], part_content_type: str) -> StreamingHttpResponse:
    """
    Stream a WADO-RS multipart/related response of files Orthanc sends (PS3.18 §8.7.3), each passed on chunk by chunk:
    an instance can weigh more than a gigabyte, which must never be held in memory.
    """
    boundary = uuid.uuid4().hex

    async def body():
        await release_db_connection()
        async for file in files:
            length = f'Content-Length: {file.size}\r\n' if file.size is not None else ''
            yield f'--{boundary}\r\nContent-Type: {part_content_type}\r\n{length}\r\n'.encode()
            try:
                async for chunk in file.chunks():
                    yield chunk
            finally:
                # Also when the client goes away in the middle of the file: Orthanc's connection is released.
                await file.aclose()
            yield b'\r\n'
        yield f'--{boundary}--'.encode()

    return StreamingHttpResponse(
        body(),
        content_type=f'multipart/related; type="{part_content_type}"; boundary={boundary}',
    )


async def peek_stream(parts: AsyncIterator[bytes]) -> AsyncIterator[bytes] | None:
    """
    Pull the first part, so that an empty result can still become a 404.
    """
    first = await anext(parts, None)
    if first is None:
        return None

    async def rechained():
        yield first
        async for part in parts:
            yield part

    return rechained()
