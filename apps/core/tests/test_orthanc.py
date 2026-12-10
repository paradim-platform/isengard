"""The Orthanc service: one client, explicit timeouts and auth, typed errors, streaming and the series cache.

Orthanc is answered by an httpx.MockTransport plugged into the service's own client factory: the request building,
status mapping and caching code under test is the real one. Outages are reproduced with a real call to a closed port.
"""

import asyncio
import base64
import io
import json
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from asgiref.sync import async_to_sync
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.core.services import orthanc
from apps.core.services.concurrency import ORTHANC_CONCURRENCY

ORTHANC_SETTINGS = {'ORTHANC_URL': 'http://orthanc.test:8042/', 'ORTHANC_USERNAME': 'user', 'ORTHANC_PASSWORD': 'secret'}
DEAD_ORTHANC = {'ORTHANC_URL': 'http://127.0.0.1:9', 'ORTHANC_USERNAME': 'x', 'ORTHANC_PASSWORD': 'x'}


@contextmanager
def fake_orthanc(handler):
    """Orthanc answered by ``handler(request) -> httpx.Response``; yields the list of requests it received."""
    requests = []

    def recording_handler(request):
        requests.append(request)
        return handler(request)

    def new_client():
        return httpx.AsyncClient(**orthanc._client_options(), transport=httpx.MockTransport(recording_handler))

    with override_settings(ORTHANC=ORTHANC_SETTINGS), patch.object(orthanc, '_new_client', new_client):
        yield requests


def run(coroutine_function, *args):
    return async_to_sync(coroutine_function)(*args)


async def collect(iterator) -> list[bytes]:
    return [chunk async for chunk in iterator]


@override_settings(ORTHANC=ORTHANC_SETTINGS)
class TestConfiguration(SimpleTestCase):
    """URL, credentials, TLS and timeouts all come from settings.ORTHANC, through this module only."""

    def test_requests_go_to_the_configured_url_with_its_credentials(self):
        with fake_orthanc(lambda request: httpx.Response(200, json={'Version': '1.12'})) as requests:
            run(orthanc.ping)

        self.assertEqual(str(requests[0].url), 'http://orthanc.test:8042/system')
        self.assertEqual(requests[0].headers['Authorization'], 'Basic ' + base64.b64encode(b'user:secret').decode())

    def test_metadata_calls_get_the_metadata_timeout(self):
        with fake_orthanc(lambda request: httpx.Response(200, json={})) as requests:
            run(orthanc.study_tags, 'study')

        self.assertEqual(requests[0].extensions['timeout'], orthanc.METADATA_TIMEOUT.as_dict())

    def test_uploads_get_a_long_timeout(self):
        stored = {'ID': 'i', 'ParentSeries': 's', 'Status': 'Success'}
        with fake_orthanc(lambda request: httpx.Response(200, json=stored)) as requests:
            run(orthanc.post_instance, io.BytesIO(b'DICM'))

        self.assertEqual(requests[0].extensions['timeout'], orthanc.TRANSFER_TIMEOUT.as_dict())
        self.assertEqual(requests[0].headers['Content-Type'], 'application/dicom')
        self.assertEqual(requests[0].content, b'DICM')
        self.assertEqual(requests[0].headers['Content-Length'], '4')

    def test_an_instance_is_streamed_from_its_file(self):
        """An instance can weigh more than a gigabyte: it is sent chunk by chunk, from the start of the file wherever it was read up to."""
        content = bytes(range(256)) * 16
        dicom = io.BytesIO(content)
        dicom.seek(100)
        stored = {'ID': 'i', 'ParentSeries': 's', 'Status': 'Success'}
        with fake_orthanc(lambda request: httpx.Response(200, json=stored)) as requests, patch.object(orthanc, '_FILE_CHUNK_SIZE', 1000):
            run(orthanc.post_instance, dicom)

        self.assertEqual(requests[0].content, content)
        self.assertEqual(requests[0].headers['Content-Length'], str(len(content)))
        self.assertNotIn('Transfer-Encoding', requests[0].headers)

    def test_an_instance_orthanc_cannot_write_to_its_storage_is_an_outage(self):
        # What the object storage plugin answers when its bucket is over quota (2026-11-01, production).
        refused = {'HttpStatus': 500, 'Message': 'Error in the plugin implementing a custom storage area', 'OrthancStatus': 32, 'Uri': '/instances'}
        with fake_orthanc(lambda request: httpx.Response(500, json=refused)), self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.post_instance, io.BytesIO(b'DICM'))

    def test_tls_is_verified_by_default(self):
        self.assertIs(orthanc._verify_option(), True)

    @override_settings(ORTHANC={**ORTHANC_SETTINGS, 'VERIFY_SSL': False})
    def test_tls_verification_can_only_be_disabled_explicitly(self):
        with self.assertLogs('apps.core.services.orthanc', level='WARNING'):
            self.assertIs(orthanc._verify_option(), False)

    @override_settings(ORTHANC={**ORTHANC_SETTINGS, 'ORTHANC_URL': ''})
    def test_a_missing_url_is_a_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured):
            run(orthanc.ping)


