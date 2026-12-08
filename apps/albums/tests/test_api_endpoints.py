"""The URL of the API each token page opens, shown with a Copy button (apps/albums/services/api_endpoints.py)."""

import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from apps.albums.models import Album, AlbumMembership
from apps.albums.models.project import Project
from apps.albums.services import api_endpoints
from apps.api.ninja import api

# The script of base.html that serves every [data-copy] button, those of the token dialogs included.
COPY_HANDLER = 'js/copy_field.js'


def copy_field(field_id: str, value: str) -> str:
    """The <code> of partials/token_copy_field.html holding ``value``."""
    return rf'<code id="{field_id}" class="[^"]*">{re.escape(value)}</code>'


def _in_a_week() -> str:
    """An expiration date a token may have, as <input type="date"> sends it."""
    return (timezone.localdate() + timedelta(days=7)).isoformat()


class TestApiEndpointUrls(SimpleTestCase):
    def test_the_rest_api_namespace_is_the_one_of_django_ninja(self):
        self.assertEqual(api_endpoints.REST_API_NAMESPACE, api.urls_namespace)

    def test_urls_follow_the_host_the_user_reached(self):
        request = RequestFactory().get('/', secure=True, headers={'host': 'isengard.example.org'})

        with override_settings(ALLOWED_HOSTS=['isengard.example.org']):
            self.assertEqual(api_endpoints.rest_api_url(request), 'https://isengard.example.org/api/v1/')
            self.assertEqual(api_endpoints.dicomweb_url(request), 'https://isengard.example.org/api/dicomweb/')

    def test_the_rest_api_reference_is_its_swagger_page(self):
        self.assertEqual(api_endpoints.rest_api_docs_path(), '/api/v1/docs/')


class TestPersonalTokenPageShowsTheRestApiUrl(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='scripter', password='x')

    def setUp(self):
        self.client.force_login(self.user)

    def test_the_url_is_shown_with_a_copy_button(self):
        response = self.client.get(reverse('profile_tokens'))

        self.assertRegex(response.content.decode(), copy_field('restApiUrl', 'http://testserver/api/v1/'))
        self.assertContains(response, 'data-copy="restApiUrl"', count=1)
        self.assertContains(response, COPY_HANDLER, count=1)
        # A template comment or tag left unparsed ({# #} spans one line only) would show as text.
        self.assertNotContains(response, '{#')
        self.assertNotContains(response, '{%')

    def test_the_card_links_the_api_reference(self):
        response = self.client.get(reverse('profile_tokens'))

        card = re.search(r'<section id="restApiUrl-card".*?</section>', response.content.decode(), re.DOTALL).group()
        self.assertIn(f'href="{reverse("api-1.0.0:openapi-view")}"', card)
        self.assertIn('Authorization: Bearer &lt;token&gt;', card)

    def test_the_url_is_the_one_the_user_reached(self):
        with override_settings(ALLOWED_HOSTS=['isengard.example.org']):
            response = self.client.get(reverse('profile_tokens'), secure=True, headers={'host': 'isengard.example.org'})

        self.assertRegex(response.content.decode(), copy_field('restApiUrl', 'https://isengard.example.org/api/v1/'))

    def test_the_url_is_the_one_the_token_dialog_gives(self):
        """The page and the dialog of a new token give a script the same address, each in its own copy field."""
        response = self.client.post(reverse('create_profile_token'), {'name': 'Script', 'expiration_date': _in_a_week()})

        content = response.content.decode()
        self.assertRegex(content, copy_field('apiUrl', 'http://testserver/api/v1/'))
        self.assertEqual(sorted(re.findall(r'data-copy="(\w+)"', content)), ['apiUrl', 'tokenValue'])

    def test_the_translated_page_keeps_the_url(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'

        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'Référence de l’API')
        self.assertRegex(response.content.decode(), copy_field('restApiUrl', 'http://testserver/api/v1/'))
        # copy_field.js shows the labels the button carries.
        with translation.override('fr'):
            copied, manual = gettext('Copied!'), gettext('Press Ctrl+C')
        self.assertContains(response, f'data-copy="restApiUrl" data-copied-label="{copied}" data-manual-label="{manual}"')
        self.assertNotEqual(copied, 'Copied!')


class TestAlbumTokenPageShowsTheDicomwebUrl(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='integrator', password='x')
        project = Project.objects.create(name='Endpoint project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Endpoint album', category='acquisition', project=project)

    def setUp(self):
        self.client.force_login(self.steward)

    def _tokens_page(self, **kwargs):
        return self.client.get(reverse('album_tokens', args=[self.album.album_id]), **kwargs)

    def test_the_url_is_shown_with_a_copy_button(self):
        response = self._tokens_page()

        self.assertRegex(response.content.decode(), copy_field('dicomwebApiUrl', 'http://testserver/api/dicomweb/'))
        self.assertContains(response, 'data-copy="dicomwebApiUrl"', count=1)
        self.assertContains(response, COPY_HANDLER, count=1)
        self.assertNotContains(response, '{#')
        self.assertNotContains(response, '{%')

    def test_the_card_links_the_dicomweb_reference(self):
        response = self._tokens_page()

        card = re.search(r'<section id="dicomwebApiUrl-card".*?</section>', response.content.decode(), re.DOTALL).group()
        self.assertIn(f'href="{reverse("dicomweb-docs")}"', card)
        self.assertIn('Authorization: Bearer &lt;token&gt;', card)

    def test_the_url_is_the_one_the_user_reached(self):
        with override_settings(ALLOWED_HOSTS=['isengard.example.org']):
            response = self._tokens_page(secure=True, headers={'host': 'isengard.example.org'})

        self.assertRegex(response.content.decode(), copy_field('dicomwebApiUrl', 'https://isengard.example.org/api/dicomweb/'))

    def test_the_url_is_the_one_the_token_dialog_gives(self):
        """The page and the dialog of a new token give a client the same address."""
        response = self.client.post(
            reverse('create_token', args=[self.album.album_id]),
            {'description': 'Pipeline', 'can_read': 'on', 'expiration_date': _in_a_week()},
        )

        self.assertRegex(response.content.decode(), copy_field('dicomwebUrl', 'http://testserver/api/dicomweb/'))

    def test_the_rows_swapped_by_htmx_hold_no_card(self):
        """The switch and the sorted headers swap the rows only: the card is not repeated inside the table."""
        response = self._tokens_page(data={'show_inactive': 'true'}, headers={'hx-request': 'true'})

        self.assertNotContains(response, 'dicomwebApiUrl')
        self.assertContains(response, '<table')

    def test_a_member_without_the_token_permission_sees_neither_the_page_nor_the_url(self):
        member = User.objects.create_user(username='reader', password='x')
        AlbumMembership.objects.create(user=member, album=self.album, can_download=True)
        self.client.force_login(member)

        response = self._tokens_page()

        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, '/api/dicomweb/', status_code=403)
