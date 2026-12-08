"""REST API v1 and folders (category Folder): created like any album, never turned into another album, never duplicated."""

from http import HTTPStatus

from apps.albums.models import Album
from apps.api.tests.test_album_management import ApiTestCase


class FolderApiTests(ApiTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.folder = Album.objects.create(name='Folder', category='folder', project=cls.project)
        cls.folder.stewards.add(cls.album_steward)

    def patch(self, headers: dict, album: Album, **payload):
        return self.client.patch(f'/api/v1/albums/{album.album_id}/', payload, content_type='application/json', **headers)

    def test_a_root_folder_is_created(self):
        response = self.client.post(
            f'/api/v1/projects/{self.project.id}/albums/', {'name': 'Cohorts', 'category': 'folder'}, content_type='application/json', **self.auth('steward')
        )

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(response.json()['category'], 'folder')

    def test_a_sub_folder_is_created(self):
        response = self.client.post(
            f'/api/v1/albums/{self.album.album_id}/sub-albums/', {'name': 'Models', 'category': 'folder'}, content_type='application/json', **self.auth('steward')
        )

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(Album.objects.get(album_id=response.json()['album_id']).category, 'folder')

    def test_a_folder_keeps_its_category(self):
        response = self.patch(self.auth('album_steward'), self.folder, category='human', description='Cohorts of 2026')

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.folder.refresh_from_db()
        self.assertEqual((self.folder.category, self.folder.description), ('folder', 'Cohorts of 2026'))

    def test_an_album_does_not_become_a_folder(self):
        response = self.patch(self.auth('album_steward'), self.album, category='folder')

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.album.refresh_from_db()
        self.assertEqual(self.album.category, 'acquisition')

    def duplicate(self, album: Album, **payload):
        return self.client.post(f'/api/v1/albums/{album.album_id}/duplicate/', payload, content_type='application/json', **self.auth('steward'))

    def test_duplicating_a_folder_answers_422(self):
        self.assertEqual(self.duplicate(self.folder, name='Folder 2').status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertFalse(Album.objects.filter(name='Folder 2').exists())

    def test_a_copy_is_never_a_folder(self):
        self.assertEqual(self.duplicate(self.album, name='Source 2', category='folder').status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertFalse(Album.objects.filter(name='Source 2').exists())
