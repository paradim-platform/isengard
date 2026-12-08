"""REST API v1: copying series to another album of the project (``POST /api/v1/albums/{album_id}/copy/``)."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application
from apps.api.v1.schemas import MAX_COPIED_SERIES
from apps.core.models import Series, Study

User = get_user_model()


class SeriesCopyApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Copy Project')
        other_project = Project.objects.create(name='Other Project')
        cls.source = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.destination = Album.objects.create(name='Destination', category='acquisition', project=cls.project)
        cls.read_only = Album.objects.create(name='Read-only', category='acquisition', project=cls.project)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=cls.project)
        cls.frozen = Album.objects.create(name='Frozen', category='snapshot', project=cls.project, frozen_at=timezone.now())
        cls.elsewhere = Album.objects.create(name='Elsewhere', category='acquisition', project=other_project)

        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3')
        cls.series_a = Series.objects.create(orthanc_id='series-a', uid='1.2.3.1', modality='CT', study=study)
        cls.series_b = Series.objects.create(orthanc_id='series-b', uid='1.2.3.2', modality='CT', study=study)
        cls.foreign = Series.objects.create(orthanc_id='series-foreign', uid='1.2.3.9', modality='MR', study=study)
        cls.source.series.add(cls.series_a, cls.series_b)
        cls.hidden.series.add(cls.foreign)

        cls.copier = User.objects.create_user(username='copier', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.copier, can_copy_data=True)
        for album in (cls.destination, cls.frozen, cls.elsewhere):
            AlbumMembership.objects.create(album=album, user=cls.copier, can_upload=True)
        AlbumMembership.objects.create(album=cls.read_only, user=cls.copier, can_download=True)

        # Sees the source, may upload to the destination, but may not copy the source's data.
        cls.uploader = User.objects.create_user(username='uploader', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.uploader, can_download=True)
        AlbumMembership.objects.create(album=cls.destination, user=cls.uploader, can_upload=True)

        cls.outsider = User.objects.create_user(username='outsider', password='x')
        AlbumMembership.objects.create(album=cls.destination, user=cls.outsider, can_upload=True)

        # Holds no membership of its own: both rights come from its group.
        cls.group_member = User.objects.create_user(username='group_member', password='x')
        copiers = Group.objects.create(name='copiers')
        cls.group_member.groups.add(copiers)
        AlbumMembership.objects.create(album=cls.source, group=copiers, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.destination, group=copiers, can_upload=True)

        cls.raw = {user.username: UserToken.create_token(user, name=user.username)[1] for user in (cls.copier, cls.uploader, cls.outsider, cls.group_member)}
        cls.application = register_application('job-manager')

    def copy(self, *series: Series, to: Album | None = None, source: Album | None = None, user: str = 'copier', raw: str | None = None, uids: list[str] | None = None):
        body = {'destination': (to or self.destination).album_id, 'series': uids if uids is not None else [s.uid for s in series]}
        headers = {'HTTP_AUTHORIZATION': f'Bearer {raw or self.raw[user]}'}
        return self.client.post(f'/api/v1/albums/{(source or self.source).album_id}/copy/', body, content_type='application/json', **headers)

    @staticmethod
    def uids(album: Album) -> set[str]:
        return set(album.series.values_list('uid', flat=True))


class TestCopySeries(SeriesCopyApiTestCase):
    def test_copies_the_series_to_the_destination(self):
        response = self.copy(self.series_b, self.series_a)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(
            response.json(),
            {
                'source': self.source.album_id,
                'destination': self.destination.album_id,
                'copied': ['1.2.3.1', '1.2.3.2'],
                'already_held': [],
                'already_shown': [],
                'not_permitted': [],
            },
        )
        self.assertEqual(self.uids(self.destination), {'1.2.3.1', '1.2.3.2'})
        # A copy: the source keeps its series.
        self.assertEqual(self.uids(self.source), {'1.2.3.1', '1.2.3.2'})

    def test_dates_the_destination(self):
        self.copy(self.series_a)

        self.destination.refresh_from_db()
        self.assertIsNotNone(self.destination.last_ingestion_at)

    def test_copying_again_lists_the_series_already_held(self):
        self.copy(self.series_a)

        body = self.copy(self.series_a, self.series_b).json()

        self.assertEqual((body['copied'], body['already_held']), (['1.2.3.2'], ['1.2.3.1']))

    def test_rights_through_a_group(self):
        self.assertEqual(self.copy(self.series_a, user='group_member').status_code, HTTPStatus.OK)
        self.assertEqual(self.uids(self.destination), {'1.2.3.1'})

    def test_the_uids_are_deduplicated_and_stripped(self):
        response = self.copy(uids=[' 1.2.3.1', '1.2.3.1 ', '1.2.3.1'])

        self.assertEqual(response.json()['copied'], ['1.2.3.1'])

    def test_listed_in_the_openapi_schema(self):
        paths = self.client.get('/api/v1/openapi.json').json()['paths']

        self.assertIn('post', paths['/api/v1/albums/{album_id}/copy/'])


class TestCopyRights(SeriesCopyApiTestCase):
    def assertNothingCopied(self):
        for album in (self.destination, self.read_only, self.frozen, self.elsewhere):
            self.assertEqual(self.uids(album), set(), album.name)

    def test_requires_can_copy_data_on_the_source(self):
        self.assertEqual(self.copy(self.series_a, user='uploader').status_code, HTTPStatus.FORBIDDEN)
        self.assertNothingCopied()

    def test_a_source_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.copy(self.series_a, user='outsider').status_code, HTTPStatus.NOT_FOUND)
        self.assertNothingCopied()

    def test_requires_can_upload_on_the_destination(self):
        self.assertEqual(self.copy(self.series_a, to=self.read_only).status_code, HTTPStatus.FORBIDDEN)
        self.assertNothingCopied()

    def test_a_frozen_destination_is_refused(self):
        self.assertEqual(self.copy(self.series_a, to=self.frozen).status_code, HTTPStatus.FORBIDDEN)
        self.assertNothingCopied()

    def test_a_destination_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.copy(self.series_a, to=self.hidden).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.uids(self.hidden), {'1.2.3.9'})

    def test_a_destination_of_another_project_is_refused(self):
        response = self.copy(self.series_a, to=self.elsewhere)

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(response.json()['detail'], 'The destination album must belong to the project of the album.')
        self.assertNothingCopied()

    def test_the_source_is_not_a_destination(self):
        AlbumMembership.objects.filter(album=self.source, user=self.copier).update(can_upload=True)

        self.assertEqual(self.copy(self.series_a, to=self.source).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_a_series_the_source_does_not_show_rejects_the_whole_request(self):
        response = self.copy(self.series_a, self.foreign)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertNothingCopied()

    def test_an_unknown_uid_answers_404(self):
        self.assertEqual(self.copy(uids=['9.9.9']).status_code, HTTPStatus.NOT_FOUND)

    def test_invalid_payloads_answer_422(self):
        for uids in ([], [' '], [f'1.{i}' for i in range(MAX_COPIED_SERIES + 1)]):
            with self.subTest(count=len(uids)):
                self.assertEqual(self.copy(uids=uids).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertNothingCopied()

    def test_anonymous_caller_answers_401(self):
        body = {'destination': self.destination.album_id, 'series': ['1.2.3.1']}
        response = self.client.post(f'/api/v1/albums/{self.source.album_id}/copy/', body, content_type='application/json')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertNothingCopied()

    def test_an_application_copies_with_the_albums_write_scope(self):
        _, raw = create_access_token(self.copier, self.application, scope='albums:read albums:write')

        self.assertEqual(self.copy(self.series_a, raw=raw).status_code, HTTPStatus.OK)
        self.assertEqual(self.uids(self.destination), {'1.2.3.1'})

    def test_an_access_token_without_the_albums_write_scope_is_refused(self):
        _, raw = create_access_token(self.copier, self.application, scope='albums:read album-tokens:write')

        self.assertEqual(self.copy(self.series_a, raw=raw).status_code, HTTPStatus.FORBIDDEN)
        self.assertNothingCopied()


class TestCopyBetweenSubAlbums(SeriesCopyApiTestCase):
    """A sub-album shows its parent's series: copying them out is copying the parent's data, and a destination does not hold what its parents show."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.results = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.source)
        cls.own = Series.objects.create(orthanc_id='series-own', uid='1.2.3.5', modality='SEG', study=cls.series_a.study)
        cls.results.series.add(cls.own)
        cls.results.stewards.add(cls.copier)
        cls.results_child = Album.objects.create(name='Corrections', category='human', project=cls.project, parent=cls.results)
        AlbumMembership.objects.create(album=cls.results_child, user=cls.copier, can_upload=True)

    def test_an_inherited_series_needs_can_copy_data_on_its_album(self):
        AlbumMembership.objects.filter(album=self.source, user=self.copier).update(can_copy_data=False, can_download=True)

        body = self.copy(self.own, self.series_a, source=self.results).json()

        self.assertEqual((body['copied'], body['not_permitted']), (['1.2.3.5'], ['1.2.3.1']))
        self.assertEqual(self.uids(self.destination), {'1.2.3.5'})

    def test_an_inherited_series_is_copied_with_can_copy_data_on_its_album(self):
        body = self.copy(self.own, self.series_a, source=self.results).json()

        self.assertEqual(body['copied'], ['1.2.3.1', '1.2.3.5'])

    def test_a_series_a_parent_of_the_destination_holds_is_not_linked_to_it(self):
        body = self.copy(self.series_a, to=self.results_child).json()

        self.assertEqual((body['copied'], body['already_shown']), ([], ['1.2.3.1']))
        self.assertEqual(self.uids(self.results_child), set())
