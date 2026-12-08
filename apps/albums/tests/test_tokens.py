import hashlib
import re
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Token
from apps.albums.models.project import Project


class TestTokens(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='admin', password='admin')
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.steward)

        cls.parent_album = Album.objects.create(
            name='Parent Album',
            description='Parent album',
            public=True,
            category='acquisition',
            project=cls.project,
        )

        cls.token1 = Token.objects.create(
            hash_token='abc123',
            description='Token 1',
            status=Token.Status.ACTIVE,
            created_by=cls.steward,
            album=cls.parent_album,
            expiration_date=timezone.now() + timedelta(days=30),
            can_read=True,
            can_write=False,
        )

        cls.token2 = Token.objects.create(
            hash_token='def456',
            description='Token 2',
            created_by=cls.steward,
            album=cls.parent_album,
            expiration_date=timezone.now() + timedelta(days=15),
            can_read=False,
            can_write=True,
        )

        cls.token3 = Token.objects.create(
            hash_token='ghi789',
            description='Token 3',
            created_by=cls.steward,
            album=cls.parent_album,
            expiration_date=timezone.now() - timedelta(days=1),
            can_read=True,
            can_write=True,
        )

    def test_list_tokens_returns_200_for_valid_album(self):
        self.client.force_login(self.steward)
        url = reverse('album_tokens', kwargs={'album_id': self.parent_album.album_id})

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)

    def test_list_tokens_links_to_the_dicomweb_api_reference(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('album_tokens', kwargs={'album_id': self.parent_album.album_id}))

        self.assertContains(response, f'href="{reverse("dicomweb-docs")}"')

    def test_list_tokens_returns_404_for_invalid_album(self):
        self.client.force_login(self.steward)
        url = reverse('album_tokens', kwargs={'album_id': 'InvalidAlbum'})

        response = self.client.get(url)

        self.assertEqual(response.status_code, 404)

    def test_list_tokens_displays_all_valid_tokens(self):
        self.client.force_login(self.steward)
        url = reverse('album_tokens', kwargs={'album_id': self.parent_album.album_id})

        response = self.client.get(url)

        self.assertContains(response, self.token1.description)
        self.assertContains(response, self.token2.description)

    def test_list_tokens_displays_all_tokens_when_show_inactive_is_true(self):
        self.client.force_login(self.steward)
        url = reverse('album_tokens', kwargs={'album_id': self.parent_album.album_id})

        response = self.client.get(url, {'show_inactive': 'true'})

        self.assertContains(response, self.token1.description)
        self.assertContains(response, self.token2.description)
        self.assertContains(response, self.token3.description)

    def test_list_tokens_only_shows_tokens_of_current_album(self):
        self.client.force_login(self.steward)
        other_album = Album.objects.create(
            name='Other Album',
            description='No tokens here',
            public=True,
            category='acquisition',
            project=self.project,
        )

        url = reverse('album_tokens', kwargs={'album_id': other_album.album_id})
        response = self.client.get(url)

        self.assertNotContains(response, self.token1.description)
        self.assertNotContains(response, self.token2.description)
        self.assertNotContains(response, self.token3.description)

    def test_create_token_success_with_read_only(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': self.parent_album.album_id})

        response = self.client.post(
            url,
            {
                'description': 'New Read Token',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': True,
                'can_write': False,
            },
        )

        self.assertEqual(response.status_code, 200)  # ou 302 selon ta vue

        token = Token.objects.filter(description='New Read Token').first()
        self.assertIsNotNone(token)
        self.assertTrue(token.can_read)
        self.assertFalse(token.can_write)

    def test_create_token_success_with_write_only(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': self.parent_album.album_id})

        self.client.post(
            url,
            {
                'description': 'New Write Token',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': False,
                'can_write': True,
            },
        )

        token = Token.objects.filter(description='New Write Token').first()
        self.assertIsNotNone(token)
        self.assertFalse(token.can_read)
        self.assertTrue(token.can_write)

    def test_create_token_success_with_both_rights(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': self.parent_album.album_id})

        self.client.post(
            url,
            {
                'description': 'New Full Token',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': True,
                'can_write': True,
            },
        )

        token = Token.objects.filter(description='New Full Token').first()
        self.assertIsNotNone(token)
        self.assertTrue(token.can_read)
        self.assertTrue(token.can_write)

    def test_create_token_fails_without_description(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': self.parent_album.album_id})

        self.client.post(
            url,
            {
                'description': '',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': True,
                'can_write': False,
            },
        )

        token = Token.objects.filter(description='')
        self.assertEqual(token.count(), 0)

    def test_create_token_fails_without_permissions(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': self.parent_album.album_id})

        self.client.post(
            url,
            {
                'description': 'No Permissions Token',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': False,
                'can_write': False,
            },
        )

        token = Token.objects.filter(description='No Permissions Token')
        self.assertEqual(token.count(), 0)

    def test_create_token_page_checks_read_access_by_default(self):
        self.client.force_login(self.steward)
        response = self.client.get(reverse('create_token', kwargs={'album_id': self.parent_album.album_id}))

        self.assertRegex(response.content.decode(), r'<input[^>]*name="can_read"[^>]*checked')
        self.assertNotRegex(response.content.decode(), r'<input[^>]*name="can_write"[^>]*checked')
        self.assertNotRegex(response.content.decode(), r'<button type="submit"[^>]*\sdisabled[\s>]')

    def test_create_token_fails_if_album_does_not_exist(self):
        self.client.force_login(self.steward)
        url = reverse('create_token', kwargs={'album_id': 'NonExistentAlbum'})

        response = self.client.post(
            url,
            {
                'description': 'Test Token',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': True,
                'can_write': False,
            },
        )

        self.assertEqual(response.status_code, 404)

    def test_expired_token_is_detected(self):
        expired_token = Token.objects.create(
            hash_token='expired123',
            description='Expired Token',
            status=Token.Status.ACTIVE,
            created_by=self.steward,
            album=self.parent_album,
            expiration_date=timezone.now() - timedelta(days=1),
            can_read=True,
            can_write=False,
        )

        self.assertTrue(expired_token.is_expired)
        self.assertTrue(expired_token.is_invalid)

    def test_token_is_not_expired_when_date_future(self):
        token = Token.objects.create(
            hash_token='hash456',
            description='Test Token',
            status=Token.Status.ACTIVE,
            created_by=self.steward,
            album=self.parent_album,
            expiration_date=timezone.now() + timedelta(days=30),  # Not expired
            can_read=True,
            can_write=False,
        )

        self.assertFalse(token.is_expired)
        self.assertFalse(token.is_invalid)

    def test_token_is_invalid_when_revoked(self):
        token = Token.objects.create(
            hash_token='hash789',
            description='Test Token',
            status=Token.Status.REVOKED,
            created_by=self.steward,
            album=self.parent_album,
            expiration_date=timezone.now() + timedelta(days=30),
        )

        self.assertFalse(token.is_expired)
        self.assertTrue(token.is_invalid)

    def test_token_is_invalid_when_expired_and_revoked(self):
        token = Token.objects.create(
            hash_token='hash101',
            description='Test Token',
            status=Token.Status.REVOKED,
            created_by=self.steward,
            album=self.parent_album,
            expiration_date=timezone.now() - timedelta(days=1),
        )

        self.assertTrue(token.is_expired)
        self.assertTrue(token.is_invalid)

    def test_token_is_valid_when_active_and_not_expired(self):
        token = Token.objects.create(
            hash_token='hash202',
            description='Test Token',
            status=Token.Status.ACTIVE,
            created_by=self.steward,
            album=self.parent_album,
            expiration_date=timezone.now() + timedelta(days=30),
        )

        self.assertFalse(token.is_expired)
        self.assertFalse(token.is_invalid)
        self.assertTrue(token.is_valid_token)


def _make_token(album, created_by, description, hash_token):
    return Token.objects.create(
        hash_token=hash_token,
        description=description,
        status=Token.Status.ACTIVE,
        created_by=created_by,
        album=album,
        expiration_date=timezone.now() + timedelta(days=30),
        can_read=True,
        can_write=False,
    )


class TestTokenAccessControl(TestCase):
    """SEC-1 (#81): the album token pages require login, album visibility and
    can_create_token, and only act on tokens of the album named in the URL."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Access Control Project')
        cls.album = Album.objects.create(name='Private Album', category='acquisition', project=cls.project)
        cls.other_album = Album.objects.create(name='Other Private Album', category='acquisition', project=cls.project)
        cls.public_album = Album.objects.create(name='Public Album', public=True, category='acquisition', project=cls.project)

        cls.outsider = User.objects.create_user(username='outsider', password='pw')
        cls.member_without_permission = User.objects.create_user(username='reader', password='pw')
        cls.member_with_permission = User.objects.create_user(username='token_manager', password='pw')
        cls.group_member = User.objects.create_user(username='group_member', password='pw')

        AlbumMembership.objects.create(album=cls.album, user=cls.member_without_permission, can_download=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.member_with_permission, can_create_token=True, can_download=True)
        token_managers = Group.objects.create(name='token-managers')
        cls.group_member.groups.add(token_managers)
        AlbumMembership.objects.create(album=cls.album, group=token_managers, can_create_token=True, can_download=True)

        cls.token = _make_token(cls.album, cls.member_with_permission, 'Album token', 'hash-album')
        cls.other_album_token = _make_token(cls.other_album, cls.member_with_permission, 'Other album token', 'hash-other')

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)

    def _create_url(self, album=None):
        return reverse('create_token', kwargs={'album_id': (album or self.album).album_id})

    def _list_url(self):
        return reverse('album_tokens', kwargs={'album_id': self.album.album_id})

    def _album_url(self):
        return reverse('album_studies', kwargs={'album_id': self.album.album_id})

    def _revoke_url(self, token):
        return reverse('revoke_token', kwargs={'album_id': self.album.album_id, 'token_id': token.pk})

    def _post_new_token(self, album=None):
        return self.client.post(
            self._create_url(album),
            {
                'description': 'Created in test',
                'expiration_date': (timezone.now() + timedelta(days=30)).date(),
                'can_read': True,
                'can_write': True,
            },
        )

    def _assert_redirects_to_login(self, response, url):
        self.assertRedirects(response, f'{reverse("account_login")}?next={url}', fetch_redirect_response=False)

    def _assert_no_token_created(self):
        self.assertFalse(Token.objects.filter(description='Created in test').exists())

    def _assert_token_untouched(self, token):
        token.refresh_from_db()  # raises DoesNotExist if the token was deleted
        self.assertEqual(token.status, Token.Status.ACTIVE)

    # Anonymous visitors are sent to the login page.

    def test_anonymous_is_redirected_to_login_on_create_token_page(self):
        url = self._create_url()

        self._assert_redirects_to_login(self.client.get(url), url)

    def test_anonymous_cannot_create_token(self):
        response = self._post_new_token()

        self._assert_redirects_to_login(response, self._create_url())
        self._assert_no_token_created()

    def test_anonymous_is_redirected_to_login_on_token_list(self):
        url = self._list_url()

        self._assert_redirects_to_login(self.client.get(url), url)

    def test_anonymous_cannot_revoke_token(self):
        url = self._revoke_url(self.token)

        self._assert_redirects_to_login(self.client.post(url), url)
        self._assert_token_untouched(self.token)

    # Authenticated users who cannot see the album get a 404.

    def test_outsider_gets_404_and_creates_no_token(self):
        self.client.force_login(self.outsider)

        response = self._post_new_token()

        self.assertEqual(response.status_code, 404)
        self._assert_no_token_created()

    def test_outsider_gets_404_on_token_list(self):
        self.client.force_login(self.outsider)

        self.assertEqual(self.client.get(self._list_url()).status_code, 404)

    def test_outsider_cannot_revoke_token(self):
        self.client.force_login(self.outsider)

        response = self.client.post(self._revoke_url(self.token))

        self.assertEqual(response.status_code, 404)
        self._assert_token_untouched(self.token)

    # Users who can see the album but lack can_create_token get a 403.

    def test_member_without_permission_gets_403_and_creates_no_token(self):
        self.client.force_login(self.member_without_permission)

        response = self._post_new_token()

        self.assertEqual(response.status_code, 403)
        self._assert_no_token_created()

    def test_member_without_permission_gets_403_on_token_list(self):
        self.client.force_login(self.member_without_permission)

        self.assertEqual(self.client.get(self._list_url()).status_code, 403)

    def test_member_without_permission_cannot_revoke_token(self):
        self.client.force_login(self.member_without_permission)

        response = self.client.post(self._revoke_url(self.token))

        self.assertEqual(response.status_code, 403)
        self._assert_token_untouched(self.token)

    def test_visitor_of_public_album_cannot_create_token(self):
        self.client.force_login(self.outsider)

        response = self._post_new_token(album=self.public_album)

        self.assertEqual(response.status_code, 403)
        self._assert_no_token_created()

    # can_create_token, granted directly or through a group, allows token management.

    def test_member_with_permission_creates_token_on_the_album(self):
        self.client.force_login(self.member_with_permission)

        response = self._post_new_token()

        self.assertEqual(response.status_code, 200)
        token = Token.objects.get(description='Created in test')
        self.assertEqual(token.album, self.album)
        self.assertEqual(token.created_by, self.member_with_permission)

    def test_group_member_with_permission_creates_token(self):
        self.client.force_login(self.group_member)

        response = self._post_new_token()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Token.objects.filter(description='Created in test', album=self.album).exists())

    def test_member_with_permission_sees_album_tokens(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.get(self._list_url())

        self.assertContains(response, 'Album token')
        self.assertNotContains(response, 'Other album token')

    def test_member_with_permission_revokes_album_token(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.post(self._revoke_url(self.token))

        self.assertRedirects(response, self._list_url(), fetch_redirect_response=False)
        self.token.refresh_from_db()
        self.assertEqual(self.token.status, Token.Status.REVOKED)

    # Tokens are looked up within the album named in the URL.

    def test_revoking_a_token_of_another_album_returns_404(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.post(self._revoke_url(self.other_album_token))

        self.assertEqual(response.status_code, 404)
        self._assert_token_untouched(self.other_album_token)

    def test_deleting_a_revoked_token_of_another_album_returns_404(self):
        Token.objects.filter(pk=self.other_album_token.pk).update(status=Token.Status.REVOKED)
        self.client.force_login(self.member_with_permission)

        response = self.client.post(self._revoke_url(self.other_album_token))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Token.objects.filter(pk=self.other_album_token.pk).exists())

    def test_post_without_token_id_is_not_allowed(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.post(self._list_url())

        self.assertEqual(response.status_code, 405)

    # The album page links to its token page, and back.

    def test_album_page_links_to_tokens_for_member_with_permission(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.get(self._album_url())

        self.assertContains(response, f'href="{self._list_url()}"')

    def test_album_page_locks_the_tokens_button_for_member_without_permission(self):
        self.client.force_login(self.member_without_permission)

        response = self.client.get(self._album_url())

        self.assertNotContains(response, f'href="{self._list_url()}"')
        self.assertContains(response, 'You need the Create API token permission on this album')

    def test_token_page_links_back_to_album(self):
        self.client.force_login(self.member_with_permission)

        response = self.client.get(self._list_url())

        self.assertContains(response, f'href="{self._album_url()}"')


class TestCreatedTokenDialog(TestCase):
    """The dialog shown once a token is created: the raw token (shown only there), and how to use it."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='pw')
        cls.project = Project.objects.create(name='Dialog Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Dialog Album', category='acquisition', project=cls.project)

    def setUp(self):
        self.client.force_login(self.steward)

    def _create(self, description='Dialog token', can_read=True, can_write=False):
        data = {'description': description, 'expiration_date': (timezone.now() + timedelta(days=30)).date()}
        if can_read:
            data['can_read'] = True
        if can_write:
            data['can_write'] = True
        return self.client.post(reverse('create_token', kwargs={'album_id': self.album.album_id}), data)

    def test_dialog_shows_the_raw_token_of_the_stored_hash(self):
        response = self._create()

        raw_token = re.search(r'<code id="tokenValue"[^>]*>([0-9a-f]+)</code>', response.content.decode()).group(1)
        token = Token.objects.get(description='Dialog token')
        self.assertEqual(hashlib.sha256(raw_token.encode()).hexdigest(), token.hash_token)

    def test_dialog_shows_the_dicomweb_url(self):
        response = self._create()

        self.assertContains(response, f'http://testserver{reverse("dicomweb-capabilities")}')
        self.assertContains(response, 'Authorization: Bearer &lt;token&gt;')

    def test_dialog_shows_the_token_permissions(self):
        response = self._create(can_read=False, can_write=True)

        self.assertContains(response, 'Write · STOW-RS')
        self.assertNotContains(response, 'Read · QIDO-RS, WADO-RS')

    def test_dialog_closes_back_to_the_token_list(self):
        response = self._create()

        self.assertContains(response, f'data-tokens-url="{reverse("album_tokens", kwargs={"album_id": self.album.album_id})}"')

    def test_dialog_escapes_the_description(self):
        response = self._create(description='<script>alert(1)</script>')

        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
