"""ARCH-4 (#122): one source of truth for a token's state. Personal tokens share that state."""

import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project, Token, UserToken

User = get_user_model()


def _token(album, user, key, **fields):
    return Token.objects.create(
        hash_token=hashlib.sha256(key.encode()).hexdigest(),
        description=key,
        album=album,
        created_by=user,
        can_read=True,
        **fields,
    )


class TestTokenState(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='State Project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='State Album', category='acquisition', project=project)

        cls.active = _token(cls.album, cls.steward, 'active')
        cls.expired = _token(cls.album, cls.steward, 'expired', expiration_date=timezone.now() - timedelta(minutes=1))
        cls.revoked = _token(cls.album, cls.steward, 'revoked', status=Token.Status.REVOKED)

    def test_state_is_derived_from_status_and_expiration_date(self):
        self.assertEqual(self.active.state, Token.State.ACTIVE)
        self.assertEqual(self.expired.state, Token.State.EXPIRED)
        self.assertEqual(self.revoked.state, Token.State.REVOKED)

    def test_expiry_is_never_stored(self):
        self.assertEqual(Token.Status.values, ['ACTIVE', 'REVOKED'])
        self.assertEqual(Token._meta.get_field('status').choices, Token.Status.choices)

    def test_valid_queryset_matches_is_valid_token(self):
        for token in Token.objects.all():
            self.assertEqual(Token.objects.valid().filter(pk=token.pk).exists(), token.is_valid_token, token.description)

    def _list(self, **params):
        self.client.force_login(self.steward)
        return self.client.get(reverse('album_tokens', kwargs={'album_id': self.album.album_id}), params)

    def test_ui_list_hides_expired_tokens_without_writing_anything(self):
        response = self._list()

        self.assertEqual(list(response.context['tokens']), [self.active])
        self.expired.refresh_from_db()
        self.assertEqual(self.expired.status, Token.Status.ACTIVE)

    def test_ui_list_of_invalid_tokens_shows_their_state(self):
        response = self._list(show_inactive='true')

        self.assertCountEqual(response.context['tokens'], [self.active, self.expired, self.revoked])
        self.assertContains(response, Token.State.EXPIRED.label)
        self.assertContains(response, Token.State.REVOKED.label)

    def test_revoking_an_expired_token_deletes_it(self):
        self.client.force_login(self.steward)

        self.client.post(reverse('revoke_token', kwargs={'album_id': self.album.album_id, 'token_id': self.expired.pk}))

        self.assertFalse(Token.objects.filter(pk=self.expired.pk).exists())


class TestUserTokenState(TestCase):
    """Personal API tokens share the state model of the album tokens."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='person', password='x')
        cls.raw = {}

        def personal(key, **fields):
            cls.raw[key] = secrets.token_hex(32)
            return UserToken.objects.create(hash_token=hashlib.sha256(cls.raw[key].encode()).hexdigest(), name=key, user=cls.user, **fields)

        cls.active = personal('active')
        cls.expired = personal('expired', expiration_date=timezone.now() - timedelta(minutes=1))
        cls.revoked = personal('revoked', status=UserToken.Status.REVOKED)

    def test_state_is_derived_from_status_and_expiration_date(self):
        self.assertEqual(self.active.state, UserToken.State.ACTIVE)
        self.assertEqual(self.expired.state, UserToken.State.EXPIRED)
        self.assertEqual(self.revoked.state, UserToken.State.REVOKED)

    def test_expiry_is_never_stored_and_always_set(self):
        self.assertEqual(UserToken._meta.get_field('status').choices, Token.Status.choices)
        self.assertFalse(UserToken._meta.get_field('expiration_date').null)

    def test_valid_queryset_matches_is_valid_token(self):
        for token in UserToken.objects.all():
            self.assertEqual(UserToken.objects.valid().filter(pk=token.pk).exists(), token.is_valid_token, token.name)

    def test_profile_page_shows_the_state(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('profile_tokens'), {'show_inactive': 'true'})

        self.assertContains(response, 'Expired</span>')
        self.assertContains(response, 'Revoked</span>')

    def test_profile_page_hides_the_invalid_tokens_by_default(self):
        """As the DICOMweb tokens of an album: the "Show invalid tokens" switch shows them."""
        self.client.force_login(self.user)

        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'Active</span>')
        self.assertNotContains(response, 'Expired</span>')
        self.assertNotContains(response, 'Revoked</span>')


class TestTokenExpiresSoon(TestCase):
    """An active token expiring within EXPIRY_WARNING is flagged on the token lists, so that it is renewed in time."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Expiry Project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Expiry Album', category='acquisition', project=project)
        cls.soon = _token(cls.album, cls.steward, 'soon', expiration_date=timezone.now() + timedelta(days=3, hours=1))
        cls.later = _token(cls.album, cls.steward, 'later', expiration_date=timezone.now() + timedelta(days=20))

    def test_only_active_tokens_close_to_their_expiry_are_flagged(self):
        expired = _token(self.album, self.steward, 'expired', expiration_date=timezone.now() - timedelta(minutes=1))
        revoked_soon = _token(self.album, self.steward, 'revoked', status=Token.Status.REVOKED, expiration_date=timezone.now() + timedelta(days=1))

        flags = {token.description: token.expires_soon for token in (self.soon, self.later, expired, revoked_soon)}

        self.assertEqual(flags, {'soon': True, 'later': False, 'expired': False, 'revoked': False})

    def test_the_album_token_list_says_when(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('album_tokens', kwargs={'album_id': self.album.album_id}))

        self.assertContains(response, 'Expires in 3', count=1)

    def test_the_personal_token_list_says_when(self):
        UserToken.objects.create(hash_token='a' * 64, name='soon', user=self.steward, expiration_date=timezone.now() + timedelta(days=2, hours=1))
        self.client.force_login(self.steward)

        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'Expires in 2', count=1)