class TestClientLifecycle(SimpleTestCase):
    """A single client per event loop, i.e. per Uvicorn worker, closed at shutdown."""

    def tearDown(self):
        orthanc._reset()

    @override_settings(ORTHANC=ORTHANC_SETTINGS)
    def test_one_client_is_shared_by_every_call_of_a_loop(self):
        async def two_clients():
            return orthanc._get_client(), orthanc._get_client()

        first, second = run(two_clients)

        self.assertIs(first, second)

    @override_settings(ORTHANC=ORTHANC_SETTINGS)
    def test_aclose_closes_the_client(self):
        async def open_then_close():
            client = orthanc._get_client()
            await orthanc.aclose()
            return client

        self.assertTrue(run(open_then_close).is_closed)

    def test_changing_the_settings_drops_the_client(self):
        async def client():
            return orthanc._get_client()

        with override_settings(ORTHANC=ORTHANC_SETTINGS):
            run(client)
        self.assertIsNone(orthanc._client)

    @override_settings(ORTHANC=ORTHANC_SETTINGS)
    def test_asgi_lifespan_shutdown_closes_the_client(self):
        from config.asgi import application

        async def lifespan():
            client = orthanc._get_client()
            messages = iter([{'type': 'lifespan.startup'}, {'type': 'lifespan.shutdown'}])
            sent = []

            async def receive():
                return next(messages)

            async def send(message):
                sent.append(message['type'])

            await application({'type': 'lifespan'}, receive, send)
            return client, sent

        client, sent = run(lifespan)

        self.assertEqual(sent, ['lifespan.startup.complete', 'lifespan.shutdown.complete'])
        self.assertTrue(client.is_closed)


