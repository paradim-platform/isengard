"""SEC-10 (#91): new tokens expire within settings.TOKEN_MAX_LIFETIME (365 days)."""

from datetime import timedelta

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project, Token
from apps.albums.models.user_token import UserToken

User = get_user_model()


def _day(days_from_today: int) -> str:
    """A date as the date inputs post it."""
    return (timezone.localdate() + timedelta(days=days_from_today)).isoformat()


def _in_a_month() -> str:
    return (timezone.localdate() + relativedelta(months=1)).isoformat()


class TestAlbumTokenLifetime(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Lifetime Project')
        cls.album = Album.objects.create(name='Lifetime Album', category='acquisition', project=project)
        cls.album.stewards.add(cls.steward)

    def setUp(self):
        self.client.force_login(self.steward)

    def _create(self, expiration_date: str):
        url = reverse('create_token', kwargs={'album_id': self.album.album_id})
        return self.client.post(url, {'description': 'Lifetime', 'can_read': 'on', 'expiration_date': expiration_date})

    def test_expiry_beyond_the_maximum_is_refused_and_explained(self):
        response = self._create(_day(400))

        self.assertFalse(Token.objects.filter(description='Lifetime').exists())
        self.assertContains(response, '365 days', status_code=400)

    def test_expiry_within_the_maximum_is_accepted(self):
        self._create(_day(300))

        self.assertTrue(Token.objects.filter(description='Lifetime').exists())

    def test_expiry_defaults_to_a_month_as_an_iso_date_in_every_language(self):
        # <input type="date"> leaves the field empty unless its value is an ISO date, whatever the language.
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'
        response = self.client.get(reverse('create_token', kwargs={'album_id': self.album.album_id}))

        self.assertContains(response, f'name="expiration_date" value="{_in_a_month()}"')

    def test_default_expiry_is_accepted_in_every_language(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'
        self._create(_in_a_month())

        self.assertTrue(Token.objects.filter(description='Lifetime').exists())


class TestPersonalTokenLifetime(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='person', password='x')

    def setUp(self):
        self.client.force_login(self.user)

    def _create(self, **data):
        return self.client.post(reverse('create_profile_token'), {'name': 'Lifetime', **data})

    def test_expiry_is_required(self):
        response = self._create()

        self.assertContains(response, 'An expiration date is required.', status_code=400)
        self.assertFalse(UserToken.objects.filter(name='Lifetime').exists())

    def test_expiry_beyond_the_maximum_is_refused(self):
        response = self._create(expiration_date=_day(400))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(UserToken.objects.filter(name='Lifetime').exists())

    def test_expiry_within_the_maximum_is_accepted(self):
        response = self._create(expiration_date=_day(300))

        self.assertEqual(response.status_code, 200)
        token = UserToken.objects.get(name='Lifetime')
        self.assertEqual(timezone.localdate(token.expiration_date).isoformat(), _day(300))

    def test_created_token_is_shown_once_in_a_dialog_that_returns_to_the_list(self):
        response = self._create(expiration_date=_day(300))

        self.assertContains(response, '<dialog id="tokenDialog"')
        self.assertContains(response, f'data-tokens-url="{reverse("profile_tokens")}"')
        self.assertContains(response, 'http://testserver/api/v1/')
        self.assertNotContains(self.client.get(reverse('profile_tokens')), 'tokenDialog')

    def test_expiry_defaults_to_a_month(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'fr'
        response = self.client.get(reverse('create_profile_token'))

        self.assertRegex(response.content.decode(), rf'<input type="date" name="expiration_date" value="{_in_a_month()}" [^>]*required')
