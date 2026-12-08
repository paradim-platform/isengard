"""REST API v1: the curation level of an album (``curation_state``: bronze, silver, gold), read with the album, given at
creation and changed with its details."""

from http import HTTPStatus

from apps.albums.models import Album
from apps.api.tests.test_album_management import ApiTestCase


class TestCurationStateApi(ApiTestCase):
    def patch(self, username: str, **body):
        return self.client.patch(f'/api/v1/albums/{self.album.album_id}/', body, content_type='application/json', **self.auth(username))

    def test_the_album_shows_its_state_or_an_empty_string(self):
        response = self.client.get(f'/api/v1/albums/{self.album.album_id}/', **self.auth('steward'))

        self.assertEqual(response.json()['curation_state'], '')

    def test_a_root_album_is_created_with_a_state(self):
        body = {'name': 'Curated cohort', 'category': 'acquisition', 'curation_state': 'silver'}

        response = self.client.post(f'/api/v1/projects/{self.project.id}/albums/', body, content_type='application/json', **self.auth('steward'))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(response.json()['curation_state'], 'silver')
        self.assertEqual(Album.objects.get(name='Curated cohort').curation_state, 'silver')

    def test_patch_sets_replaces_and_unsets_the_state(self):
        for state in ('bronze', 'gold', ''):
            with self.subTest(state=state):
                response = self.patch('album_steward', curation_state=state)

                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.assertEqual(response.json()['curation_state'], state)
                self.album.refresh_from_db()
                self.assertEqual(self.album.curation_state, state)

    def test_patch_without_the_state_keeps_it(self):
        Album.objects.filter(pk=self.album.pk).update(curation_state='silver')

        self.patch('album_steward', description='After')

        self.album.refresh_from_db()
        self.assertEqual((self.album.description, self.album.curation_state), ('After', 'silver'))

    def test_an_unknown_state_answers_422(self):
        for state in ('perfect', 'validated'):
            with self.subTest(state=state):
                self.assertEqual(self.patch('album_steward', curation_state=state).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_a_member_without_manage_settings_answers_403(self):
        self.assertEqual(self.patch('member', curation_state='bronze').status_code, HTTPStatus.FORBIDDEN)
