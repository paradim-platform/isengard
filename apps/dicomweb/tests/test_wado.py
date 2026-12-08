"""
Core tests for WADO-RS endpoints: retrieve, rendered, metadata, frames.
"""

import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, patch

import httpx
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from pydicom import Dataset

from apps.albums.models import Album, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.core.services import orthanc
from apps.core.services.concurrency import ORTHANC_CONCURRENCY
from apps.dicomweb.tests.test_frame_transfer_syntax import dicom_file

RAW_TOKEN = 'test-wado-token'
STUDY_UID = '1.2.840.222222.1'
SERIES_UID_IN = '1.2.840.222222.1.1'
SERIES_UID_OUT = '1.2.840.222222.1.2'
INSTANCE_UID = '1.2.840.222222.1.1.1'
SECOND_STUDY_UID = '1.2.840.222222.2'
SECOND_SERIES_UID = '1.2.840.222222.2.1'
SECOND_SERIES_INSTANCE_UID = '1.2.840.222222.2.1.1'
OUT_OF_ALBUM_INSTANCE_UID = '1.2.840.222222.1.2.1'
FOREIGN_INSTANCE_UID = '1.2.840.333333.1.1.1'

FAKE_INSTANCES = [
    {'ID': 'orthanc-inst-1', 'MainDicomTags': {'SOPInstanceUID': INSTANCE_UID}},
    {'ID': 'orthanc-inst-2', 'MainDicomTags': {'SOPInstanceUID': '1.2.840.222222.1.1.2'}},
]


def _orthanc_instance(orthanc_id, parent_series, sop_instance_uid, index):
    """An instance the way Orthanc's /tools/find returns it with Expand."""
    return {
        'ID': orthanc_id,
        'Type': 'Instance',
        'ParentSeries': parent_series,
        'IndexInSeries': index,
        'FileSize': 1024,
        'FileUuid': f'uuid-{orthanc_id}',
        'Labels': [],
        'MainDicomTags': {'SOPInstanceUID': sop_instance_uid, 'InstanceNumber': str(index)},
    }


# Everything stored in Orthanc: the album's two series, the series of the same study left out of the album,
# and a series that belongs to another album only.
ORTHANC_INSTANCES = [
    _orthanc_instance('orthanc-inst-1', 'orthanc-series-in', INSTANCE_UID, 1),
    _orthanc_instance('orthanc-inst-2', 'orthanc-series-in', '1.2.840.222222.1.1.2', 2),
    _orthanc_instance('orthanc-inst-second', 'orthanc-series-second', SECOND_SERIES_INSTANCE_UID, 1),
    _orthanc_instance('orthanc-inst-out', 'orthanc-series-out', OUT_OF_ALBUM_INSTANCE_UID, 1),
    _orthanc_instance('orthanc-inst-foreign', 'orthanc-series-foreign', FOREIGN_INSTANCE_UID, 1),
]


def _orthanc_search(series_orthanc_id, fresh=False):
    """Stand-in for orthanc.series_instances: the instances Orthanc stores under that series, and only those."""
    return [instance for instance in ORTHANC_INSTANCES if instance['ParentSeries'] == series_orthanc_id]


def _orthanc_tags(instance_orthanc_id):
    """Stand-in for orthanc.instance_tags: the tags of one of ORTHANC_INSTANCES."""
    (instance,) = [instance for instance in ORTHANC_INSTANCES if instance['ID'] == instance_orthanc_id]
    return {**FAKE_TAGS, 'SOPInstanceUID': instance['MainDicomTags']['SOPInstanceUID']}


FAKE_TAGS = {
    'SOPInstanceUID': INSTANCE_UID,
    'Modality': 'CT',
    'PatientName': 'DOE^JOHN',
    'InstanceNumber': '1',
}

ACCEPT_BINARY = 'multipart/related; type="application/dicom"'
EXPLICIT_LE = '1.2.840.10008.1.2.1'
JPEG_LOSSLESS = '1.2.840.10008.1.2.4.70'
# What a viewer sends for a frame.
ACCEPT_ANY_FRAME = 'multipart/related; type=application/octet-stream; transfer-syntax=*'
ACCEPT_UNCOMPRESSED_FRAME = 'multipart/related; type="application/octet-stream"'


