"""Unit tests for the DICOM+JSON converter and the WADO-RS multipart stream."""

import asyncio
import json
from contextlib import aclosing
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase
from pydicom import Dataset

from apps.dicomweb.api.responses import multipart_related_file_stream, multipart_related_stream, to_dicom_json


class ToDicomJsonTests(SimpleTestCase):
    """Checks the converter's compliance with PS3.18 annex F."""

    def test_simple_string_tag(self):
        """A simple text tag produces hex key + vr + Value as an array."""
        out = to_dicom_json({'StudyDate': '20260101'})
        self.assertEqual(out['00080020'], {'vr': 'DA', 'Value': ['20260101']})

    def test_person_name_is_object(self):
        """A PN must be an {"Alphabetic": ...} object, never a plain string."""
        out = to_dicom_json({'PatientName': 'DOE^JOHN'})
        self.assertEqual(out['00100010']['Value'], [{'Alphabetic': 'DOE^JOHN'}])

    def test_multivalue_split_on_backslash(self):
        """DICOM multi-valued values (backslash-separated) become a list."""
        out = to_dicom_json({'ModalitiesInStudy': 'CT\\SR'})
        self.assertEqual(out['00080061']['Value'], ['CT', 'SR'])

    def test_integer_string_becomes_number(self):
        """An IS VR is encoded as a JSON number, not a string."""
        out = to_dicom_json({'NumberOfStudyRelatedSeries': 3})
        self.assertEqual(out['00201206']['Value'], [3])

    def test_empty_value_keeps_vr_drops_value(self):
        """An empty attribute keeps its vr but has no Value key."""
        out = to_dicom_json({'AccessionNumber': ''})
        self.assertEqual(out['00080050'], {'vr': 'SH'})

    def test_output_parseable_by_pydicom(self):
        """The result must be readable back by pydicom — what dicomweb-client does."""
        out = to_dicom_json({'PatientName': 'DOE^JOHN', 'StudyDate': '20260101'})
        ds = Dataset.from_json(json.dumps(out))
        self.assertEqual(ds.StudyDate, '20260101')


class MultipartRelatedStreamTests(SimpleTestCase):
    async def test_the_database_connection_is_given_back_before_the_first_part(self):
        """A series or a study can take minutes to stream from Orthanc: a pooled connection must not stay held meanwhile."""
        events = []

        async def parts():
            for part in (b'first', b'second'):
                events.append('part')
                yield part

        with patch('apps.dicomweb.api.responses.release_db_connection', AsyncMock(side_effect=lambda: events.append('release'))):
            body = b''.join([chunk async for chunk in multipart_related_stream(parts(), 'application/dicom').streaming_content])

        self.assertEqual(events, ['release', 'part', 'part'])
        self.assertIn(b'first', body)


class _FakeFile:
    """Stands in for orthanc.FileStream: a size, chunks, and whether its connection was released."""

    def __init__(self, chunks: list[bytes], size: int | None):
        self._chunks, self.size, self.closed = chunks, size, False

    async def chunks(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


class MultipartRelatedFileStreamTests(SimpleTestCase):
    """An instance can weigh more than a gigabyte: each file is passed on chunk by chunk, as Orthanc sends it."""

    @staticmethod
    async def _files(*files):
        for file in files:
            yield file

    async def test_files_are_passed_on_chunk_by_chunk_with_their_length(self):
        file = _FakeFile([b'DI', b'CM'], size=4)
        response = multipart_related_file_stream(self._files(file), 'application/dicom')

        chunks = [chunk async for chunk in response.streaming_content]

        boundary = response['Content-Type'].split('boundary=')[1]
        self.assertEqual(chunks, [f'--{boundary}\r\nContent-Type: application/dicom\r\nContent-Length: 4\r\n\r\n'.encode(), b'DI', b'CM', b'\r\n', f'--{boundary}--'.encode()])
        self.assertTrue(file.closed)

    async def test_a_file_of_unknown_size_has_no_length(self):
        response = multipart_related_file_stream(self._files(_FakeFile([b'DICM'], size=None)), 'application/dicom')

        header = await anext(aiter(response.streaming_content))

        self.assertNotIn(b'Content-Length', header)

    async def test_orthanc_connection_is_released_when_the_client_goes_away_mid_file(self):
        """Consumed the way Django's ASGI handler does, which closes its own iterator when the client goes away: ours is
        then finalized by the event loop, and releases the file it was sending."""
        file = _FakeFile([b'chunk'] * 1000, size=5000)
        response = multipart_related_file_stream(self._files(file), 'application/dicom')

        async with aclosing(aiter(response)) as content:
            await anext(content)  # part header
            await anext(content)  # first chunk
        del response, content
        for _ in range(10):  # each abandoned generator of the chain is finalized on its own turn of the loop
            if file.closed:
                break
            await asyncio.sleep(0)

        self.assertTrue(file.closed)