class TestErrorMapping(SimpleTestCase):
    """Every failure is an OrthancError, whose status is the one Isengard answers with."""

    def _error_for(self, handler) -> orthanc.OrthancError:
        with fake_orthanc(handler), self.assertRaises(orthanc.OrthancError) as caught:
            run(orthanc.study_tags, 'study')
        return caught.exception

    def test_unknown_resource_is_not_found(self):
        error = self._error_for(lambda request: httpx.Response(404))
        self.assertIsInstance(error, orthanc.OrthancNotFound)
        self.assertEqual(error.status_code, 404)

    def test_an_orthanc_error_is_a_rejection(self):
        for status in (400, 500):
            with self.subTest(status=status):
                error = self._error_for(lambda request, status=status: httpx.Response(status))
                self.assertIsInstance(error, orthanc.OrthancRejected)
                self.assertEqual(error.status_code, 502)

    def test_an_orthanc_reporting_itself_unavailable_is_unavailable(self):
        error = self._error_for(lambda request: httpx.Response(503))
        self.assertIsInstance(error, orthanc.OrthancUnavailable)

    def test_an_orthanc_whose_storage_fails_is_unavailable(self):
        """Orthanc answers 500 when its storage area or its database fails (a full disk, an object storage over quota): not the request's fault."""
        for orthanc_status in (11, 14, 19, 31, 32):
            with self.subTest(orthanc_status=orthanc_status):
                error = self._error_for(lambda request, s=orthanc_status: httpx.Response(500, json={'HttpStatus': 500, 'OrthancStatus': s}))
                self.assertIsInstance(error, orthanc.OrthancUnavailable)
                self.assertEqual(error.status_code, 503)

    def test_any_other_internal_error_of_orthanc_is_a_rejection(self):
        for body in ({'HttpStatus': 500, 'OrthancStatus': -1}, {'HttpStatus': 500, 'OrthancStatus': 2}, ['not', 'an', 'error']):
            with self.subTest(body=body):
                error = self._error_for(lambda request, body=body: httpx.Response(500, json=body))
                self.assertIsInstance(error, orthanc.OrthancRejected)

    def test_a_timeout_is_unavailable(self):
        def time_out(request):
            raise httpx.ReadTimeout('too slow', request=request)

        error = self._error_for(time_out)
        self.assertIsInstance(error, orthanc.OrthancUnavailable)
        self.assertEqual(error.status_code, 503)

    @override_settings(ORTHANC=DEAD_ORTHANC)
    def test_an_unreachable_orthanc_is_unavailable(self):
        with self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.study_tags, 'study')

    @override_settings(ORTHANC=DEAD_ORTHANC)
    def test_the_error_does_not_leak_the_orthanc_url(self):
        with self.assertRaises(orthanc.OrthancUnavailable) as caught:
            run(orthanc.study_tags, 'study')
        self.assertNotIn('127.0.0.1', str(caught.exception))


class TestStudiesTags(SimpleTestCase):
    """The tags of many studies with one POST /tools/find on their UIDs, answered like GET /studies/{id} (checked against
    Orthanc 26.4.2 and 26.11.1: the same keys, the same MainDicomTags and PatientMainDicomTags)."""

    @staticmethod
    def study(orthanc_id, uid, patient_id='P1'):
        return {'ID': orthanc_id, 'Type': 'Study', 'MainDicomTags': {'StudyInstanceUID': uid}, 'PatientMainDicomTags': {'PatientID': patient_id}}

    @staticmethod
    def finding(holdings):
        """Orthanc holding ``holdings``: its find answers those whose UID is in the list asked for."""

        def handler(request):
            uids = json.loads(request.content)['Query']['StudyInstanceUID'].split('\\')
            return httpx.Response(200, json=[study for study in holdings if study['MainDicomTags']['StudyInstanceUID'] in uids])

        return handler

    def test_one_find_on_the_list_of_uids(self):
        holdings = [self.study('a', '1.2.1'), self.study('b', '1.2.2')]
        with fake_orthanc(self.finding(holdings)) as requests:
            tags = run(orthanc.studies_tags, [('a', '1.2.1'), ('b', '1.2.2')])

        self.assertEqual(tags, {'a': holdings[0], 'b': holdings[1]})
        self.assertEqual(len(requests), 1)
        self.assertEqual((requests[0].method, requests[0].url.path), ('POST', '/tools/find'))
        self.assertEqual(json.loads(requests[0].content), {'Level': 'Study', 'Expand': True, 'Query': {'StudyInstanceUID': '1.2.1\\1.2.2'}})
        self.assertEqual(requests[0].extensions['timeout'], orthanc.METADATA_TIMEOUT.as_dict())

    def test_the_study_of_another_patient_with_the_same_uid_is_left_out(self):
        """Orthanc tells studies apart by PatientID too: the other one is not in the scope, its patient's tags never come out."""
        mine, theirs = self.study('mine', '1.2.1'), self.study('theirs', '1.2.1', patient_id='OTHER')
        with fake_orthanc(self.finding([theirs, mine])):
            self.assertEqual(run(orthanc.studies_tags, [('mine', '1.2.1')]), {'mine': mine})

    def test_a_study_orthanc_does_not_return_is_missing(self):
        """No longer in Orthanc, or the find cut short by its LimitFindResults option: the caller reads it alone."""
        with fake_orthanc(self.finding([self.study('a', '1.2.1')])):
            self.assertEqual(list(run(orthanc.studies_tags, [('a', '1.2.1'), ('lost', '1.2.2')])), ['a'])

    def test_a_uid_that_would_change_the_match_is_not_sent(self):
        """In a find, a backslash separates the values of a list, and * or ? are wildcards."""
        with fake_orthanc(self.finding([self.study('a', '1.2.1')])) as requests:
            tags = run(orthanc.studies_tags, [('a', '1.2.1'), ('b', '1.2\\3'), ('c', '1.2.*'), ('d', '')])

        self.assertEqual(list(tags), ['a'])
        self.assertEqual(json.loads(requests[0].content)['Query'], {'StudyInstanceUID': '1.2.1'})

    def test_no_study_no_call(self):
        with fake_orthanc(self.finding([])) as requests:
            self.assertEqual(run(orthanc.studies_tags, []), {})
        self.assertEqual(requests, [])

    def test_many_studies_take_one_find_per_batch_several_at_once_but_no_more_than_the_limit(self):
        studies = [(f'study-{index}', f'1.2.{index}') for index in range(20 * orthanc.STUDY_FIND_BATCH)]
        holdings = [self.study(orthanc_id, uid) for orthanc_id, uid in studies]
        handle = self.finding(holdings)
        in_flight = 0
        peak = 0

        async def handler(request):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return handle(request)

        with fake_orthanc(handler) as requests:
            tags = run(orthanc.studies_tags, studies)

        self.assertEqual(len(tags), len(studies))
        self.assertEqual(len(requests), 20)
        self.assertTrue(all(len(json.loads(request.content)['Query']['StudyInstanceUID'].split('\\')) == orthanc.STUDY_FIND_BATCH for request in requests))
        self.assertEqual(peak, ORTHANC_CONCURRENCY)

    def test_an_orthanc_failure_is_raised(self):
        with fake_orthanc(lambda request: httpx.Response(503)), self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.studies_tags, [('a', '1.2.1')])


