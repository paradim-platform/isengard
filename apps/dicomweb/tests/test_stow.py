"""
Core tests of the STOW-RS endpoints: auth, Content-Type, storage,
DICOM+JSON response and study constraint.
"""

import asyncio
import hashlib
import io
import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, AlbumMembership, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.dicomweb.api import stow

WRITE_TOKEN = 'test-stow-write'
READ_TOKEN = 'test-stow-read'

STUDY_UID = '1.2.840.222222.1'
SERIES_UID = '1.2.840.222222.1.1'
SOP_UID = '1.2.840.222222.1.1.1'
SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.7'  # Secondary Capture

OTHER_STUDY_UID = '1.2.840.333333.1'
OTHER_SERIES_UID = '1.2.840.333333.1.1'
SIBLING_SERIES_UID = '1.2.840.222222.1.9'  # same study as the token's album, but filed in another album

BOUNDARY = 'STOWBOUNDARY'
STOW_CONTENT_TYPE = f'multipart/related; type="application/dicom"; boundary={BOUNDARY}'

STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
DELETE_FROM_ORTHANC = 'apps.core.services.ingestion.delete_orthanc_instance'
NOT_AUTHORIZED = 0x0124
PROCESSING_FAILURE = 0x0110


def _stored(study_orthanc_id: str, series_orthanc_id: str, status: str = 'Success') -> dict:
    """Orthanc's answer to POST /instances."""
    return {
        'ID': 'orthanc-new-instance',
        'ParentPatient': 'orthanc-patient',
        'ParentStudy': study_orthanc_id,
        'ParentSeries': series_orthanc_id,
        'Path': '/instances/orthanc-new-instance',
        'Status': status,
    }


def _dicom_bytes(study_uid=STUDY_UID, series_uid=SERIES_UID, sop_uid=SOP_UID, patient_id='PAT-STOW') -> bytes:
    """Builds a minimal DICOM instance that pydicom.dcmread can read."""
    ds = Dataset()
    ds.PatientID = patient_id
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.SOPInstanceUID = sop_uid
    ds.SOPClassUID = SOP_CLASS_UID
    ds.Modality = 'CT'

    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = SOP_CLASS_UID
    fm.MediaStorageSOPInstanceUID = sop_uid
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _multipart(instances: list[bytes], boundary: str = BOUNDARY) -> bytes:
    """Assemble un corps multipart/related; type=application/dicom."""
    body = b''
    for inst in instances:
        body += b'--' + boundary.encode() + b'\r\n'
        body += b'Content-Type: application/dicom\r\n\r\n'
        body += inst
        body += b'\r\n'
    body += b'--' + boundary.encode() + b'--\r\n'
    return body


class StowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='stowuser', password='x')
        project = Project.objects.create(name='Proj stow')
        cls.album = Album.objects.create(name='Album stow', project=project)
        cls.album.stewards.add(user)  # a token only works while its creator keeps access to its album

        cls.study = Study.objects.create(
            orthanc_id='orthanc-study-stow',
            uid=STUDY_UID,
            date='2026-01-01',
            time='12:00:00',
        )
        series = Series.objects.create(
            orthanc_id='orthanc-series-stow',
            uid=SERIES_UID,
            study=cls.study,
            modality='CT',
            date='2026-01-01',
            time='12:00:00',
        )
        cls.album.series.add(series)

        # Another album of the platform, which the token cannot reach.
        other_album = Album.objects.create(name='Other album', project=project)
        other_study = Study.objects.create(orthanc_id='orthanc-study-other', uid=OTHER_STUDY_UID)
        cls.other_series = Series.objects.create(orthanc_id='orthanc-series-other', uid=OTHER_SERIES_UID, study=other_study, modality='MR')
        cls.sibling_series = Series.objects.create(orthanc_id='orthanc-series-sibling', uid=SIBLING_SERIES_UID, study=cls.study, modality='MR')
        other_album.series.add(cls.other_series, cls.sibling_series)

        Token.objects.create(
            hash_token=hashlib.sha256(WRITE_TOKEN.encode()).hexdigest(),
            description='token écriture',
            created_by=user,
            album=cls.album,
            can_read=True,
            can_write=True,
        )
        Token.objects.create(
            hash_token=hashlib.sha256(READ_TOKEN.encode()).hexdigest(),
            description='token lecture seule',
            created_by=user,
            album=cls.album,
            can_read=True,
            can_write=False,
        )

    # ------------------------------------------------------------ helpers

    def _post(self, url, body=b'', token=WRITE_TOKEN, content_type=STOW_CONTENT_TYPE):
        return self.client.post(
            url,
            data=body,
            content_type=content_type,
            HTTP_AUTHORIZATION=f'Bearer {token}',
        )

    # --------------------------------------------------------------- auth

    def test_missing_token_returns_401(self):
        """POST sans Authorization -> 401 (avant toute validation de corps)."""
        response = self.client.post(
            reverse('dicomweb-studies'),
            data=b'',
            content_type=STOW_CONTENT_TYPE,
        )
        self.assertEqual(response.status_code, 401)

    def test_read_only_token_returns_403(self):
        """Un token can_write=False ne peut pas stocker -> 403."""
        response = self._post(reverse('dicomweb-studies'), token=READ_TOKEN)
        self.assertEqual(response.status_code, 403)

    # ------------------------------------------------------- Content-Type

    def test_invalid_content_type_returns_400(self):
        """Content-Type autre que multipart/related;dicom -> 400."""
        response = self._post(
            reverse('dicomweb-studies'),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_empty_multipart_returns_400(self):
        """Valid multipart body without any instance -> 400 (nothing to store)."""
        response = self._post(reverse('dicomweb-studies'), body=b'--STOWBOUNDARY--\r\n')
        self.assertEqual(response.status_code, 400)

    def test_dicom_json_content_type_returns_400(self):
        """application/dicom+json is not a single instance."""
        response = self._post(reverse('dicomweb-studies'), body=_dicom_bytes(), content_type='application/dicom+json')
        self.assertEqual(response.status_code, 400)

    def test_empty_single_instance_body_returns_400(self):
        response = self._post(reverse('dicomweb-studies'), content_type='application/dicom')
        self.assertEqual(response.status_code, 400)

    # --------------------------------------------------- POST /studies

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_store_instance_success(self, mock_store, mock_delete):
        """A valid instance of a series of the album -> 200 + SOP in the Referenced SOP Sequence."""
        mock_store.return_value = _stored('orthanc-study-stow', 'orthanc-series-stow')

        body = _multipart([_dicom_bytes()])
        response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        referenced = data['00081199']['Value']
        self.assertEqual(referenced[0]['00081155']['Value'][0], SOP_UID)
        mock_store.assert_awaited_once()
        mock_delete.assert_not_awaited()

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_new_series_is_created_in_the_token_album(self, mock_store, mock_delete):
        mock_store.return_value = _stored('orthanc-study-new', 'orthanc-series-new')

        body = _multipart([_dicom_bytes(study_uid='1.2.840.444444.1', series_uid='1.2.840.444444.1.1', sop_uid='1.2.840.444444.1.1.1')])
        response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 200)
        series = Series.objects.get(orthanc_id='orthanc-series-new')
        self.assertEqual((series.uid, series.study.uid), ('1.2.840.444444.1.1', '1.2.840.444444.1'))
        self.assertTrue(self.album.series.filter(pk=series.pk).exists())

    # ------------------- SEC-7: an existing series is only linked if the token's album holds it, or its creator may copy it

    def _failure_reasons(self, response) -> list[int]:
        return [item['00081197']['Value'][0] for item in json.loads(response.content)['00081198']['Value']]

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_instance_of_a_series_of_another_album_is_refused(self, mock_store, mock_delete):
        """Same patient and UIDs as a series of another album: Orthanc files the instance under that very series."""
        mock_store.return_value = _stored('orthanc-study-other', 'orthanc-series-other')

        body = _multipart([_dicom_bytes(study_uid=OTHER_STUDY_UID, series_uid=OTHER_SERIES_UID, sop_uid='1.2.840.333333.1.1.99')])
        response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._failure_reasons(response), [NOT_AUTHORIZED])
        self.assertFalse(self.album.series.filter(pk=self.other_series.pk).exists())
        mock_delete.assert_awaited_once_with('orthanc-new-instance')

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_instance_of_a_series_the_token_creator_may_copy_links_the_whole_series(self, mock_store, mock_delete):
        """The token's creator may copy data out of the other album: the instance links its series to the token's album, as a copy would."""
        other_album = Album.objects.get(name='Other album')
        AlbumMembership.objects.create(album=other_album, user=User.objects.get(username='stowuser'), can_copy_data=True)
        mock_store.return_value = _stored('orthanc-study-other', 'orthanc-series-other')

        body = _multipart([_dicom_bytes(study_uid=OTHER_STUDY_UID, series_uid=OTHER_SERIES_UID, sop_uid='1.2.840.333333.1.1.99')])
        response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.album.series.filter(pk=self.other_series.pk).exists())
        self.assertTrue(other_album.series.filter(pk=self.other_series.pk).exists())
        mock_delete.assert_not_awaited()

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_study_uid_collision_is_refused(self, mock_store, mock_delete):
        """The album's study UID for another patient, in a new series: Orthanc files it in a study of its own."""
        mock_store.return_value = _stored('orthanc-study-collision', 'orthanc-series-collision')

        body = _multipart([_dicom_bytes(series_uid='1.2.840.222222.1.5', sop_uid='1.2.840.222222.1.5.1', patient_id='PAT-OTHER')])
        with self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._failure_reasons(response), [PROCESSING_FAILURE])
        self.assertFalse(Series.objects.filter(orthanc_id='orthanc-series-collision').exists())
        mock_delete.assert_awaited_once_with('orthanc-new-instance')

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_series_uid_collision_is_refused(self, mock_store, mock_delete):
        """The album's series UID under a study UID of its own: Orthanc files it in a series of its own."""
        mock_store.return_value = _stored('orthanc-study-collision', 'orthanc-series-collision')

        body = _multipart([_dicom_bytes(study_uid='1.2.840.555555.1', sop_uid='1.2.840.222222.1.1.98')])
        with self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            response = self._post(reverse('dicomweb-studies'), body=body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._failure_reasons(response), [PROCESSING_FAILURE])
        # Nothing is written before every check has passed: not even the new study.
        self.assertFalse(Study.objects.filter(orthanc_id='orthanc-study-collision').exists())
        mock_delete.assert_awaited_once_with('orthanc-new-instance')

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    async def test_a_body_larger_than_the_request_body_cap_is_stored(self, mock_store, mock_delete):
        """The body is streamed, not read through request.body (capped by DATA_UPLOAD_MAX_MEMORY_SIZE, 2.5 MB by default)."""
        mock_store.return_value = _stored('orthanc-study-stow', 'orthanc-series-stow')
        sop_uids = ['1.2.840.222222.1.1.21', '1.2.840.222222.1.1.22']
        body = _multipart([_dicom_bytes(sop_uid=sop_uid) for sop_uid in sop_uids])

        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=len(body) // 4):
            response = await self.async_client.post(reverse('dicomweb-studies'), data=body, content_type=STOW_CONTENT_TYPE, headers={'Authorization': f'Bearer {WRITE_TOKEN}'})

        self.assertEqual(response.status_code, 200)
        referenced = [item['00081155']['Value'][0] for item in json.loads(response.content)['00081199']['Value']]
        self.assertEqual(referenced, sop_uids)

    # --------------------------------- single instance (application/dicom)

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_single_instance_body_is_stored(self, mock_store, mock_delete):
        """A plain POST of a .dcm file, without multipart -> 200 + SOP in the Referenced SOP Sequence."""
        mock_store.return_value = _stored('orthanc-study-stow', 'orthanc-series-stow')

        response = self._post(reverse('dicomweb-studies'), body=_dicom_bytes(), content_type='application/dicom')

        self.assertEqual(response.status_code, 200)
        referenced = json.loads(response.content)['00081199']['Value']
        self.assertEqual([item['00081155']['Value'][0] for item in referenced], [SOP_UID])
        mock_store.assert_awaited_once()
        mock_delete.assert_not_awaited()

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    async def test_a_single_instance_larger_than_the_request_body_cap_is_stored(self, mock_store, mock_delete):
        """Streamed like a multipart body, not read through request.body."""
        received = []

        async def store(dicom):
            dicom.seek(0)
            received.append(dicom.read())
            return _stored('orthanc-study-stow', 'orthanc-series-stow')

        mock_store.side_effect = store
        body = _dicom_bytes()

        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=len(body) // 4):
            response = await self.async_client.post(reverse('dicomweb-studies'), data=body, content_type='application/dicom', headers={'Authorization': f'Bearer {WRITE_TOKEN}'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(received, [body])

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_single_instance_of_a_series_of_another_album_is_refused(self, mock_store, mock_delete):
        """The single-instance body goes through the same ingestion checks as a multipart part."""
        mock_store.return_value = _stored('orthanc-study-other', 'orthanc-series-other')

        body = _dicom_bytes(study_uid=OTHER_STUDY_UID, series_uid=OTHER_SERIES_UID, sop_uid='1.2.840.333333.1.1.99')
        response = self._post(reverse('dicomweb-studies'), body=body, content_type='application/dicom')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._failure_reasons(response), [NOT_AUTHORIZED])
        mock_delete.assert_awaited_once_with('orthanc-new-instance')

    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_single_instance_in_study_rejects_mismatched_study(self, mock_store):
        url = reverse('dicomweb-study', kwargs={'study_uid': STUDY_UID})

        response = self._post(url, body=_dicom_bytes(study_uid='9.9.9.9'), content_type='application/dicom')

        self.assertEqual(response.status_code, 409)
        self.assertIn('00081198', json.loads(response.content))
        mock_store.assert_not_awaited()

    # ----------------------------------------- POST /studies/{study_uid}

    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_store_in_study_rejects_mismatched_study(self, mock_store):
        """Instance whose StudyInstanceUID != the URL's study -> rejected,
        nothing stored -> 409 + Failed SOP Sequence, Orthanc never called."""
        body = _multipart([_dicom_bytes(study_uid='9.9.9.9')])
        url = reverse('dicomweb-study', kwargs={'study_uid': STUDY_UID})

        response = self._post(url, body=body)

        self.assertEqual(response.status_code, 409)
        data = json.loads(response.content)
        self.assertIn('00081198', data)
        mock_store.assert_not_awaited()

    @patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
    @patch(STORE_IN_ORTHANC, new_callable=AsyncMock)
    def test_store_in_study_refuses_a_series_of_the_study_filed_in_another_album(self, mock_store, mock_delete):
        mock_store.return_value = _stored('orthanc-study-stow', 'orthanc-series-sibling')

        body = _multipart([_dicom_bytes(series_uid=SIBLING_SERIES_UID, sop_uid='1.2.840.222222.1.9.99')])
        response = self._post(reverse('dicomweb-study', kwargs={'study_uid': STUDY_UID}), body=body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._failure_reasons(response), [NOT_AUTHORIZED])
        self.assertFalse(self.album.series.filter(pk=self.sibling_series.pk).exists())
        mock_delete.assert_awaited_once_with('orthanc-new-instance')


class _BodyStream:
    """Stands in for the request: only read(size) is used by the parser."""

    def __init__(self, body: bytes):
        self._body = io.BytesIO(body)

    def read(self, size: int) -> bytes:
        return self._body.read(size)


class StowMultipartParsingTests(SimpleTestCase):
    def _parts(self, body: bytes, read_size: int) -> list[bytes]:
        async def collect():
            return [part.read() async for part in stow._iter_stow_parts(_BodyStream(body), BOUNDARY)]

        with patch.object(stow, '_READ_SIZE', read_size):
            return asyncio.run(collect())

    def test_parts_are_split_whatever_the_chunk_size(self):
        """Delimiters and headers straddle chunk boundaries at small read sizes."""
        instances = [_dicom_bytes(sop_uid=f'1.2.840.222222.1.1.{n}') for n in range(3)]
        body = _multipart(instances)

        for read_size in (1, 7, len(BOUNDARY) + 1, 1024 * 1024):
            with self.subTest(read_size=read_size):
                self.assertEqual(self._parts(body, read_size), instances)

    def test_preamble_and_closing_delimiter_yield_no_part(self):
        self.assertEqual(self._parts(b'preamble\r\n--STOWBOUNDARY--\r\n', 4), [])

    def test_crlf_ending_the_content_is_kept_only_the_one_of_the_delimiter_is_dropped(self):
        body = b'--STOWBOUNDARY\r\nContent-Type: application/dicom\r\n\r\nDICM\r\n\r\n--STOWBOUNDARY--'
        self.assertEqual(self._parts(body, 3), [b'DICM\r\n'])

    def test_a_part_without_content_or_with_oversized_headers_is_skipped(self):
        body = (
            b'--STOWBOUNDARY\r\nContent-Type: application/dicom\r\n\r\n\r\n' + b'--STOWBOUNDARY\r\nX-Junk: ' + b'x' * (stow._MAX_HEADERS_SIZE + 1) + b'\r\n' + _multipart([b'DICM'])
        )
        self.assertEqual(self._parts(body, 1024), [b'DICM'])

    def test_a_large_instance_is_written_to_a_file_never_held_in_memory(self):
        """An instance can weigh more than a gigabyte: the parser only ever buffers one chunk."""
        instance = bytes(range(256)) * 4096  # 1 MiB
        reader = stow._PartReader(_BodyStream(_multipart([instance])), BOUNDARY)
        largest_buffer = 0
        read = reader._read

        def recording_read():
            nonlocal largest_buffer
            more = read()
            largest_buffer = max(largest_buffer, len(reader._buffer))
            return more

        with patch.object(stow, '_READ_SIZE', 4096), patch.object(reader, '_read', recording_read):
            part = reader.next_part()

        self.assertEqual(part.read(), instance)
        self.assertLess(largest_buffer, 2 * 4096)
        self.assertIsNone(reader.next_part())

    def test_each_part_stays_open_for_its_ingestion(self):
        """PERF-11: a few parts are ingested at once, so a part is not closed when the next one is read: the caller closes it."""

        async def both_parts():
            parts = stow._iter_stow_parts(_BodyStream(_multipart([b'DICM-1', b'DICM-2'])), BOUNDARY)
            return [part async for part in parts]

        first, second = asyncio.run(both_parts())
        self.assertFalse(first.closed)
        self.assertEqual(first.read(), b'DICM-1')
        first.close()
        second.close()

    def test_store_closes_every_part_once_ingested(self):
        from unittest.mock import patch

        from apps.core.services.ingestion import IngestResult

        opened = []

        async def ingest_instance(dicom, **kwargs):
            opened.append(dicom)
            return IngestResult(sop_class_uid='1.2', sop_instance_uid=f'1.2.{len(opened)}', ok=True)

        async def store():
            request = _BodyStream(_multipart([b'DICM-1', b'DICM-2', b'DICM-3']))
            request.dicomweb_album = request.dicomweb_actor = None
            with patch.object(stow, 'ingest_instance', ingest_instance), patch.object(stow, '_iter_instances', lambda request: stow._iter_stow_parts(request, BOUNDARY)):
                return await stow._store(request)

        response = asyncio.run(store())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(opened), 3)
        self.assertTrue(all(part.closed for part in opened))
