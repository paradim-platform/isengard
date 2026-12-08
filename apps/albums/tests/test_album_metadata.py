"""FEAT-06: the description in restricted Markdown up to 2,000 characters, and the metadata of an album: keywords, licence,
reference, contact."""

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from apps.albums.forms.album import MAX_KEYWORDS, AlbumForm
from apps.albums.models import Album, Keyword, Project, UserToken
from apps.albums.services.freeze import freeze_album
from apps.albums.tests.test_edit_album import EditAlbumTestCase

User = get_user_model()


class TestKeywordModel(TestCase):
    def test_unique_whatever_the_case(self):
        Keyword.objects.create(name='MRI')
        with self.assertRaises(IntegrityError):
            Keyword.objects.create(name='mri')

    def test_normalize(self):
        self.assertEqual(Keyword.normalize('  brain   tumour '), 'brain tumour')


class TestAlbumForm(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Metadata')
        Keyword.objects.create(name='MRI')

    def form(self, **data):
        return AlbumForm({'name': 'Album', 'description': '', 'category': 'acquisition', **data}, project=self.project)

    def test_keywords_are_split_deduplicated_and_reused_whatever_the_case(self):
        form = self.form(keywords='mri, Brain ,  brain, glioma grade  2,')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['keywords'], ['mri', 'Brain', 'glioma grade 2'])
        album = form.save(commit=False)
        album.project = self.project
        album.save()
        form.save_m2m()
        self.assertEqual(sorted(album.keywords.values_list('name', flat=True), key=str.lower), ['Brain', 'glioma grade 2', 'MRI'])
        self.assertEqual(Keyword.objects.filter(name__iexact='mri').count(), 1)

    def test_bounds(self):
        self.assertIn('keywords', self.form(keywords=', '.join(f'k{n}' for n in range(MAX_KEYWORDS + 1))).errors)
        self.assertIn('keywords', self.form(keywords='x' * (Keyword.MAX_LENGTH + 1)).errors)
        self.assertTrue(self.form(description='x' * 2000).is_valid())
        self.assertIn('description', self.form(description='x' * 2001).errors)
        self.assertIn('contact_email', self.form(contact_email='not an address').errors)

    def test_the_project_keywords_are_suggested(self):
        album = Album.objects.create(name='Tagged', category='acquisition', project=self.project)
        album.keywords.add(Keyword.objects.get(name='MRI'))
        html = str(self.form()['keywords'])
        self.assertIn('data-keyword-picker', html)
        self.assertIn('&quot;MRI&quot;', html)


class TestCreateAndEdit(EditAlbumTestCase):
    def test_the_settings_save_the_metadata(self):
        self.client.force_login(self.steward)
        response = self.client.post(
            self.url,
            self.payload(keywords='CT, liver', license='CC BY 4.0', reference='10.1234/abcd.5678', contact_email='data@example.org'),
        )
        self.assertEqual(response.status_code, 302)
        self.album.refresh_from_db()
        self.assertEqual((self.album.license, self.album.reference, self.album.contact_email), ('CC BY 4.0', '10.1234/abcd.5678', 'data@example.org'))
        self.assertEqual(sorted(self.album.keywords.values_list('name', flat=True)), ['CT', 'liver'])
        # Shown again in the form, and removed by an empty field.
        self.assertContains(self.client.get(self.url), 'value="CT, liver"')
        self.client.post(self.url, self.payload(keywords=''))
        self.assertFalse(self.album.keywords.exists())