class TestSeriesInstances(SimpleTestCase):
    INSTANCES = [
        {'ID': 'inst-1', 'MainDicomTags': {'SOPInstanceUID': '1.2.3.1'}},
        {'ID': 'inst-2', 'MainDicomTags': {'SOPInstanceUID': '1.2.3.2'}},
    ]

    def _orthanc(self):
        def handler(request):
            if request.method == 'POST':
                return httpx.Response(200, json={'ID': 'new', 'ParentSeries': 'series', 'Status': 'Success'})
            return httpx.Response(200, json=self.INSTANCES)

        return fake_orthanc(handler)

    def test_listing_is_cached_briefly(self):
        with self._orthanc() as requests:
            run(orthanc.series_instances, 'series')
            run(orthanc.series_instances, 'series')

        self.assertEqual(len(requests), 1)

    def test_storing_an_instance_in_the_series_drops_its_cache(self):
        with self._orthanc() as requests:
            run(orthanc.series_instances, 'series')
            run(orthanc.post_instance, io.BytesIO(b'DICM'))
            run(orthanc.series_instances, 'series')

        self.assertEqual([request.method for request in requests], ['GET', 'POST', 'GET'])

    def test_the_cache_expires(self):
        with self._orthanc() as requests, patch.object(orthanc, '_now', side_effect=[0.0, orthanc.SERIES_INSTANCES_TTL + 1]):
            run(orthanc.series_instances, 'series')
            run(orthanc.series_instances, 'series')

        self.assertEqual(len(requests), 2)

    def test_an_instance_is_only_found_in_its_own_series(self):
        with self._orthanc() as requests:
            self.assertEqual(run(orthanc.find_instance_in_series, 'series', '1.2.3.2'), 'inst-2')
            self.assertIsNone(run(orthanc.find_instance_in_series, 'series', '9.9.9'))

        self.assertEqual({request.url.path for request in requests}, {'/series/series/instances'})

    def test_an_instance_stored_since_the_listing_is_still_found(self):
        """Stored through another worker, whose cache this one does not share: a miss lists the series again."""
        listings = [self.INSTANCES, [*self.INSTANCES, {'ID': 'inst-3', 'MainDicomTags': {'SOPInstanceUID': '1.2.3.3'}}]]
        with fake_orthanc(lambda request: httpx.Response(200, json=listings.pop(0))) as requests:
            run(orthanc.series_instances, 'series')
            self.assertEqual(run(orthanc.find_instance_in_series, 'series', '1.2.3.3'), 'inst-3')

        self.assertEqual(len(requests), 2)