def _file(content: bytes) -> orthanc.FileStream:
    """An instance file the way Orthanc streams it."""
    return orthanc.FileStream(httpx.Response(200, content=content))


def _async_iter(items):
    """Stand-in for an async generator service, for use as a mock return value."""

    async def gen():
        for item in items:
            yield item

    return gen()


class WadoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        """Builds the fixtures once for the whole class."""
        user = User.objects.create_user(username='testuser', password='x')
        project = Project.objects.create(name='Proj wado')
        cls.album = Album.objects.create(name='Album wado', project=project)
        cls.album.stewards.add(user)  # a token only works while its creator keeps access to its album

        cls.study = Study.objects.create(
            orthanc_id='orthanc-study-w',
            uid=STUDY_UID,
            date='2026-01-01',
            time='12:00:00',
        )
        series_in = Series.objects.create(
            orthanc_id='orthanc-series-in',
            uid=SERIES_UID_IN,
            study=cls.study,
            modality='CT',
            date='2026-01-01',
            time='12:00:00',
        )
        # Same study, but deliberately NOT added to the album.
        Series.objects.create(
            orthanc_id='orthanc-series-out',
            uid=SERIES_UID_OUT,
            study=cls.study,
            modality='MR',
            date='2026-01-01',
            time='12:00:00',
        )
        # A second study of the album, with its own series.
        second_study = Study.objects.create(
            orthanc_id='orthanc-study-second',
            uid=SECOND_STUDY_UID,
            date='2026-01-02',
            time='12:00:00',
        )
        second_series = Series.objects.create(
            orthanc_id='orthanc-series-second',
            uid=SECOND_SERIES_UID,
            study=second_study,
            modality='CT',
            date='2026-01-02',
            time='12:00:00',
        )
        cls.album.series.add(series_in, second_series)

        Token.objects.create(
            hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(),
            description='read test token',
            created_by=user,
            album=cls.album,
            can_read=True,
        )

    # ------------------------------------------------------------ helpers

    def _get(self, url, accept=ACCEPT_BINARY, **params):
        """Authenticated GET using the test token."""
        return self.client.get(
            url,
            params,
            HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}',
            HTTP_ACCEPT=accept,
        )

    async def _aget(self, url, accept=ACCEPT_BINARY, **params):
        """Authenticated GET for the endpoints that stream their response.

        Those must be driven from a single event loop: an async generator
        started by the view is closed when its loop shuts down, so the sync
        client — one loop per call — would silently drain an empty stream.
        The async client is also closer to what daphne actually does.
        """
        return await self.async_client.get(
            url,
            params,
            headers={'authorization': f'Bearer {RAW_TOKEN}', 'accept': accept},
        )

    @staticmethod
    def _split_parts(content_type: str, body: bytes) -> list[bytes]:
        """Splits a multipart/related body the way a client would.

        If the boundary is missing from the Content-Type or malformed in the
        body, the test fails right here — that's intentional.
        """
        boundary = content_type.split('boundary=')[1].strip()
        chunks = body.split(f'--{boundary}'.encode())
        # chunks[0] is empty, chunks[-1] is the final "--".
        parts = []
        for chunk in chunks[1:-1]:
            _headers, _, payload = chunk.partition(b'\r\n\r\n')
            parts.append(payload.rstrip(b'\r\n'))
        return parts

    @staticmethod
    def _parts(response) -> list[bytes]:
        """Parts of a buffered multipart response."""
        return WadoTests._split_parts(response['Content-Type'], response.content)

    @staticmethod
    async def _astream_parts(response) -> list[bytes]:
        """Parts of a streamed multipart response, drained the way ASGI does."""
        body = b''.join([chunk async for chunk in response.streaming_content])
        return WadoTests._split_parts(response['Content-Type'], body)

    # --------------------------------------------------------------- auth

    def test_missing_token_returns_401(self):
        """Without an Authorization header, the API must deny access."""
        url = reverse('wado-series', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        self.assertEqual(self.client.get(url).status_code, 401)

    # ------------------------------------- GET /studies/{uid} (retrieve study)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    async def test_study_returns_multipart_of_album_instances(self, mock_instances, mock_file):
        """The study has 2 series in DB but the album only sees one:
        only the CT series' instances should come out."""
        mock_instances.return_value = FAKE_INSTANCES
        mock_file.side_effect = [_file(b'DICM-1'), _file(b'DICM-2')]

        response = await self._aget(reverse('dicomweb-study', kwargs={'study_uid': STUDY_UID}))

        self.assertEqual(response.status_code, 200)
        self.assertIn('multipart/related', response['Content-Type'])
        self.assertEqual(await self._astream_parts(response), [b'DICM-1', b'DICM-2'])
        # instances_of_series must be called ONLY for the album's series.
        mock_instances.assert_awaited_once_with('orthanc-series-in')

    def test_unknown_study_returns_404(self):
        response = self._get(reverse('dicomweb-study', kwargs={'study_uid': '9.9.9'}))
        self.assertEqual(response.status_code, 404)

    # ------------------------------ GET /studies/.../series/{uid} (retrieve series)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    async def test_series_returns_multipart(self, mock_instances, mock_file):
        mock_instances.return_value = FAKE_INSTANCES
        mock_file.side_effect = [_file(b'DICM-1'), _file(b'DICM-2')]

        url = reverse('wado-series', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        response = await self._aget(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(await self._astream_parts(response)), 2)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    async def test_series_is_streamed_lazily(self, mock_instances, mock_file):
        """The whole point of streaming: an instance is fetched only when the
        client pulls its part, so a multi-gigabyte series never sits in memory.

        Buffering the series would still produce a correct multipart body, which
        is why the other tests cannot catch the regression — only the download
        count at each step can.
        """
        mock_instances.return_value = FAKE_INSTANCES
        mock_file.side_effect = [_file(b'DICM-1'), _file(b'DICM-2')]

        url = reverse('wado-series', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        response = await self._aget(url)

        self.assertTrue(response.streaming)
        # No Content-Length: the total size is unknown, the body goes out chunked.
        self.assertNotIn('Content-Length', response)
        self.assertEqual(mock_file.await_count, 0, 'the view downloaded before returning')

        chunks = aiter(response.streaming_content)
        await anext(chunks)  # part header
        await anext(chunks)  # first instance payload
        self.assertEqual(mock_file.await_count, 1, 'the whole series was downloaded at once')

    def test_series_wrong_accept_returns_400(self):
        """A non-multipart Accept on a binary endpoint -> 400."""
        url = reverse('wado-series', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        self.assertEqual(self._get(url, accept='application/json').status_code, 400)

    # --------------------------- GET /studies/.../instances/{uid} (retrieve instance)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    async def test_instance_returns_single_part_multipart(self, mock_search, mock_file):
        mock_file.return_value = _file(b'DICM-1')

        url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
            },
        )
        response = await self._aget(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(await self._astream_parts(response), [b'DICM-1'])
        mock_search.assert_awaited_once_with('orthanc-series-in', fresh=False)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock, side_effect=orthanc.OrthancNotFound('gone'))
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    async def test_instance_orthanc_no_longer_holds_returns_404_not_a_broken_stream(self, mock_search, mock_file):
        """The file is opened before the response starts, so that Orthanc's error can still be its status."""
        url = reverse('wado-instance', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN, 'instance_uid': INSTANCE_UID})

        self.assertEqual((await self._aget(url)).status_code, 404)

    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_unknown_instance_returns_404(self, mock_search):
        url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': '9.9.9',
            },
        )
        self.assertEqual(self._get(url).status_code, 404)

    # ------------------------------------------- GET .../instances/{uid}/rendered

    @patch('apps.core.services.orthanc.instance_rendered', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_rendered_defaults_to_jpeg(self, mock_search, mock_rendered):
        mock_rendered.return_value = b'\xff\xd8fake-jpeg'

        url = reverse(
            'wado-instance-rendered',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
            },
        )
        response = self._get(url, accept='image/jpeg')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertEqual(response.content, b'\xff\xd8fake-jpeg')

    @patch('apps.core.services.orthanc.instance_rendered', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_rendered_png_when_requested(self, mock_search, mock_rendered):
        mock_rendered.return_value = b'\x89PNGfake'

        url = reverse(
            'wado-instance-rendered',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
            },
        )
        response = self._get(url, accept='image/png')

        self.assertEqual(response['Content-Type'], 'image/png')
        # The media type must also be requested from Orthanc (3rd positional argument).
        self.assertEqual(mock_rendered.await_args.args[2], 'image/png')

    @patch('apps.core.services.orthanc.instance_rendered', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_rendered_maps_dicomweb_params_to_orthanc(self, mock_search, mock_rendered):
        """quality/viewport/window must be translated into Orthanc params."""
        mock_rendered.return_value = b'img'

        url = reverse(
            'wado-instance-rendered',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
            },
        )
        self._get(url, accept='image/jpeg', quality='80', viewport='512,256', window='400,2000')

        params = mock_rendered.await_args.args[1]
        self.assertEqual(params.get('quality'), '80')
        self.assertEqual(params.get('width'), '512')
        self.assertEqual(params.get('height'), '256')
        self.assertEqual(params.get('window-center'), '400')
        self.assertEqual(params.get('window-width'), '2000')

    # ---------------------------------------------- GET .../series/{uid}/rendered

    @patch('apps.core.services.orthanc.rendered_instances_of_series')
    async def test_series_rendered_returns_multipart_images(self, mock_rendered):
        mock_rendered.return_value = _async_iter([b'IMG-1', b'IMG-2'])

        url = reverse('wado-series-rendered', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        response = await self._aget(url, accept='image/jpeg')

        self.assertEqual(response.status_code, 200)
        self.assertIn('multipart/related', response['Content-Type'])
        self.assertIn('image/jpeg', response['Content-Type'])
        self.assertEqual(await self._astream_parts(response), [b'IMG-1', b'IMG-2'])

    @patch('apps.core.services.orthanc.rendered_instances_of_series')
    def test_series_rendered_empty_returns_404(self, mock_rendered):
        """Series with no renderable instance (e.g. only SR) -> 404, not an empty multipart."""
        mock_rendered.return_value = _async_iter([])

        url = reverse('wado-series-rendered', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        self.assertEqual(self._get(url, accept='image/jpeg').status_code, 404)

    # -------------------------------------------------- GET /studies/{uid}/metadata

    @patch('apps.core.services.orthanc.instance_tags', side_effect=_orthanc_tags)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_study_metadata_is_the_dicom_json_of_the_instances_of_the_album_series_only(self, mock_search, mock_tags):
        """The study also holds a series left out of the album: it is neither listed nor read in Orthanc."""
        response = self._get(reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID}), accept='application/dicom+json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/dicom+json')
        datasets = [Dataset.from_json(json.dumps(item)) for item in json.loads(response.content)]
        self.assertEqual([ds.SOPInstanceUID for ds in datasets], [INSTANCE_UID, '1.2.840.222222.1.1.2'])
        self.assertEqual(str(datasets[0].PatientName), 'DOE^JOHN')
        mock_search.assert_awaited_once_with('orthanc-series-in')
        self.assertEqual([call.args for call in mock_tags.await_args_list], [('orthanc-inst-1',), ('orthanc-inst-2',)])

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_study_metadata_goes_series_after_series_whatever_order_orthanc_answers_in(self, mock_instances):
        """Series in the order of their UID, each instance in the order of its series; read a few at a time, never more than the limit."""
        # Added after the CT series, but its UID sorts first.
        first = Series.objects.create(orthanc_id='orthanc-series-first', uid='1.2.840.222222.1.0', study=self.study, modality='SEG')
        self.album.series.add(first)
        series_uids = {'orthanc-series-first': first.uid, 'orthanc-series-in': SERIES_UID_IN}
        per_series = 2 * ORTHANC_CONCURRENCY
        mock_instances.side_effect = lambda series_orthanc_id: [{'ID': f'{series_orthanc_id}/{index}'} for index in range(per_series)]
        expected = [(uid, f'{uid}.{index}') for uid in (first.uid, SERIES_UID_IN) for index in range(per_series)]
        in_flight = 0
        peak = 0

        async def instance_tags(orthanc_id):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            series_orthanc_id, index = orthanc_id.split('/')
            series_uid = series_uids[series_orthanc_id]
            # The later instances answer first: the order of the response must not depend on it.
            await asyncio.sleep(0.001 * (len(expected) - expected.index((series_uid, f'{series_uid}.{index}'))))
            in_flight -= 1
            return {'SeriesInstanceUID': series_uid, 'SOPInstanceUID': f'{series_uid}.{index}'}

        with patch('apps.core.services.orthanc.instance_tags', new=instance_tags):
            response = self._get(reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID}), accept='application/dicom+json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(peak, ORTHANC_CONCURRENCY)
        self.assertEqual([(item['0020000E']['Value'][0], item['00080018']['Value'][0]) for item in json.loads(response.content)], expected)

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_metadata_of_a_study_out_of_the_album_is_not_served(self, mock_instances):
        """Unknown, or held by another album only: 404 before any call to Orthanc."""
        foreign = Study.objects.create(orthanc_id='orthanc-study-foreign', uid='1.2.840.333333.1')
        Series.objects.create(orthanc_id='orthanc-series-foreign', uid='1.2.840.333333.1.1', study=foreign, modality='CT')

        for study_uid in ('9.9.9', foreign.uid):
            with self.subTest(study_uid=study_uid):
                response = self._get(reverse('wado-study-metadata', kwargs={'study_uid': study_uid}), accept='application/dicom+json')

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response['Content-Type'], 'application/dicom+json')
        mock_instances.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock, return_value=[])
    def test_study_metadata_without_any_instance_left_in_orthanc_returns_404(self, _):
        response = self._get(reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID}), accept='application/dicom+json')

        self.assertEqual(response.status_code, 404)

    def test_study_metadata_wrong_accept_returns_400(self):
        """A multipart Accept on a metadata endpoint -> 400."""
        self.assertEqual(self._get(reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID})).status_code, 400)

    # ---------------------------------------------- GET .../series/{uid}/metadata

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_series_metadata_is_valid_dicom_json(self, mock_instances, mock_tags):
        """The response must be an annex F array that a pydicom client can read back."""
        mock_instances.return_value = FAKE_INSTANCES
        mock_tags.return_value = FAKE_TAGS

        url = reverse('wado-series-metadata', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        response = self._get(url, accept='application/dicom+json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/dicom+json')
        datasets = [Dataset.from_json(json.dumps(item)) for item in json.loads(response.content)]
        self.assertEqual(len(datasets), 2)  # one dataset per instance
        self.assertEqual(datasets[0].Modality, 'CT')
        self.assertEqual(str(datasets[0].PatientName), 'DOE^JOHN')

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_series_metadata_reads_several_instances_at_once_but_no_more_than_the_limit(self, mock_instances):
        """The tags of the instances are read from Orthanc a few at a time, and answered in the order of the series."""
        instance_count = 3 * ORTHANC_CONCURRENCY
        mock_instances.return_value = [{'ID': f'orthanc-inst-{index}'} for index in range(instance_count)]
        in_flight = 0
        peak = 0

        async def instance_tags(orthanc_id):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            # The later instances answer first: the order of the response must not depend on it.
            await asyncio.sleep(0.001 * (instance_count - int(orthanc_id.rsplit('-', 1)[1])))
            in_flight -= 1
            return {'SOPInstanceUID': f'1.2.840.222222.1.1.{orthanc_id.rsplit("-", 1)[1]}'}

        url = reverse('wado-series-metadata', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN})
        with patch('apps.core.services.orthanc.instance_tags', new=instance_tags):
            response = self._get(url, accept='application/dicom+json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(peak, ORTHANC_CONCURRENCY)
        uids = [item['00080018']['Value'][0] for item in json.loads(response.content)]
        self.assertEqual(uids, [f'1.2.840.222222.1.1.{index}' for index in range(instance_count)])

    # ------------------------------------------- GET .../instances/{uid}/metadata

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_metadata_is_single_dataset_array(self, mock_search, mock_tags):
        mock_tags.return_value = FAKE_TAGS

        url = reverse(
            'wado-instance-metadata',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
            },
        )
        response = self._get(url, accept='application/dicom+json')

        payload = json.loads(response.content)
        self.assertEqual(len(payload), 1)  # the standard requires an array, even for 1
        ds = Dataset.from_json(json.dumps(payload[0]))
        self.assertEqual(ds.SOPInstanceUID, INSTANCE_UID)

    # ------------------------------------------------ GET .../frames/{frames}

    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=EXPLICIT_LE)
    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_frames_converts_one_based_to_zero_based(self, mock_search, mock_frame, _):
        """DICOMweb counts from 1, Orthanc from 0: this test verifies
        the conversion, THE classic pitfall of this endpoint."""
        mock_frame.side_effect = [b'FRAME-1', b'FRAME-2']

        url = reverse(
            'wado-instance-frames',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
                'frames': '1,2',
            },
        )
        response = self._get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._parts(response), [b'FRAME-1', b'FRAME-2'])
        called_indices = [call.args[1] for call in mock_frame.await_args_list]
        self.assertEqual(called_indices, [0, 1])

    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_frames_zero_returns_400(self, mock_search):
        """Frame numbers are 1-based: 0 is invalid."""

        url = reverse(
            'wado-instance-frames',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
                'frames': '0',
            },
        )
        self.assertEqual(self._get(url).status_code, 400)

    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=EXPLICIT_LE)
    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_frames_out_of_range_returns_404(self, mock_search, mock_frame, _):
        """Orthanc returns 404 for an out-of-range frame -> our API does too."""
        mock_frame.side_effect = orthanc.OrthancNotFound('frame 98')

        url = reverse(
            'wado-instance-frames',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': INSTANCE_UID,
                'frames': '99',
            },
        )
        self.assertEqual(self._get(url).status_code, 404)

    # ------------------- frames: transfer syntax negotiation (PS3.18 §8.7.3.5)

    def _frames_url(self, frames: str = '1') -> str:
        return reverse('wado-instance-frames', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN, 'instance_uid': INSTANCE_UID, 'frames': frames})

    @staticmethod
    def _part_content_types(response) -> list[str]:
        return [line.split(':', 1)[1].strip() for line in response.content.decode('latin-1').split('\r\n') if line.lower().startswith('content-type:')]

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=JPEG_LOSSLESS)
    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock, return_value=b'\xff\xd8JPEG')
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_compressed_frame_goes_as_stored_labelled_with_its_transfer_syntax_when_any_is_accepted(self, mock_search, mock_frame, _, mock_file):
        """THE grey viewer images: a JPEG Lossless frame used to go out labelled as uncompressed pixels."""
        response = self._get(self._frames_url(), accept=ACCEPT_ANY_FRAME)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._parts(response), [b'\xff\xd8JPEG'])
        self.assertEqual(self._part_content_types(response), [f'image/jpeg; transfer-syntax={JPEG_LOSSLESS}'])
        self.assertIn(f'type="image/jpeg; transfer-syntax={JPEG_LOSSLESS}"', response['Content-Type'])
        mock_file.assert_not_awaited()

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=JPEG_LOSSLESS)
    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_compressed_frame_is_transcoded_when_uncompressed_pixels_are_asked(self, mock_search, mock_frame, _, mock_file):
        pixels = bytes(range(16))  # 2 frames of 2x2 pixels on 16 bits, once Orthanc has transcoded the instance
        mock_file.return_value = _file(dicom_file(2, 2, 16, 2, pixels).getvalue())

        response = self._get(self._frames_url('2,1'), accept=ACCEPT_UNCOMPRESSED_FRAME)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._parts(response), [pixels[8:], pixels[:8]])
        self.assertEqual(self._part_content_types(response), [f'application/octet-stream; transfer-syntax={EXPLICIT_LE}'] * 2)
        mock_file.assert_awaited_once_with('orthanc-inst-1', transcode=EXPLICIT_LE)
        mock_frame.assert_not_awaited()

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=JPEG_LOSSLESS)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_transcoded_frame_out_of_range_returns_404(self, mock_search, _, mock_file):
        mock_file.return_value = _file(dicom_file(2, 2, 16, 1, bytes(8)).getvalue())

        self.assertEqual(self._get(self._frames_url('2'), accept=ACCEPT_UNCOMPRESSED_FRAME).status_code, 404)

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.instance_transfer_syntax', new_callable=AsyncMock, return_value=EXPLICIT_LE)
    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock, return_value=b'RAW')
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_uncompressed_frame_goes_as_stored_whatever_is_accepted(self, mock_search, mock_frame, _, mock_file):
        for accept in (ACCEPT_ANY_FRAME, ACCEPT_UNCOMPRESSED_FRAME):
            with self.subTest(accept=accept):
                response = self._get(self._frames_url(), accept=accept)

                self.assertEqual(self._parts(response), [b'RAW'])
                self.assertEqual(self._part_content_types(response), [f'application/octet-stream; transfer-syntax={EXPLICIT_LE}'])
        mock_file.assert_not_awaited()

    # ------------------- instance scope (SEC-6): only instances of the series named in the URL are served

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_of_another_album_is_not_served(self, mock_search, mock_file):
        mock_file.return_value = _file(b'DICM-foreign')

        url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': FOREIGN_INSTANCE_UID,
            },
        )
        response = self._get(url)

        self.assertEqual(response.status_code, 404)
        mock_file.assert_not_awaited()

    @patch('apps.core.services.orthanc.instance_rendered', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_rendered_instance_of_another_album_is_not_served(self, mock_search, mock_rendered):
        mock_rendered.return_value = b'\xff\xd8foreign-jpeg'

        url = reverse(
            'wado-instance-rendered',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': FOREIGN_INSTANCE_UID,
            },
        )
        response = self._get(url, accept='image/jpeg')

        self.assertEqual(response.status_code, 404)
        mock_rendered.assert_not_awaited()

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_metadata_of_an_instance_of_another_album_is_not_served(self, mock_search, mock_tags):
        mock_tags.return_value = FAKE_TAGS

        url = reverse(
            'wado-instance-metadata',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': FOREIGN_INSTANCE_UID,
            },
        )
        response = self._get(url, accept='application/dicom+json')

        self.assertEqual(response.status_code, 404)
        mock_tags.assert_not_awaited()

    @patch('apps.core.services.orthanc.instance_frame_raw', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_frames_of_an_instance_of_another_album_are_not_served(self, mock_search, mock_frame):
        mock_frame.return_value = b'FRAME-foreign'

        url = reverse(
            'wado-instance-frames',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': FOREIGN_INSTANCE_UID,
                'frames': '1',
            },
        )
        response = self._get(url)

        self.assertEqual(response.status_code, 404)
        mock_frame.assert_not_awaited()

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    def test_instance_of_a_series_of_the_same_study_left_out_of_the_album_is_not_served(self, mock_search, mock_file):
        mock_file.return_value = _file(b'DICM-out')

        url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': OUT_OF_ALBUM_INSTANCE_UID,
            },
        )
        response = self._get(url)

        self.assertEqual(response.status_code, 404)
        mock_file.assert_not_awaited()

    @patch('apps.core.services.orthanc.open_instance_file', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', side_effect=_orthanc_search)
    async def test_instance_is_only_served_under_its_own_series(self, mock_search, mock_file):
        """Both series belong to the album: the instance of one must not be reachable through the other."""
        mock_file.return_value = _file(b'DICM-second')

        wrong_series_url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': STUDY_UID,
                'series_uid': SERIES_UID_IN,
                'instance_uid': SECOND_SERIES_INSTANCE_UID,
            },
        )
        own_series_url = reverse(
            'wado-instance',
            kwargs={
                'study_uid': SECOND_STUDY_UID,
                'series_uid': SECOND_SERIES_UID,
                'instance_uid': SECOND_SERIES_INSTANCE_UID,
            },
        )

        self.assertEqual((await self._aget(wrong_series_url)).status_code, 404)
        own_series_response = await self._aget(own_series_url)
        self.assertEqual(own_series_response.status_code, 200)
        self.assertEqual(await self._astream_parts(own_series_response), [b'DICM-second'])
