"""The DICOMweb tokens page of a user (/profile/dicomweb-tokens/): the tokens they created on every album, with the album
each points to and its rights, filtered on the active ones, and revoked from there."""

from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, Token
from apps.core.models import Study

User = get_user_model()


def _token(name, album, creator, **fields) -> Token:
    return Token.objects.create(hash_token=name.ljust(64, '0'), description=name, album=album, created_by=creator, **fields)


class ProfileDicomwebTokensTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='integrator', password='x')
        cls.other = User.objects.create_user(username='other', password='x')
        project = Project.objects.create(name='Lung screening')
        cls.cohort = Album.objects.create(name='Cohort', category='acquisition', project=project)
        cls.masks = Album.objects.create(name='Masks', category='algorithm', project=project, parent=cls.cohort)
        AlbumMembership.objects.create(album=cls.cohort, user=cls.user, can_download=True, can_create_token=True)
        AlbumMembership.objects.create(album=cls.masks, user=cls.user, can_download=True, can_upload=True, can_create_token=True)
        study = Study.objects.create(orthanc_id='study', uid='1.2.3', patient_id='PAT-7')

        cls.reader = _token('reader', cls.cohort, cls.user, can_read=True)
        cls.pipeline = _token('pipeline', cls.masks, cls.user, can_read=True, can_write=True, reads_parent_albums=True)
        cls.metadata = _token('metadata', cls.masks, cls.user, can_read_metadata=True, study=study)
        cls.revoked = _token('revoked', cls.cohort, cls.user, can_read=True, status=Token.Status.REVOKED)
        cls.expired = _token('expired', cls.cohort, cls.user, can_read=True, expiration_date=timezone.now() - timedelta(days=1))
        cls.foreign = _token('foreign', cls.cohort, cls.other, can_read=True)

    def setUp(self):
        self.client.force_login(self.user)

    def get(self, **params):
        return self.client.get(reverse('profile_dicomweb_tokens'), params)

    @staticmethod
    def descriptions(response) -> list[str]:
        return [token.description for token in response.context['tokens']]


class TestTheList(ProfileDicomwebTokensTestCase):
    def test_lists_the_active_tokens_of_the_user_by_default_latest_first(self):
        response = self.get()

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(self.descriptions(response), ['metadata', 'pipeline', 'reader'])
        self.assertTrue(response.context['active_only'])
        self.assertContains(response, 'id="active-only-switch"')

    def test_the_filter_off_lists_the_revoked_and_expired_ones_too(self):
        response = self.get(active_only='false')

        self.assertCountEqual(self.descriptions(response), ['reader', 'pipeline', 'metadata', 'revoked', 'expired'])
        self.assertContains(response, 'Revoked')
        self.assertContains(response, 'Expired')

    def test_never_lists_the_tokens_of_someone_else(self):
        self.assertNotIn('foreign', self.descriptions(self.get(active_only='false')))

    def test_shows_the_album_each_token_points_to_and_its_rights(self):
        content = self.get().content.decode()

        self.assertIn(f'href="{reverse("album_studies", args=[self.masks.album_id])}"', content)
        self.assertIn('Sub-album of Cohort', content)
        self.assertIn('Lung screening', content)
        self.assertIn('+ parent albums', content)
        self.assertIn('This album only', content)
        self.assertIn('tiny-badge-green', content)
        self.assertIn('tiny-badge-amber', content)
        self.assertIn('One study only · PAT-7', content)

    def test_the_name_of_a_parent_the_user_does_not_see_is_not_shown(self):
        AlbumMembership.objects.filter(album=self.cohort, user=self.user).delete()

        content = self.get().content.decode()

        self.assertNotIn('Sub-album of Cohort', content)
        self.assertIn('Lung screening · Sub-album', content)

    def test_a_htmx_request_gets_the_rows_only(self):
        response = self.client.get(reverse('profile_dicomweb_tokens'), {'active_only': 'false'}, HTTP_HX_REQUEST='true')

        self.assertTemplateUsed(response, 'partials/profile_dicomweb_token_rows.html')
        self.assertTemplateNotUsed(response, 'profile_dicomweb_tokens.html')

    def test_sorts_by_album(self):
        response = self.get(sort='album')

        self.assertEqual([token.album.name for token in response.context['tokens']], ['Cohort', 'Masks', 'Masks'])

    def test_a_token_of_an_album_the_user_no_longer_sees_stays_listed(self):
        AlbumMembership.objects.filter(album=self.cohort, user=self.user).delete()

        self.assertIn('reader', self.descriptions(self.get()))

    def test_the_header_links_to_the_page_after_the_personal_tokens(self):
        # From another page: the language switcher of the header names the current page.
        content = self.client.get(reverse('list_projects')).content.decode()

        self.assertIn('id="header-dicomweb-tokens-link"', content)
        self.assertLess(content.index(reverse('profile_tokens')), content.index(reverse('profile_dicomweb_tokens')))

    def test_empty_states(self):
        self.client.force_login(self.other)
        Token.objects.filter(created_by=self.other).update(status=Token.Status.REVOKED)

        self.assertContains(self.get(), 'You have no active DICOMweb token.')
        self.client.force_login(User.objects.create_user(username='newcomer', password='x'))
        self.assertContains(self.get(active_only='false'), 'You have not created any DICOMweb token yet.')

    def test_is_translated(self):
        response = self.client.get(reverse('profile_dicomweb_tokens'), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'Jetons DICOMweb')
        self.assertContains(response, 'Jetons actifs uniquement')


class TestRevocation(ProfileDicomwebTokensTestCase):
    def revoke(self, token):
        return self.client.post(reverse('revoke_profile_dicomweb_token', args=[token.id]))

    def test_revokes_a_token_of_the_user(self):
        response = self.revoke(self.pipeline)

        self.assertRedirects(response, reverse('profile_dicomweb_tokens'), fetch_redirect_response=False)
        self.pipeline.refresh_from_db()
        self.assertEqual(self.pipeline.status, Token.Status.REVOKED)
        self.assertNotIn('pipeline', self.descriptions(self.get()))

    def test_the_user_revokes_a_token_of_an_album_they_no_longer_see(self):
        AlbumMembership.objects.filter(album=self.cohort, user=self.user).delete()

        self.revoke(self.reader)

        self.reader.refresh_from_db()
        self.assertEqual(self.reader.status, Token.Status.REVOKED)

    def test_the_token_of_someone_else_is_a_404_and_stays_active(self):
        self.assertEqual(self.revoke(self.foreign).status_code, HTTPStatus.NOT_FOUND)

        self.foreign.refresh_from_db()
        self.assertTrue(self.foreign.is_valid_token)

    def test_an_invalid_token_is_never_deleted_and_has_no_button(self):
        self.revoke(self.expired)

        self.assertTrue(Token.objects.filter(pk=self.expired.pk).exists())
        self.assertNotContains(self.get(active_only='false'), reverse('revoke_profile_dicomweb_token', args=[self.expired.id]))

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse('revoke_profile_dicomweb_token', args=[self.reader.id])).status_code, HTTPStatus.METHOD_NOT_ALLOWED)