def _ct_series(request):
    if request.url.path == '/series/abc':
        return httpx.Response(200, json={'MainDicomTags': {'Modality': 'CT'}, 'Instances': ['inst1']})
    return httpx.Response(200, content=b'JPEG-BYTES')


class TestRenderThumbnail(SimpleTestCase):
    """Orthanc renders the first instance of a series; a series with nothing to preview gets None (a generic image is shown)."""

    def test_returns_a_small_jpeg_of_the_first_instance(self):
        with fake_orthanc(_ct_series) as requests:
            content = run(orthanc.render_thumbnail, 'abc')

        self.assertEqual(content, b'JPEG-BYTES')
        self.assertEqual(requests[1].url.path, '/instances/inst1/rendered')
        self.assertEqual(dict(requests[1].url.params), {'quality': '30', 'width': str(orthanc.THUMBNAIL_SIZE), 'height': str(orthanc.THUMBNAIL_SIZE)})

    def test_does_not_render_the_modalities_without_a_useful_preview(self):
        for modality in ('SR', 'SEG', 'PR', 'KO', 'RTDOSE', 'RTSTRUCT', 'RTPLAN', 'RTRECORD', 'REG', 'FID', 'RWV', 'DOC', 'M3D', 'ECG', 'NM', 'PT', 'SM'):
            series = {'MainDicomTags': {'Modality': modality}, 'Instances': ['i']}
            with self.subTest(modality), fake_orthanc(lambda request, series=series: httpx.Response(200, json=series)) as requests:
                self.assertIsNone(run(orthanc.render_thumbnail, 'abc'))
                self.assertEqual([request.url.path for request in requests], ['/series/abc'])

    def test_none_for_an_empty_or_missing_series(self):
        with fake_orthanc(lambda request: httpx.Response(200, json={'MainDicomTags': {'Modality': 'CT'}, 'Instances': []})):
            self.assertIsNone(run(orthanc.render_thumbnail, 'abc'))
        with fake_orthanc(lambda request: httpx.Response(404)):
            self.assertIsNone(run(orthanc.render_thumbnail, 'abc'))

    @override_settings(ORTHANC=DEAD_ORTHANC)
    def test_an_outage_is_raised(self):
        with self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.render_thumbnail, 'abc')


class TestOpenInstanceFile(SimpleTestCase):
    """An instance can weigh more than a gigabyte: its file is streamed, never read into memory."""

    def test_the_file_is_streamed_chunk_by_chunk_with_its_size(self):
        content = bytes(range(256)) * 16

        async def read():
            file = await orthanc.open_instance_file('inst')
            return file.size, [chunk async for chunk in file.chunks()], file._response.is_closed

        with fake_orthanc(lambda request: httpx.Response(200, content=content)) as requests, patch.object(orthanc, '_FILE_CHUNK_SIZE', 1000):
            size, chunks, closed = run(read)

        self.assertEqual(requests[0].url.path, '/instances/inst/file')
        self.assertEqual(requests[0].extensions['timeout'], orthanc.CONTENT_TIMEOUT.as_dict())
        self.assertEqual(size, len(content))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b''.join(chunks), content)
        self.assertTrue(closed, "Orthanc's connection is released once the file is read")

    def test_an_unknown_instance_is_raised_before_the_first_byte(self):
        with fake_orthanc(lambda request: httpx.Response(404)), self.assertRaises(orthanc.OrthancNotFound):
            run(orthanc.open_instance_file, 'gone')

    def test_a_storage_failure_is_raised_as_an_outage_before_the_first_byte(self):
        with fake_orthanc(lambda request: httpx.Response(500, json={'OrthancStatus': 32})), self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.open_instance_file, 'inst')

    @override_settings(ORTHANC=DEAD_ORTHANC)
    def test_an_outage_is_raised_before_the_first_byte(self):
        with self.assertRaises(orthanc.OrthancUnavailable):
            run(orthanc.open_instance_file, 'inst')


