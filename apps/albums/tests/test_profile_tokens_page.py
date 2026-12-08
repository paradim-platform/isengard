"""The personal API tokens page, laid out like the DICOMweb tokens of an album: sortable rows, "Show invalid tokens" switch,
creation page whose dialog shows the raw token once (apps/albums/views/profile/tokens.py)."""

import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models.user_token import UserToken
from apps.core.crypto import sha256_hex


def _in_a_week() -> str:
    return (timezone.localdate() + timedelta(days=7)).isoformat()


def _token(user, name: str, **fields) -> UserToken:
    return UserToken.objects.create(hash_token=sha256_hex(f'{user.pk}-{name}'), name=name, user=user, **fields)


class TestProfileTokenList(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='scripter', password='x')
        cls.other = User.objects.create_user(username='someone-else', password='x')
        now = timezone.now()
        cls.ingest = _token(cls.user, 'ingest', description='Nightly ingestion', expiration_date=now + timedelta(days=30), last_used=now - timedelta(hours=1))
        cls.backup = _token(cls.user, 'backup', expiration_date=now + timedelta(days=60))
        cls.expired = _token(cls.user, 'old-script', expiration_date=now - timedelta(days=1))
        cls.revoked = _token(cls.user, 'leaked', status=UserToken.Status.REVOKED)
        cls.foreign = _token(cls.other, 'not-mine')

    def setUp(self):
        self.client.force_login(self.user)

    def _names(self, response) -> list[str]:
        return re.findall(r'<span class="font-medium text-white">([^<]+)</span>', response.content.decode())

    def test_the_page_has_the_layout_of_the_album_tokens(self):
        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'class="regular-title"')
        self.assertContains(response, 'id="inactive-switch"')
        self.assertContains(response, f'hx-get="{reverse("profile_tokens")}"')
        self.assertContains(response, f'href="{reverse("create_profile_token")}" class="btn-primary')
        self.assertContains(response, 'id="restApiUrl-card"')
        self.assertContains(response, 'id="token-rows-container"')
        for key in ('status', 'name', 'expiration', 'created', 'last_used'):
            self.assertRegex(response.content.decode(), rf'<th scope="col"[^>]*>\s*<a href="{reverse("profile_tokens")}\?sort=-?{key}"', key)

    def test_the_description_no_longer_says_read_only(self):
        """A personal token reaches the whole REST API with its user's rights, writes included (apps/api/auth.py)."""
        response = self.client.get(reverse('profile_tokens'))

        self.assertNotContains(response, 'read-only')
        self.assertContains(response, 'with your own rights')

    def test_only_the_valid_tokens_of_the_user_are_listed_by_default(self):
        response = self.client.get(reverse('profile_tokens'))

        self.assertEqual(sorted(self._names(response)), ['backup', 'ingest'])
        self.assertContains(response, 'Nightly ingestion')

    def test_the_switch_shows_the_invalid_tokens(self):
        response = self.client.get(reverse('profile_tokens'), {'show_inactive': 'true'})

        self.assertEqual(sorted(self._names(response)), ['backup', 'ingest', 'leaked', 'old-script'])

    def test_only_the_valid_tokens_can_be_revoked(self):
        """An invalid token has no action: personal tokens are revoked, never deleted."""
        response = self.client.get(reverse('profile_tokens'), {'show_inactive': 'true'})

        content = response.content.decode()
        self.assertCountEqual(
            re.findall(r'formaction="([^"]+)"', content),
            [reverse('revoke_profile_token', args=[token.id]) for token in (self.ingest, self.backup)],
        )
        self.assertNotIn('>Delete<', content)

    def test_the_rows_are_sorted_by_the_chosen_column(self):
        by_name = self.client.get(reverse('profile_tokens'), {'sort': 'name', 'show_inactive': 'true'})
        by_name_descending = self.client.get(reverse('profile_tokens'), {'sort': '-name', 'show_inactive': 'true'})
        by_expiration = self.client.get(reverse('profile_tokens'), {'sort': 'expiration'})

        self.assertEqual(self._names(by_name), ['backup', 'ingest', 'leaked', 'old-script'])
        self.assertEqual(self._names(by_name_descending), ['old-script', 'leaked', 'ingest', 'backup'])
        self.assertEqual(self._names(by_expiration), ['ingest', 'backup'])

    def test_the_newest_token_comes_first_by_default_and_for_an_unknown_column(self):
        for query in ({}, {'sort': 'hash_token'}):
            response = self.client.get(reverse('profile_tokens'), query)

            self.assertEqual(self._names(response), ['backup', 'ingest'], query)

    def test_htmx_gets_the_rows_only(self):
        """The switch and the sorted headers swap #token-rows-container: no page, no card around the rows."""
        response = self.client.get(reverse('profile_tokens'), {'show_inactive': 'true', 'sort': 'name'}, headers={'hx-request': 'true'})

        content = response.content.decode()
        self.assertIn('<table', content)
        self.assertIn('<input type="hidden" id="token-sort" name="sort" value="name">', content)
        self.assertNotIn('<h1', content)
        self.assertNotIn('restApiUrl', content)
        # The sorted headers keep the switch.
        self.assertIn('show_inactive=true', content)

    def test_the_empty_list_says_why(self):
        self.client.force_login(User.objects.create_user(username='newcomer', password='x'))

        self.assertContains(self.client.get(reverse('profile_tokens')), 'You have no valid personal API token.')
        self.assertContains(self.client.get(reverse('profile_tokens'), {'show_inactive': 'true'}), 'You have no personal API tokens yet.')

    def test_the_list_is_no_longer_a_creation_form(self):
        """Tokens are created on their own page, as the album tokens: a POST to the list creates nothing."""
        response = self.client.post(reverse('profile_tokens'), {'name': 'Posted', 'expiration_date': _in_a_week()})

        self.assertEqual(response.status_code, 405)
        self.assertFalse(UserToken.objects.filter(name='Posted').exists())

    def test_revoking_brings_back_to_the_list(self):
        response = self.client.post(reverse('revoke_profile_token', args=[self.ingest.id]))

        self.assertRedirects(response, reverse('profile_tokens'))
        self.ingest.refresh_from_db()
        self.assertEqual(self.ingest.status, UserToken.Status.REVOKED)

    def test_the_page_is_translated(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'

        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'avec vos propres droits')
        self.assertContains(response, 'Afficher les jetons invalides')
        self.assertContains(response, f'href="{reverse("api-1.0.0:openapi-view")}"')


