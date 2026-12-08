import uuid
from datetime import date
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_OFF, EXTERNAL_VIEWER_ON, EXTERNAL_VIEWER_ORIGIN
from apps.external_viewer.tokens import decode_viewer_jwt


class ExternalViewerTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='External viewer project')
        cls.album = Album.objects.create(name='External viewer album', project=cls.project)
        cls.member = User.objects.create_user(username='member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        AlbumMembership.objects.create(album=cls.album, user=cls.member)
        cls.outsider = User.objects.create_user(username='outsider', password='x')

    def launch(self, user=None):
        self.client.force_login(user or self.member)
        return self.client.get(reverse('launch_external_viewer', args=[self.album.album_id]))

    def launch_token(self, user=None) -> str:
        return parse_qs(urlsplit(self.launch(user).url).query)['launchToken'][0]

    def fetch_config(self, launch_token: str | None, **headers):
        self.client.logout()
        params = {} if launch_token is None else {'launchToken': launch_token}
        return self.client.get(reverse('external-viewer-config'), params, **headers)


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class LaunchViewTests(ExternalViewerTestCase):
    def test_member_is_redirected_to_external_viewer_with_a_launch_token_only(self):
        response = self.launch()

        self.assertEqual(response.status_code, 302)
        url = urlsplit(response.url)
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', 'https://viewer.example.org/')
        query = parse_qs(url.query)
        self.assertEqual(set(query), {'iss', 'launchToken'})
        self.assertEqual(query['iss'], ['https://isengard.example.org'])
        self.assertEqual(uuid.UUID(query['launchToken'][0]).version, 4)
        self.assertNotIn('eyJ', response.url)  # no JWT in the URL
        self.assertIn('no-store', response['Cache-Control'])

    def test_each_launch_has_its_own_launch_token(self):
        self.assertNotEqual(self.launch_token(), self.launch_token())

    def test_outsider_gets_404(self):
        self.assertEqual(self.launch(self.outsider).status_code, 404)

    def test_anonymous_is_sent_to_the_login_page(self):
        response = self.client.get(reverse('launch_external_viewer', args=[self.album.album_id]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('account_login')))

    def test_public_album_opens_for_a_user_outside_the_project(self):
        Album.objects.filter(pk=self.album.pk).update(public=True)

        self.assertEqual(self.launch(self.outsider).status_code, 302)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_launch_is_404_when_external_viewer_is_not_configured(self):
        self.assertEqual(self.launch().status_code, 404)

    @patch('apps.albums.views.albums.list.album_modalities', new_callable=AsyncMock, return_value=[])
    def test_album_page_shows_the_button(self, _):
        self.client.force_login(self.member)

        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, reverse('launch_external_viewer', args=[self.album.album_id]))

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    @patch('apps.albums.views.albums.list.album_modalities', new_callable=AsyncMock, return_value=[])
    def test_album_page_hides_the_button_when_external_viewer_is_not_configured(self, _):
        self.client.force_login(self.member)

        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertNotContains(response, reverse('launch_external_viewer', args=[self.album.album_id]))


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class OpenStudyTests(ExternalViewerTestCase):
    """The eye icon of a study, and a click on a series (open_viewer): the external viewer, on the study only."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.study = Study.objects.create(orthanc_id='orthanc-study', uid='1.2.840.555555.1')
        cls.album.series.add(Series.objects.create(orthanc_id='orthanc-series', uid='1.2.840.555555.1.1', study=cls.study, modality='CT'))
        cls.album.stewards.add(cls.member)

    def open_study(self, study_id: str | None = None):
        self.client.force_login(self.member)
        return self.client.get(reverse('open_viewer', args=[self.album.album_id, study_id or self.study.orthanc_id]))

    def test_study_opens_in_the_external_viewer(self):
        response = self.open_study()

        self.assertEqual(response.status_code, 302)
        url = urlsplit(response.url)
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', 'https://viewer.example.org/')
        query = parse_qs(url.query)
        self.assertEqual(set(query), {'iss', 'launchToken', 'StudyInstanceUIDs'})
        self.assertEqual(query['StudyInstanceUIDs'], [self.study.uid])
        self.assertNotIn('eyJ', response.url)  # no JWT in the URL
        self.assertIn('no-store', response['Cache-Control'])
        self.assertFalse(Token.objects.exists())  # no album token

    def test_jwt_reads_the_study_only_even_for_a_steward(self):
        launch_token = parse_qs(urlsplit(self.open_study().url).query)['launchToken'][0]

        claims = decode_viewer_jwt(self.fetch_config(launch_token).json()['authorization']['token'])

        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uid': self.study.uid})
        self.assertEqual(claims['scope'], 'dicomweb.read')

    def test_study_outside_the_album_is_404(self):
        Study.objects.create(orthanc_id='orthanc-elsewhere', uid='1.2.840.555555.2')

        self.assertEqual(self.open_study('orthanc-elsewhere').status_code, 404)

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        self.assertEqual(self.client.get(reverse('open_viewer', args=[self.album.album_id, self.study.orthanc_id])).status_code, 404)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_no_viewer_opens_when_the_external_viewer_is_not_configured(self):
        self.assertEqual(self.open_study().status_code, 404)
        self.assertFalse(Token.objects.exists())


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class OpenPatientTests(ExternalViewerTestCase):
    """The eye icon of a patient of the patient view (open_patient_viewer): their listed studies together in the external viewer."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.album.stewards.add(cls.member)
        # PAT-1: five studies in the album, 2021 to 2025, the 2023 one an MR; the others CT.
        cls.uids = {}
        for year in range(2021, 2026):
            study = Study.objects.create(orthanc_id=f'orthanc-pat1-{year}', uid=f'1.2.840.666666.{year}', patient_id='PAT-1', date=date(year, 1, 1))
            cls.album.series.add(Series.objects.create(orthanc_id=f'orthanc-pat1-{year}-1', uid=f'{study.uid}.1', study=study, modality='MR' if year == 2023 else 'CT'))
            cls.uids[year] = study.uid
        # The same patient in an album the member does not see, and another patient whose ID starts alike.
        other_album = Album.objects.create(name='Other album', project=cls.project)
        elsewhere = Study.objects.create(orthanc_id='orthanc-pat1-elsewhere', uid='1.2.840.666666.9', patient_id='PAT-1', date=date(2026, 1, 1))
        other_album.series.add(Series.objects.create(orthanc_id='orthanc-pat1-elsewhere-1', uid='1.2.840.666666.9.1', study=elsewhere, modality='CT'))
        pat10 = Study.objects.create(orthanc_id='orthanc-pat10', uid='1.2.840.666666.10', patient_id='PAT-10', date=date(2026, 1, 1))
        cls.album.series.add(Series.objects.create(orthanc_id='orthanc-pat10-1', uid='1.2.840.666666.10.1', study=pat10, modality='CT'))
        anonymous = Study.objects.create(orthanc_id='orthanc-anonymous', uid='1.2.840.666666.11', patient_id='')
        cls.album.series.add(Series.objects.create(orthanc_id='orthanc-anonymous-1', uid='1.2.840.666666.11.1', study=anonymous, modality='CT'))

    def open_patient(self, user=None, **query):
        self.client.force_login(user or self.member)
        return self.client.get(reverse('open_patient_viewer', args=[self.album.album_id]), {'patient': 'PAT-1', **query})

    def opened_uids(self, response) -> list[str]:
        self.assertEqual(response.status_code, 302)
        return parse_qs(urlsplit(response.url).query)['StudyInstanceUIDs'][0].split(',')

    def test_the_latest_studies_of_the_patient_open_together_the_latest_first(self):
        response = self.open_patient()

        self.assertEqual(self.opened_uids(response), [self.uids[2025], self.uids[2024], self.uids[2023], self.uids[2022]])
        url = urlsplit(response.url)
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', 'https://viewer.example.org/')
        self.assertEqual(set(parse_qs(url.query)), {'iss', 'launchToken', 'StudyInstanceUIDs'})
        self.assertNotIn('eyJ', response.url)  # no JWT in the URL
        self.assertIn('no-store', response['Cache-Control'])
        self.assertFalse(Token.objects.exists())  # no album token

    @override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'MAX_STUDIES': 2})
    def test_at_most_max_studies_open(self):
        self.assertEqual(self.opened_uids(self.open_patient()), [self.uids[2025], self.uids[2024]])

    def test_jwt_reads_the_opened_studies_only_even_for_a_steward(self):
        launch_token = parse_qs(urlsplit(self.open_patient().url).query)['launchToken'][0]

        claims = decode_viewer_jwt(self.fetch_config(launch_token).json()['authorization']['token'])

        # The studies, never the patient ID: it stays out of a token the viewer and its proxies see.
        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uids': [self.uids[2025], self.uids[2024], self.uids[2023], self.uids[2022]]})
        self.assertEqual(claims['scope'], 'dicomweb.read')

    def test_the_studies_listed_with_the_filters_of_the_page_open(self):
        self.assertEqual(self.opened_uids(self.open_patient(modality='MR')), [self.uids[2023]])
        self.assertEqual(self.opened_uids(self.open_patient(date_to='2022-06-30')), [self.uids[2022], self.uids[2021]])

    def test_no_study_left_by_the_filters_is_404(self):
        self.assertEqual(self.open_patient(modality='US').status_code, 404)

    def test_the_patient_id_is_matched_exactly(self):
        self.assertEqual(self.opened_uids(self.open_patient(patient='PAT-10')), ['1.2.840.666666.10'])
        self.assertEqual(self.open_patient(patient='pat-1').status_code, 404)

    def test_the_studies_without_patient_id_are_not_one_patient(self):
        self.assertEqual(self.open_patient(patient='').status_code, 404)

    def test_head_launches_nothing(self):
        self.client.force_login(self.member)

        self.assertEqual(self.client.head(reverse('open_patient_viewer', args=[self.album.album_id]), {'patient': 'PAT-1'}).status_code, 405)

    def test_a_patient_is_required(self):
        self.client.force_login(self.member)

        self.assertEqual(self.client.get(reverse('open_patient_viewer', args=[self.album.album_id])).status_code, 404)

    def test_outsider_gets_404(self):
        self.assertEqual(self.open_patient(self.outsider).status_code, 404)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_no_viewer_opens_when_the_external_viewer_is_not_configured(self):
        self.assertEqual(self.open_patient().status_code, 404)


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class ViewerConfigTests(ExternalViewerTestCase):
    def test_configuration_has_the_fixed_format(self):
        response = self.fetch_config(self.launch_token())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        config = response.json()
        root = f'https://isengard.example.org/dicomweb/{self.album.album_id}'
        self.assertEqual(
            config,
            {
                'dicomweb': {'qidoRoot': f'{root}/qido', 'wadoRoot': f'{root}/wado'},
                'authorization': {'token': config['authorization']['token'], 'type': 'Bearer'},
            },
        )
        claims = decode_viewer_jwt(config['authorization']['token'])
        self.assertEqual(claims['context'], {'collection_id': self.album.album_id})
        self.assertEqual(claims['sub'], str(self.member.pk))

    def test_configuration_is_served_once(self):
        launch_token = self.launch_token()

        self.assertEqual(self.fetch_config(launch_token).status_code, 200)
        response = self.fetch_config(launch_token)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('token', response.json())

    def test_unknown_malformed_or_missing_launch_token_is_404(self):
        for launch_token in (str(uuid.uuid4()), 'abc', '', None):
            with self.subTest(launch_token=launch_token):
                response = self.fetch_config(launch_token)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {'error': 'Unknown, expired or already used launchToken'})

    def test_configuration_is_never_cached(self):
        self.assertIn('no-store', self.fetch_config(self.launch_token())['Cache-Control'])
        self.assertIn('no-store', self.fetch_config('abc')['Cache-Control'])

    def test_external_viewer_may_read_the_answer(self):
        for launch_token in (self.launch_token(), 'abc'):
            with self.subTest(launch_token=launch_token):
                response = self.fetch_config(launch_token, HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)

                self.assertEqual(response['Access-Control-Allow-Origin'], EXTERNAL_VIEWER_ORIGIN)
                self.assertNotIn('Access-Control-Allow-Credentials', response)

    def test_preflight_is_answered_without_consuming_anything(self):
        launch_token = self.launch_token()

        response = self.client.options(f'{reverse("external-viewer-config")}?launchToken={launch_token}', HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['Access-Control-Allow-Origin'], EXTERNAL_VIEWER_ORIGIN)
        self.assertEqual(self.fetch_config(launch_token).status_code, 200)

    def test_only_get_reads_the_configuration(self):
        launch_token = self.launch_token()

        for method in ('post', 'head', 'delete'):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(f'{reverse("external-viewer-config")}?launchToken={launch_token}').status_code, 405)
        self.assertEqual(self.fetch_config(launch_token).status_code, 200)

    def test_endpoint_needs_no_session(self):
        # fetch_config logs out: the external viewer runs on another origin, without the Isengard session cookie.
        self.assertEqual(self.fetch_config(self.launch_token()).status_code, 200)


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class LaunchDiscoveryTests(TestCase):
    def test_document_tells_where_to_fetch_the_configuration(self):
        response = self.client.get('/.well-known/dicomweb-launch')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                'issuer': 'https://isengard.example.org',
                'launch_endpoint': 'https://isengard.example.org/api/viewer-config',
                'scopes_supported': ['dicomweb.read', 'dicomweb.write'],
            },
        )

    def test_issuer_matches_the_iss_of_the_redirect_and_of_the_jwt(self):
        user = User.objects.create_user(username='discoverer', password='x')
        album = Album.objects.create(name='Discovery album', project=Project.objects.create(name='Discovery project'), public=True)
        self.client.force_login(user)
        query = parse_qs(urlsplit(self.client.get(reverse('launch_external_viewer', args=[album.album_id])).url).query)
        self.client.logout()

        issuer = self.client.get('/.well-known/dicomweb-launch').json()['issuer']
        config = self.client.get(reverse('external-viewer-config'), {'launchToken': query['launchToken'][0]}).json()
        self.assertEqual(query['iss'], [issuer])
        self.assertEqual(decode_viewer_jwt(config['authorization']['token'])['iss'], issuer)
        self.assertTrue(config['dicomweb']['qidoRoot'].startswith(decode_viewer_jwt(config['authorization']['token'])['aud']))

    def test_any_viewer_may_read_it_without_credentials(self):
        response = self.client.get('/.well-known/dicomweb-launch', HTTP_ORIGIN='https://another-viewer.example.org')

        self.assertEqual(response['Access-Control-Allow-Origin'], '*')
        self.assertNotIn('Access-Control-Allow-Credentials', response)

    def test_document_may_be_cached(self):
        cache_control = self.client.get('/.well-known/dicomweb-launch')['Cache-Control']

        self.assertIn('public', cache_control)
        self.assertIn('max-age=3600', cache_control)

    def test_only_get_and_head_are_allowed(self):
        self.assertEqual(self.client.head('/.well-known/dicomweb-launch').status_code, 200)
        self.assertEqual(self.client.post('/.well-known/dicomweb-launch').status_code, 405)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_document_is_404_when_the_external_viewer_is_not_configured(self):
        response = self.client.get('/.well-known/dicomweb-launch')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response['Access-Control-Allow-Origin'], '*')