class TestStreamArchive(SimpleTestCase):
    def test_streams_the_archive_orthanc_builds_for_the_series(self):
        archive = b'PK' + b'x' * (3 * orthanc._ARCHIVE_CHUNK_SIZE)
        with fake_orthanc(lambda request: httpx.Response(200, content=archive)) as requests:
            chunks = run(collect, orthanc.stream_archive(['s1', 's2']))

        self.assertGreater(len(chunks), 1)
        self.assertEqual(b''.join(chunks), archive)
        self.assertEqual(requests[0].url.path, '/tools/create-archive')
        self.assertEqual(json.loads(requests[0].content), {'Resources': ['s1', 's2'], 'Synchronous': True})
        self.assertEqual(requests[0].extensions['timeout'], orthanc.TRANSFER_TIMEOUT.as_dict())

    def test_an_orthanc_error_is_raised_on_the_first_chunk(self):
        with fake_orthanc(lambda request: httpx.Response(500, content=b'boom')), self.assertRaises(orthanc.OrthancRejected):
            run(collect, orthanc.stream_archive(['s1']))

    @override_settings(ORTHANC=DEAD_ORTHANC)
    def test_an_outage_is_raised_on_the_first_chunk(self):
        with self.assertRaises(orthanc.OrthancUnavailable):
            run(collect, orthanc.stream_archive(['s1']))


class TestRenderedInstancesOfSeries(SimpleTestCase):
    def test_instances_orthanc_cannot_render_are_skipped(self):
        def handler(request):
            if request.url.path == '/series/s/instances':
                return httpx.Response(200, json=[{'ID': 'image'}, {'ID': 'report'}])
            if request.url.path == '/instances/report/rendered':
                return httpx.Response(400)
            return httpx.Response(200, content=b'IMG')

        with fake_orthanc(handler):
            self.assertEqual(run(collect, orthanc.rendered_instances_of_series('s', 'image/jpeg')), [b'IMG'])


class TestUniqueSeries(SimpleTestCase):
    """Before letting nginx fetch a series' frames from the DICOMweb plugin, which finds them by UID: Orthanc must hold that series once."""

    def lookup_answering(self, matches):
        with fake_orthanc(lambda request: httpx.Response(200, json=matches)) as requests:
            unique = run(orthanc.is_only_series_with_uid, 'series', '1.2.3')
        self.assertEqual((requests[0].method, requests[0].url.path, requests[0].content), ('POST', '/tools/lookup', b'1.2.3'))
        return unique

    def test_the_only_series_with_its_uid_is_unique(self):
        self.assertTrue(self.lookup_answering([{'ID': 'series', 'Type': 'Series', 'Path': '/series/series'}]))

    def test_another_series_with_the_same_uid_makes_it_ambiguous(self):
        """Orthanc tells them apart by their PatientID: the plugin could reach an instance of the other one."""
        self.assertFalse(self.lookup_answering([{'ID': 'series', 'Type': 'Series'}, {'ID': 'other', 'Type': 'Series'}]))

    def test_a_study_or_instance_sharing_the_uid_does_not_count(self):
        self.assertTrue(self.lookup_answering([{'ID': 'series', 'Type': 'Series'}, {'ID': 'study', 'Type': 'Study'}, {'ID': 'i', 'Type': 'Instance'}]))

    def test_a_series_orthanc_no_longer_holds_is_not_unique(self):
        self.assertFalse(self.lookup_answering([]))