class TestProfileTokenCreation(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='creator', password='x')

    def setUp(self):
        self.client.force_login(self.user)

    def _create(self, **data):
        return self.client.post(reverse('create_profile_token'), data)

    def test_the_page_has_the_layout_of_the_album_token_creation(self):
        response = self.client.get(reverse('create_profile_token'))

        self.assertContains(response, f'hx-post="{reverse("create_profile_token")}" hx-target="#token-dialog-container"')
        self.assertContains(response, 'id="token-dialog-container"')
        self.assertContains(response, f'href="{reverse("profile_tokens")}"')
        for field in ('name', 'description', 'expiration_date'):
            self.assertContains(response, f'name="{field}"', count=1, msg_prefix=field)
        self.assertContains(response, 'placeholder="e.g. My ingestion script"')

    def test_a_valid_form_creates_the_token_and_shows_it_once(self):
        response = self._create(name='Pipeline', description='Results upload', expiration_date=_in_a_week())

        self.assertEqual(response.status_code, 200)
        token = UserToken.objects.get(user=self.user)
        self.assertEqual((token.name, token.description), ('Pipeline', 'Results upload'))
        raw = re.search(r'<code id="tokenValue" class="[^"]*">([0-9a-f]{64})</code>', response.content.decode()).group(1)
        self.assertEqual(sha256_hex(raw), token.hash_token)
        self.assertContains(response, f'data-tokens-url="{reverse("profile_tokens")}"')
        self.assertContains(response, 'Your rights · REST API')
        self.assertNotContains(response, 'Read-only')

    def test_the_name_is_required(self):
        response = self._create(expiration_date=_in_a_week())

        self.assertContains(response, 'Token name is required.', status_code=400)
        self.assertFalse(UserToken.objects.exists())

    def test_a_malformed_date_is_refused(self):
        response = self._create(name='Pipeline', expiration_date='next week')

        self.assertContains(response, 'Invalid expiration date format.', status_code=400)
        self.assertFalse(UserToken.objects.exists())

    def test_a_past_date_is_refused(self):
        response = self._create(name='Pipeline', expiration_date=(timezone.localdate() - timedelta(days=1)).isoformat())

        self.assertContains(response, 'The expiration date must be in the future.', status_code=400)
        self.assertFalse(UserToken.objects.exists())

    def test_a_name_longer_than_the_column_is_refused(self):
        response = self._create(name='x' * 256, expiration_date=_in_a_week())

        self.assertEqual(response.status_code, 400)
        self.assertFalse(UserToken.objects.exists())

    def test_the_name_is_escaped(self):
        response = self._create(name='<script>alert(1)</script>', expiration_date=_in_a_week())
        rows = self.client.get(reverse('profile_tokens'))

        for page in (response, rows):
            self.assertNotContains(page, '<script>alert(1)</script>')
            self.assertContains(page, '&lt;script&gt;alert(1)&lt;/script&gt;')

    def test_the_page_is_translated(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'

        response = self.client.get(reverse('create_profile_token'))

        self.assertContains(response, 'Créer un jeton API personnel')
        self.assertContains(response, 'Créer le jeton')

    def test_put_is_not_allowed(self):
        self.assertEqual(self.client.put(reverse('create_profile_token')).status_code, 405)