class TestAlbumPage(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser('root', 'root@example.com', 'pw')
        cls.project = Project.objects.create(name='Shown')
        cls.album = Album.objects.create(
            name='Described',
            category='acquisition',
            project=cls.project,
            description='**Protocol** v2, see [the paper](https://example.org/paper).\n\n<script>alert(1)</script>',
            license='https://creativecommons.org/licenses/by/4.0/',
            reference='doi:10.1234/abcd',
            contact_email='data@example.org',
        )
        cls.album.keywords.add(Keyword.objects.create(name='brain MRI'))

    def setUp(self):
        self.client.force_login(self.user)

    def test_description_markdown_and_metadata(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))
        self.assertContains(response, '<strong>Protocol</strong>', html=True)
        self.assertContains(response, 'href="https://example.org/paper"')
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, 'data-collapsible')
        self.assertContains(response, f'{reverse("list_project_albums", args=[self.project.pk])}?keyword=brain%20MRI')
        self.assertContains(response, 'href="https://doi.org/10.1234/abcd"')
        self.assertContains(response, 'href="https://creativecommons.org/licenses/by/4.0/"')
        self.assertContains(response, 'href="mailto:data@example.org"')

    def test_reference_links(self):
        cases = {
            '10.1000/xyz123': 'https://doi.org/10.1000/xyz123',
            'https://doi.org/10.1000/xyz123': 'https://doi.org/10.1000/xyz123',
            'https://example.org/protocol': 'https://example.org/protocol',
            'Smith et al., 2025': '',
            'javascript:alert(1)': '',
        }
        for reference, url in cases.items():
            with self.subTest(reference=reference):
                self.assertEqual(Album(reference=reference).reference_url, url)

    def test_the_row_shows_the_description_as_text_and_the_keywords(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.pk]))
        self.assertContains(response, 'Protocol v2, see the paper.')
        self.assertContains(response, 'brain MRI')


class TestKeywordFilter(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser('root', 'root@example.com', 'pw')
        cls.project = Project.objects.create(name='Filtered')
        cls.root = Album.objects.create(name='Root', category='acquisition', project=cls.project)
        cls.child = Album.objects.create(name='Child', category='algorithm', project=cls.project, parent=cls.root)
        cls.other = Album.objects.create(name='Other', category='acquisition', project=cls.project)
        cls.child.keywords.add(Keyword.objects.create(name='Segmentation'))
        cls.other.keywords.add(Keyword.objects.create(name='CT'))

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('list_project_albums', args=[self.project.pk])

    def test_a_keyword_keeps_its_albums_and_their_ancestors(self):
        response = self.client.get(self.url, {'keyword': 'segmentation'})
        albums = {album.name: album.search_match for album in response.context['albums']}
        self.assertEqual(albums, {'Root': False, 'Child': True})

    def test_the_keywords_of_the_project_are_links(self):
        links = self.client.get(self.url, {'keyword': 'CT', 'sort': 'name'}).context['keyword_links']
        self.assertEqual([(link['name'], link['active']) for link in links], [('CT', True), ('Segmentation', False)])
        self.assertNotIn('keyword=', links[0]['url'])
        self.assertIn('keyword=Segmentation', links[1]['url'])
        self.assertIn('sort=name', links[1]['url'])

    def test_no_album_with_the_keyword(self):
        self.assertContains(self.client.get(self.url, {'keyword': 'PET'}), 'No album of this project has the keyword')


class TestApiAndFreeze(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser('root', 'root@example.com', 'pw')
        cls.project = Project.objects.create(name='API')
        cls.album = Album.objects.create(name='Shared', category='acquisition', project=cls.project, license='CC0', reference='10.1/x', contact_email='a@example.org')
        cls.album.keywords.add(Keyword.objects.create(name='PET'))
        Album.objects.create(name='Untagged', category='acquisition', project=cls.project)
        _, raw = UserToken.create_token(cls.user, name='metadata')
        cls.headers = {'Authorization': f'Bearer {raw}'}

    def test_the_api_gives_and_filters_by_the_metadata(self):
        items = self.client.get('/api/v1/albums/', {'keyword': 'pet'}, headers=self.headers).json()['items']
        self.assertEqual([item['name'] for item in items], ['Shared'])
        self.assertEqual((items[0]['keywords'], items[0]['license'], items[0]['reference'], items[0]['contact_email']), (['PET'], 'CC0', '10.1/x', 'a@example.org'))
        detail = self.client.get(f'/api/v1/albums/{self.album.album_id}/', headers=self.headers).json()
        self.assertEqual(detail['keywords'], ['PET'])

    def test_a_snapshot_keeps_the_metadata(self):
        snapshot = async_to_sync(freeze_album)(self.user, self.album, name='Shared v1', members=[])
        self.assertEqual((snapshot.license, snapshot.reference, snapshot.contact_email), ('CC0', '10.1/x', 'a@example.org'))
        self.assertEqual(list(snapshot.keywords.values_list('name', flat=True)), ['PET'])
