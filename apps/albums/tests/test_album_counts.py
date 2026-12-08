"""PERF-02: the counters of the album tree and of the REST API, by one grouped query, equal those computed in Python."""

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.album_counts import album_counts
from apps.core.models import Series, Study


class TestAlbumCounts(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.stewards = [User.objects.create_user(username=f'steward{i}') for i in range(3)]
        cls.member = User.objects.create_user(username='member')
        group = Group.objects.create(name='readers')
        cls.member.groups.add(group)
        cls.project = Project.objects.create(name='Counts')
        cls.project.stewards.add(*cls.stewards)
        ProjectMembership.objects.create(project=cls.project, user=cls.member)

        studies = [Study.objects.create(orthanc_id=f'st{i}', uid=f'1.{i}', patient_id=f'P{i % 3}') for i in range(6)]
        series = [Series.objects.create(orthanc_id=f'se{i}', uid=f'2.{i}', modality='CT', study=studies[i % 6]) for i in range(18)]

        cls.root = Album.objects.create(name='Root', category=Album.Category.ACQUISITION, project=cls.project)
        cls.root.series.set(series[:12])
        cls.root.stewards.add(*cls.stewards)
        cls.child = Album.objects.create(name='Child', category=Album.Category.ALGO, project=cls.project, parent=cls.root)
        cls.child.series.set(series[12:15])
        cls.child.stewards.add(cls.stewards[0])
        cls.grandchild = Album.objects.create(name='Grandchild', category=Album.Category.ALGO, project=cls.project, parent=cls.child)
        cls.hidden_child = Album.objects.create(name='Hidden child', category=Album.Category.ALGO, project=cls.project, parent=cls.root)
        cls.hidden_child.series.set(series[15:])
        cls.empty = Album.objects.create(name='Empty', category=Album.Category.HUMAN, project=cls.project)
        # Several memberships per album: the joins of the visibility must not multiply the counts.
        for album in (cls.root, cls.child, cls.grandchild, cls.empty):
            AlbumMembership.objects.create(album=album, user=cls.member)
            AlbumMembership.objects.create(album=album, group=group)

    def _expected(self, album: Album) -> tuple[int, int, int]:
        series = list(album.series.all())
        return len({s.study_id for s in series}), len(series), Album.objects.filter(parent=album).count()

    def test_counts_equal_python_truth(self):
        visible = list(Album.objects.visible_to(self.member).filter(project=self.project).values_list('pk', flat=True))
        counts = async_to_sync(album_counts)(visible, sub_albums=True)
        counted = {pk: (c['study_count'], c['series_count'], c['child_album_count']) for pk, c in counts.items()}
        self.assertEqual(set(counted), {self.root.pk, self.child.pk, self.grandchild.pk, self.empty.pk})
        for album in Album.objects.filter(pk__in=counted):
            with self.subTest(album=album.name):
                self.assertEqual(counted[album.pk], self._expected(album))
        # The hidden sub-album still counts among the sub-albums of its parent, as the tree always showed.
        self.assertEqual(counted[self.root.pk], (6, 12, 2))
        self.assertEqual(counted[self.empty.pk], (0, 0, 0))

    def test_project_page_shows_the_counts(self):
        self.client.force_login(self.member)
        response = self.client.get(f'/projects/{self.project.pk}/')
        self.assertEqual(response.status_code, 200)
        rows = {album.pk: (album.study_count, album.series_count, album.child_album_count) for album in response.context['albums']}
        self.assertEqual(rows[self.root.pk], (6, 12, 2))
        self.assertEqual(rows[self.child.pk], (3, 3, 1))

    def test_without_sub_albums(self):
        counts = async_to_sync(album_counts)([self.child.pk])
        self.assertEqual(counts, {self.child.pk: {'study_count': 3, 'series_count': 3}})

    def test_no_album(self):
        self.assertEqual(async_to_sync(album_counts)([]), {})

    def test_api_list_and_detail_show_the_counts(self):
        from apps.albums.models import UserToken

        _, raw = UserToken.create_token(self.member, name='counts')
        headers = {'Authorization': f'Bearer {raw}'}
        listed = self.client.get('/api/v1/albums/', {'project': self.project.pk, 'limit': 2}, headers=headers).json()
        self.assertEqual(listed['count'], 4)
        by_name = {item['name']: (item['study_count'], item['series_count']) for item in listed['items']}
        self.assertEqual(by_name, {'Child': (3, 3), 'Empty': (0, 0)})
        detail = self.client.get(f'/api/v1/albums/{self.root.album_id}/', headers=headers).json()
        self.assertEqual((detail['study_count'], detail['series_count']), (6, 12))
