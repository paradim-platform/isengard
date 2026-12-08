from http import HTTPStatus
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.albums.models import Album, ProjectMembership
from apps.albums.models.project import Project
from apps.albums.views.albums.list import ALBUM_PAGE_SIZE
from apps.core.models import Series, Study

User = get_user_model()


class TestAlbums(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.steward)

        cls.user = User.objects.create_user(username='testuser', password='testpassword')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)

        cls.parent_album = Album.objects.create(
            name='Parent Album',
            description='Parent album',
            public=True,
            category='acquisition',
            project=cls.project,
        )

        cls.parent_album2 = Album.objects.create(
            name='Parent Album 2',
            description='Second parent album',
            public=True,
            category='algorithm',
            project=cls.project,
        )

        cls.child_album = Album.objects.create(
            name='Child Album',
            description='Child album',
            public=True,
            category='acquisition',
            parent=cls.parent_album,
            project=cls.project,
        )

        cls.grand_child_album = Album.objects.create(
            name='Grand Child Album',
            description='Grand child album',
            public=True,
            category='acquisition',
            parent=cls.child_album,
            project=cls.project,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_list_albums_shows_full_tree_with_levels(self):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        albums = list(response.context['albums'])

        # Children are rendered inline, right after their parent, with a level.
        self.assertEqual(
            [(album.name, album.level) for album in albums],
            [
                ('Parent Album', 0),
                ('Child Album', 1),
                ('Grand Child Album', 2),
                ('Parent Album 2', 0),
            ],
        )

    def test_list_albums_includes_child_albums(self):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

        response = self.client.get(url)

        albums = list(response.context['albums'])

        self.assertIn(self.parent_album, albums)
        self.assertIn(self.parent_album2, albums)
        self.assertIn(self.child_album, albums)
        self.assertIn(self.grand_child_album, albums)


class TestProjectAlbumTree(TestCase):
    """PERF-6 (#118): the project page builds the album tree with a constant number of queries."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Tree Project')
        cls.user = User.objects.create_user(username='tree-member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        cls.steward = User.objects.create_user(username='tree-steward', password='x')
        cls.root = Album.objects.create(name='Root', public=True, category='acquisition', project=cls.project)
        cls.root.stewards.add(cls.steward)
        study = Study.objects.create(orthanc_id='tree-study', uid='9.9')
        other_study = Study.objects.create(orthanc_id='tree-other-study', uid='9.8')
        cls.root.series.set(
            [
                Series.objects.create(orthanc_id='tree-ct', uid='9.9.1', modality='CT', study=study),
                Series.objects.create(orthanc_id='tree-mr', uid='9.9.2', modality='MR', study=study),
                Series.objects.create(orthanc_id='tree-unknown', uid='9.8.1', modality='', study=other_study),
            ]
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

    def _add_branch(self, suffix: str, depth: int) -> None:
        parent = self.root
        for level in range(depth):
            parent = Album.objects.create(name=f'Branch {suffix} {level}', public=True, category='human', project=self.project, parent=parent)
            parent.stewards.add(self.steward)

    def test_number_of_queries_does_not_grow_with_the_album_tree(self):
        self._add_branch('a', depth=1)
        self.client.get(self.url)  # warm-up: one-off lookups cached by the first request must not skew the comparison
        with CaptureQueriesContext(connection) as before:
            self.client.get(self.url)

        for suffix in 'bcd':
            self._add_branch(suffix, depth=3)
        # The new albums change the set the statistics are cached for: computed once, then read from the cache as before.
        self.client.get(self.url)
        with CaptureQueriesContext(connection) as after:
            response = self.client.get(self.url)

        self.assertEqual(len(after), len(before))
        self.assertEqual(len(response.context['albums']), 11)

    def test_albums_are_annotated_for_display(self):
        self._add_branch('a', depth=2)

        albums = {album.name: album for album in self.client.get(self.url).context['albums']}

        self.assertEqual(albums['Root'].modalities_display, 'CT, MR')
        self.assertEqual(albums['Root'].study_count, 2)
        self.assertEqual(albums['Root'].series_count, 3)
        self.assertEqual(albums['Branch a 1'].study_count, 0)
        self.assertEqual(albums['Root'].child_album_count, 1)
        self.assertEqual([steward.username for steward in albums['Root'].stewards.all()], ['tree-steward'])
        self.assertEqual(albums['Branch a 1'].modalities_display, '-')
        self.assertEqual(albums['Branch a 1'].level, 2)

    def test_siblings_follow_category_then_name_order_at_every_level(self):
        Album.objects.create(name='Z algo', public=True, category='algorithm', project=self.project, parent=self.root)
        Album.objects.create(name='B human', public=True, category='human', project=self.project, parent=self.root)
        Album.objects.create(name='A acquisition', public=True, category='acquisition', project=self.project, parent=self.root)
        Album.objects.create(name='Another root', public=True, category='algorithm', project=self.project)

        albums = self.client.get(self.url).context['albums']

        self.assertEqual(
            [(album.name, album.level) for album in albums],
            [('Root', 0), ('A acquisition', 1), ('B human', 1), ('Z algo', 1), ('Another root', 0)],
        )

    def test_visible_sub_album_of_a_hidden_parent_is_not_listed(self):
        hidden = Album.objects.create(name='Hidden', category='acquisition', project=self.project)
        Album.objects.create(name='Visible child', public=True, category='acquisition', project=self.project, parent=hidden)

        names = [album.name for album in self.client.get(self.url).context['albums']]

        self.assertEqual(names, ['Root'])

    def test_albums_of_other_projects_are_not_listed(self):
        other = Project.objects.create(name='Other Tree Project', public=True)
        Album.objects.create(name='Elsewhere', public=True, category='acquisition', project=other)

        names = [album.name for album in self.client.get(self.url).context['albums']]

        self.assertEqual(names, ['Root'])


class TestProjectAlbumFilter(TestCase):
    """The name filter of the project page keeps the matching albums and, for context, their ancestors."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Filter Project')
        cls.user = User.objects.create_user(username='filter-member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        cls.ct = Album.objects.create(name='CT acquisition', public=True, category='acquisition', project=cls.project)
        cls.seg = Album.objects.create(name='Lung segmentation', public=True, category='algorithm', project=cls.project, parent=cls.ct)
        cls.review = Album.objects.create(name='Review', description='Radiologist check of the lungs', public=True, category='human', project=cls.project, parent=cls.seg)
        cls.mr = Album.objects.create(name='MR acquisition', public=True, category='acquisition', project=cls.project)

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

    def _listed(self, search: str) -> list[tuple[str, bool]]:
        return [(album.name, album.search_match) for album in self.client.get(self.url, {'search': search}).context['albums']]

    def test_without_filter_every_album_matches(self):
        self.assertEqual(self._listed(''), [('CT acquisition', True), ('Lung segmentation', True), ('Review', True), ('MR acquisition', True)])

    def test_a_matching_sub_album_keeps_its_ancestors(self):
        self.assertEqual(self._listed('segmentation'), [('CT acquisition', False), ('Lung segmentation', True)])

    def test_the_description_and_the_case_do_not_matter(self):
        self.assertEqual(self._listed('LUNG'), [('CT acquisition', False), ('Lung segmentation', True), ('Review', True)])

    def test_a_matching_parent_does_not_bring_its_sub_albums(self):
        self.assertEqual(self._listed('acquisition'), [('CT acquisition', True), ('MR acquisition', True)])

    def test_nothing_matches(self):
        response = self.client.get(self.url, {'search': 'brain'})

        self.assertEqual(response.context['albums'], [])
        self.assertContains(response, 'No matching albums')
        self.assertContains(response, 'id="album-filters"')

    def test_the_filter_is_offered_only_when_the_project_has_albums(self):
        empty = Project.objects.create(name='Empty Project', public=True)

        response = self.client.get(reverse('list_project_albums', kwargs={'project_id': empty.id}))

        self.assertNotContains(response, 'id="album-filters"')
        self.assertContains(response, 'No albums yet')

    def test_the_category_of_the_statistics_keeps_the_filter(self):
        response = self.client.get(self.url, {'search': 'lung'})

        self.assertContains(response, '<input type="hidden" name="search" value="lung">', html=False)

    def test_the_sort_links_keep_the_filter(self):
        response = self.client.get(self.url, {'search': 'lung'})

        self.assertContains(response, f'href="{self.url}?search=lung&amp;sort=name"', html=False)


class TestProjectAlbumFolding(TestCase):
    """Each row of the project page tells its parent row and, when sub-album rows follow it, offers to fold them."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folding Project')
        cls.user = User.objects.create_user(username='folding-member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        cls.ct = Album.objects.create(name='CT acquisition', public=True, category='acquisition', project=cls.project)
        cls.seg = Album.objects.create(name='Lung segmentation', public=True, category='algorithm', project=cls.project, parent=cls.ct)
        cls.review = Album.objects.create(name='Review', public=True, category='human', project=cls.project, parent=cls.seg)
        cls.mr = Album.objects.create(name='MR acquisition', public=True, category='acquisition', project=cls.project)

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

    def _branches(self, response) -> list[tuple[str, str | None, bool]]:
        return [(album.name, album.tree_parent, album.has_sub_albums) for album in response.context['albums']]

    def test_rows_tell_their_parent_and_whether_they_have_sub_albums(self):
        response = self.client.get(self.url)

        self.assertEqual(
            self._branches(response),
            [
                ('CT acquisition', None, True),
                ('Lung segmentation', self.ct.album_id, True),
                ('Review', self.seg.album_id, False),
                ('MR acquisition', None, False),
            ],
        )
        self.assertContains(response, f'data-album="{self.review.album_id}" data-parent="{self.seg.album_id}"', html=False)
        self.assertContains(response, 'class="album-toggle', count=2)
        self.assertContains(response, 'toggleAlbumBranch')

    def test_a_branch_emptied_by_the_filter_has_nothing_to_fold(self):
        response = self.client.get(self.url, {'search': 'segmentation'})

        self.assertEqual(self._branches(response), [('CT acquisition', None, True), ('Lung segmentation', self.ct.album_id, False)])
        # The tree opens unfolded under a filter, so that no match is hidden.
        self.assertContains(response, '<div id="albums-table" data-searching>', html=False)

    def test_the_last_row_of_a_page_knows_its_sub_albums_on_the_next_page(self):
        roots = [Album.objects.create(name=f'Album {index:03d}', public=True, category='acquisition', project=self.project) for index in range(ALBUM_PAGE_SIZE)]
        Album.objects.create(name='Sub-album', public=True, category='human', project=self.project, parent=roots[-1])

        # Sorted by name, the 50 roots 'Album …' fill the first page: the sub-album of the last one opens the second.
        first = self.client.get(self.url, {'sort': 'name'})
        second = self.client.get(self.url, {'sort': 'name', 'page': '2'}, headers={'HX-Request': 'true'})

        last_of_first = first.context['albums'][-1]
        self.assertEqual((last_of_first.name, last_of_first.has_sub_albums), ('Album 049', True))
        self.assertEqual(self._branches(second)[0], ('Sub-album', roots[-1].album_id, False))


class TestProjectAlbumInfiniteScroll(TestCase):
    """The project page lists the first ALBUM_PAGE_SIZE rows of the album tree; its last row loads the next page with HTMX."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Scroll Project')
        cls.user = User.objects.create_user(username='scroll-member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        # A page and a few rows, the last root album with a sub-album, which falls on the second page.
        roots = [Album.objects.create(name=f'Album {index:03d}', public=True, category='acquisition', project=cls.project) for index in range(ALBUM_PAGE_SIZE + 4)]
        Album.objects.create(name='Sub-album', public=True, category='human', project=cls.project, parent=roots[-1])
        cls.row_count = len(roots) + 1

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

    def _names(self, response) -> list[str]:
        return [album.name for album in response.context['albums']]

    def test_first_page_lists_a_page_of_rows_and_links_the_next_one(self):
        response = self.client.get(self.url, {'sort': '-name'})

        self.assertTemplateUsed(response, 'albums.html')
        self.assertEqual(len(response.context['albums']), ALBUM_PAGE_SIZE)
        # The next page keeps the sort.
        self.assertEqual(response.context['next_page_url'], f'{self.url}?sort=-name&page=2')
        self.assertContains(response, 'hx-trigger="intersect once, click"')

    def test_next_page_returns_only_the_remaining_rows_of_the_tree(self):
        first = self.client.get(self.url)
        second = self.client.get(self.url, {'page': '2'}, headers={'HX-Request': 'true'})

        self.assertTemplateNotUsed(second, 'albums.html')
        self.assertTemplateUsed(second, 'partials/album_page_rows.html')
        self.assertIsNone(second.context['next_page_url'])
        self.assertNotContains(second, 'intersect once')
        # The pages neither overlap nor leave an album out, and the tree goes on: the sub-album stays under its parent.
        self.assertEqual(self._names(first) + self._names(second), [f'Album {index:03d}' for index in range(ALBUM_PAGE_SIZE + 4)] + ['Sub-album'])
        self.assertEqual([album.level for album in second.context['albums']][-2:], [0, 1])
        # Each row of the page gets its actions.
        self.assertContains(second, 'class="favorite-toggle ', count=self.row_count - ALBUM_PAGE_SIZE)

    def test_pages_follow_the_filter(self):
        first = self.client.get(self.url, {'search': 'album 0'})
        second = self.client.get(self.url, {'search': 'album 0', 'page': '2'}, headers={'HX-Request': 'true'})

        self.assertEqual(first.context['next_page_url'], f'{self.url}?search=album+0&page=2')
        self.assertEqual(len(self._names(first)) + len(self._names(second)), ALBUM_PAGE_SIZE + 4)

    def test_full_page_always_starts_at_the_first_page(self):
        response = self.client.get(self.url, {'page': '2'})

        self.assertTemplateUsed(response, 'albums.html')
        self.assertEqual(self._names(response)[0], 'Album 000')

    def test_page_past_the_end_is_empty(self):
        response = self.client.get(self.url, {'page': '99'}, headers={'HX-Request': 'true'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['albums'], [])


class TestCreateAlbum(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Host Project')
        cls.project.stewards.add(cls.steward)

    def setUp(self):
        # Log in as the project steward: after creating an album the view
        # redirects to the project page, which is only visible to them.
        self.client.force_login(self.steward)

    def test_create_album(self):
        # Test GET form
        # Given
        url = reverse('create_album')

        # When
        response = self.client.get(f'{url}?project={self.project.id}')

        # Then
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(Album.objects.count(), 0)

        # Test POST form
        # Given
        data = {
            'name': 'Test Album',
            'description': 'This is a test album.',
            'category': 'acquisition',
            'project': self.project.id,
        }

        # When
        response = self.client.post(url, data=data)

        # Then
        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertRedirects(
            response,
            reverse('list_project_albums', kwargs={'project_id': self.project.id}),
        )
        self.assertEqual(Album.objects.count(), 1)
        new_album = Album.objects.first()
        self.assertEqual(new_album.name, 'Test Album')
        self.assertEqual(new_album.description, 'This is a test album.')
        self.assertEqual(new_album.category, Album.Category.ACQUISITION)
        self.assertEqual(new_album.project, self.project)

    def test_create_album_missing_name(self):
        url = reverse('create_album')
        data = {
            'name': '',
            'description': 'Some description',
            'category': 'acquisition',
            'project': self.project.id,
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Album.objects.count(), 0)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_create_album_missing_category(self):
        url = reverse('create_album')
        data = {
            'name': 'Valid Name',
            'description': 'Some description',
            'category': '',
            'project': self.project.id,
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Album.objects.count(), 0)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('category', form.errors)

    def test_create_album_invalid_category(self):
        url = reverse('create_album')
        data = {
            'name': 'Valid Name',
            'description': 'Some description',
            'category': 'invalid_choice',
            'project': self.project.id,
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Album.objects.count(), 0)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('category', form.errors)

    def test_create_album_duplicate_name(self):
        # Pre-create an album with the conflicting name
        Album.objects.create(
            name='Duplicate Name',
            category='acquisition',
            project=self.project,
        )
        self.assertEqual(Album.objects.count(), 1)

        url = reverse('create_album')
        data = {
            'name': 'Duplicate Name',
            'description': 'Some description',
            'category': 'algorithm',
            'project': self.project.id,
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Album.objects.count(), 1)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_create_album_name_too_long(self):
        url = reverse('create_album')
        long_name = 'a' * 256
        data = {
            'name': long_name,
            'description': 'Some description',
            'category': 'acquisition',
            'project': self.project.id,
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Album.objects.count(), 0)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_create_album_with_stewards(self):
        other = User.objects.create_user(username='album_steward', password='x')
        ProjectMembership.objects.create(project=self.project, user=other)
        url = reverse('create_album')
        data = {
            'name': 'Album With Stewards',
            'category': 'acquisition',
            'project': self.project.id,
            'stewards': [self.steward.id, other.id],
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        album = Album.objects.get(name='Album With Stewards')
        self.assertEqual(album.stewards.count(), 2)

    def test_create_album_method_not_allowed(self):
        url = reverse('create_album')
        response = self.client.put(url)
        self.assertEqual(response.status_code, HTTPStatus.METHOD_NOT_ALLOWED)


class TestCreateAlbumAccessControl(TestCase):
    """SEC-2 (#82): only project admins (project stewards and superusers) create albums,
    and the stewards of a new album are chosen among the members of its project."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Private Project')
        cls.public_project = Project.objects.create(name='Public Project', public=True)

        cls.steward = User.objects.create_user(username='project_steward', password='x')
        cls.member = User.objects.create_user(username='project_member', password='x')
        cls.group_member = User.objects.create_user(username='group_member', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.superuser = User.objects.create_superuser(username='root', password='x')

        cls.project.stewards.add(cls.steward)
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        radiology = Group.objects.create(name='radiology')
        cls.group_member.groups.add(radiology)
        ProjectMembership.objects.create(project=cls.project, group=radiology)

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)
        self.url = reverse('create_album')

    def _post(self, **fields):
        return self.client.post(self.url, {'name': 'New Album', 'category': 'acquisition', 'project': self.project.id, **fields})

    def _albums_page(self):
        return self.client.get(reverse('list_project_albums', kwargs={'project_id': self.project.id}))

    def _assert_redirects_to_login(self, response, next_url):
        self.assertRedirects(response, f'{reverse("account_login")}?{urlencode({"next": next_url})}', fetch_redirect_response=False)

    def _assert_no_album_created(self):
        self.assertFalse(Album.objects.filter(name='New Album').exists())

    # Anonymous visitors are sent to the login page.

    def test_anonymous_is_redirected_to_login_on_create_album_page(self):
        response = self.client.get(self.url, {'project': self.project.id})

        self._assert_redirects_to_login(response, f'{self.url}?project={self.project.id}')

    def test_anonymous_cannot_create_album(self):
        response = self._post()

        self._assert_redirects_to_login(response, self.url)
        self._assert_no_album_created()

    # Users who cannot see the project get a 404.

    def test_outsider_gets_404_on_create_album_page(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url, {'project': self.project.id})

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_outsider_gets_404_and_creates_no_album(self):
        self.client.force_login(self.outsider)

        response = self._post()

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self._assert_no_album_created()

    # Users who can see the project but do not administer it get a 403.

    def test_project_member_gets_403_and_creates_no_album(self):
        self.client.force_login(self.member)

        response = self._post()

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self._assert_no_album_created()

    def test_visitor_of_public_project_gets_403_and_creates_no_album(self):
        self.client.force_login(self.outsider)

        response = self._post(project=self.public_project.id)

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self._assert_no_album_created()

    # Project admins create albums in their project.

    def test_project_steward_creates_album_in_the_project(self):
        self.client.force_login(self.steward)

        response = self._post()

        self.assertRedirects(response, reverse('list_project_albums', kwargs={'project_id': self.project.id}), fetch_redirect_response=False)
        self.assertEqual(Album.objects.get(name='New Album').project, self.project)

    def test_superuser_creates_album_in_any_project(self):
        self.client.force_login(self.superuser)

        response = self._post(project=self.public_project.id)

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertEqual(Album.objects.get(name='New Album').project, self.public_project)

    # A missing or invalid project is a 404, not a server error.

    def test_missing_project_returns_404(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.url, {'name': 'New Album', 'category': 'acquisition'})

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self._assert_no_album_created()

    def test_non_numeric_project_returns_404(self):
        self.client.force_login(self.steward)

        response = self._post(project='not-a-number')

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self._assert_no_album_created()

    def test_unknown_project_returns_404(self):
        self.client.force_login(self.superuser)

        response = self._post(project=999999)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self._assert_no_album_created()

    # Stewards of the new album are chosen among the members of its project.

    def test_outsider_cannot_be_made_steward(self):
        self.client.force_login(self.steward)

        response = self._post(stewards=[self.outsider.id])

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertIn('stewards', response.context['form'].errors)
        self._assert_no_album_created()

    def test_project_members_can_be_made_stewards(self):
        self.client.force_login(self.steward)

        response = self._post(stewards=[self.steward.id, self.member.id, self.group_member.id])

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertCountEqual(Album.objects.get(name='New Album').stewards.all(), [self.steward, self.member, self.group_member])

    # The project page only offers album creation to project admins.

    def test_project_member_is_not_offered_album_creation(self):
        self.client.force_login(self.member)

        response = self._albums_page()

        self.assertNotContains(response, f'href="{self.url}?project={self.project.id}"')

    def test_project_steward_is_offered_album_creation(self):
        self.client.force_login(self.steward)

        response = self._albums_page()

        self.assertContains(response, f'href="{self.url}?project={self.project.id}"')