class TestNginxDirectives(SimpleTestCase):
    """nginx reaches Orthanc the way this module's client does: same URL, credentials and TLS verification."""

    def proxy(self, path='/dicom-web/x', **overrides):
        with override_settings(ORTHANC={**ORTHANC_SETTINGS, **overrides}):
            return orthanc.nginx_proxy('up', path)

    def upstream(self, **overrides):
        with override_settings(ORTHANC={**ORTHANC_SETTINGS, **overrides}):
            return orthanc.nginx_upstream('up').splitlines()

    def test_the_upstream_keeps_connections_to_orthanc_open(self):
        self.assertEqual(self.upstream(), ['upstream up {', '    server orthanc.test:8042;', '    keepalive 16;', '}'])

    def test_the_upstream_port_defaults_to_the_scheme_one(self):
        self.assertIn('    server orthanc.test:443;', self.upstream(ORTHANC_URL='https://orthanc.test'))
        self.assertIn('    server orthanc.test:80;', self.upstream(ORTHANC_URL='http://orthanc.test/'))
        self.assertIn('    server [::1]:8042;', self.upstream(ORTHANC_URL='http://[::1]:8042'))

    def test_proxies_to_orthanc_with_its_credentials_in_place_of_the_client_token(self):
        self.assertEqual(
            self.proxy('/dicom-web/studies/$study'),
            [
                'proxy_pass "http://up/dicom-web/studies/$study";',
                'proxy_http_version 1.1;',
                'proxy_set_header Connection "";',
                'proxy_set_header Host "orthanc.test:8042";',
                f'proxy_set_header Authorization "Basic {base64.b64encode(b"user:secret").decode()}";',
            ],
        )

    def test_never_passes_the_client_token_on(self):
        self.assertIn('proxy_set_header Authorization "";', self.proxy(ORTHANC_USERNAME='', ORTHANC_PASSWORD=''))

    def test_keeps_the_path_orthanc_is_served_under(self):
        proxy = self.proxy(ORTHANC_URL='https://proxy.test/orthanc/')
        self.assertIn('proxy_pass "https://up/orthanc/dicom-web/x";', proxy)
        self.assertIn('proxy_set_header Host "proxy.test";', proxy)

    def test_checks_the_certificate_of_the_orthanc_host_against_the_system_cas(self):
        proxy = self.proxy(ORTHANC_URL='https://orthanc.test')
        self.assertIn('proxy_ssl_server_name on;', proxy)
        self.assertIn('proxy_ssl_name "orthanc.test";', proxy)
        self.assertIn('proxy_ssl_verify on;', proxy)
        self.assertIn('proxy_ssl_trusted_certificate "/etc/ssl/certs/ca-certificates.crt";', proxy)

    def test_checks_the_certificate_against_a_private_ca(self):
        proxy = self.proxy(ORTHANC_URL='https://orthanc.test', CA_BUNDLE_PATH='/etc/pki/ca.pem')
        self.assertIn('proxy_ssl_verify on;', proxy)
        self.assertIn('proxy_ssl_trusted_certificate "/etc/pki/ca.pem";', proxy)

    def test_tls_verification_is_only_off_when_disabled_explicitly(self):
        proxy = self.proxy(ORTHANC_URL='https://orthanc.test', VERIFY_SSL=False)
        self.assertIn('proxy_ssl_verify off;', proxy)
        self.assertNotIn('proxy_ssl_verify on;', proxy)

    def test_no_tls_directive_over_plain_http(self):
        self.assertFalse([line for line in self.proxy() if line.startswith('proxy_ssl')])

    def test_quotes_are_escaped(self):
        self.assertIn('proxy_ssl_trusted_certificate "/a \\"b\\".pem";', self.proxy(ORTHANC_URL='https://o', CA_BUNDLE_PATH='/a "b".pem'))
