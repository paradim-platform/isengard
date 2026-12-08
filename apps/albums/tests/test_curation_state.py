"""The curation level of an album: one medal at a time (Album.CurationState: bronze, silver, gold), or none, set on the
creation and settings pages, shown in its color."""

import importlib
from http import HTTPStatus

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services import album_duplication
from apps.albums.tests.settings_data import album_settings_data

User = get_user_model()


class CurationStateTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.editor = User.objects.create_user(username='editor', password='x')
        cls.viewer = User.objects.create_user(username='viewer', password='x')
        cls.project = Project.objects.create(name='Curation')
        cls.project.stewards.add(cls.steward)
        for user in (cls.editor, cls.viewer):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.album = Album.objects.create(name='Cohort', category='acquisition', project=cls.project)
        AlbumMembership.objects.create(album=cls.album, user=cls.editor, can_manage_settings=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.viewer)

    def edit(self, user, **details):
        self.client.force_login(user)
        return self.client.post(reverse('edit_album', args=[self.album.album_id]), album_settings_data(self.album, **details))


class TestCurationStateField(CurationStateTestCase):
    def test_an_album_starts_without_curation_state(self):
        self.assertEqual(self.album.curation_state, '')

    def test_the_levels_are_the_medals_from_bronze_to_gold(self):
        self.assertEqual(Album.CurationState.values, ['bronze', 'silver', 'gold'])
        self.assertEqual(Album.CurationState.labels, ['Bronze', 'Silver', 'Gold'])

    def test_the_settings_page_offers_one_state_or_none(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('edit_album', args=[self.album.album_id]))

        field = response.context['form'].fields['curation_state']
        self.assertEqual([value for value, _ in field.choices], ['', 'bronze', 'silver', 'gold'])
        self.assertContains(response, '<select name="curation_state"')
        self.assertContains(response, 'Not specified')
        self.assertContains(response, 'Curation level')
        self.assertContains(response, 'Bronze: the data as received. Silver: cleaned and checked. Gold: curated and validated, ready to use.')

    def test_the_state_comes_right_after_the_category(self):
        self.client.force_login(self.steward)

        fields = list(self.client.get(reverse('edit_album', args=[self.album.album_id])).context['form'].fields)

        self.assertEqual(fields[fields.index('category') + 1], 'curation_state')

    def test_who_manages_the_settings_sets_the_state(self):
        response = self.edit(self.editor, curation_state='silver')

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.album.refresh_from_db()
        self.assertEqual(self.album.curation_state, Album.CurationState.SILVER)

    def test_choosing_another_state_replaces_the_previous_one(self):
        self.edit(self.steward, curation_state='bronze')
        self.edit(self.steward, curation_state='gold')

        self.album.refresh_from_db()
        self.assertEqual(self.album.curation_state, 'gold')

    def test_the_state_can_be_unset(self):
        Album.objects.filter(pk=self.album.pk).update(curation_state='silver')

        self.edit(self.steward, curation_state='')

        self.album.refresh_from_db()
        self.assertEqual(self.album.curation_state, '')

    def test_an_unknown_state_is_refused(self):
        for state in ('perfect', 'validated'):
            with self.subTest(state=state):
                response = self.edit(self.steward, curation_state=state)

                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.album.refresh_from_db()
        self.assertEqual(self.album.curation_state, '')

    def test_a_member_without_manage_settings_cannot_change_it(self):
        response = self.edit(self.viewer, curation_state='gold')

        self.assertIn(response.status_code, (HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND))
        self.album.refresh_from_db()
        self.assertEqual(self.album.curation_state, '')

    def test_a_new_album_and_a_new_sub_album_take_a_state(self):
        self.client.force_login(self.steward)
        data = {'description': '', 'category': 'acquisition', 'stewards': [self.steward.pk], 'curation_state': 'bronze'}

        self.client.post(reverse('create_album'), data | {'project': self.project.pk, 'name': 'New'})
        self.client.post(reverse('create_sub_album', args=[self.album.album_id]), data | {'name': 'Child'})

        self.assertEqual(Album.objects.get(name='New').curation_state, 'bronze')
        self.assertEqual(Album.objects.get(name='Child').curation_state, 'bronze')


class TestCurationStateOnTheAlbumPage(CurationStateTestCase):
    def get(self):
        self.client.force_login(self.viewer)
        return self.client.get(reverse('album_studies', args=[self.album.album_id]))

    def test_the_page_shows_the_level_as_a_badge_and_in_the_details_in_its_color(self):
        Album.objects.filter(pk=self.album.pk).update(curation_state='silver')

        response = self.get()

        self.assertContains(response, 'data-curation-state="silver"')
        self.assertContains(response, 'curation-silver curation-pill')
        # The details: a swatch beside the name of the level, hidden from screen readers as the name follows.
        self.assertContains(response, 'data-curation-swatch="silver" aria-hidden="true"')
        self.assertContains(response, 'curation-silver curation-swatch')
        self.assertContains(response, 'Curation level:')

    def test_without_state_the_details_say_so_and_no_badge_is_shown(self):
        response = self.get()

        self.assertNotContains(response, 'data-curation-state')
        self.assertNotContains(response, 'data-curation-swatch')
        self.assertContains(response, 'Curation level:')
        self.assertContains(response, 'Not specified')

    def test_the_state_is_translated(self):
        self.client.force_login(self.viewer)
        for state, french, german in (('bronze', 'Bronze', 'Bronze'), ('silver', 'Argent', 'Silber'), ('gold', 'Or', 'Gold')):
            Album.objects.filter(pk=self.album.pk).update(curation_state=state)
            with self.subTest(state=state):
                url = reverse('album_studies', args=[self.album.album_id])
                response = self.client.get(url, HTTP_ACCEPT_LANGUAGE='fr')

                self.assertContains(response, f'Niveau de curation : {french}')
                self.assertContains(response, 'Niveau de curation :</dt>')
                self.assertContains(self.client.get(url, HTTP_ACCEPT_LANGUAGE='de'), f'Kurationsstufe: {german}')


class TestCurationStateIsCopied(CurationStateTestCase):
    async def test_a_duplicate_and_a_snapshot_keep_the_state_of_their_source(self):
        from apps.albums.services.freeze import freeze_album

        await Album.objects.filter(pk=self.album.pk).aupdate(curation_state='silver')
        album = await Album.objects.select_related('project').aget(pk=self.album.pk)

        duplicate = await album_duplication.duplicate_album(self.steward, album, name='Copy')
        snapshot = await freeze_album(self.steward, album, name='Frozen', members=[])

        self.assertEqual(duplicate.album.curation_state, 'silver')
        self.assertEqual(snapshot.curation_state, 'silver')
        self.assertLessEqual(snapshot.frozen_at, timezone.now())


class TestMigrationToMedals(CurationStateTestCase):
    """Migration 0022: the four states of 0020 become the three medals, and back."""

    def test_each_state_takes_its_medal_and_goes_back(self):
        migration = importlib.import_module('apps.albums.migrations.0022_album_curation_level_medals')
        albums = {
            state: Album.objects.create(name=f'Album {state}', category='acquisition', project=self.project, curation_state=state)
            for state in ('raw', 'in_progress', 'curated', 'validated', '')
        }

        migration._rename(migration.TO_MEDALS)(django_apps, None)

        levels = {state: Album.objects.get(pk=album.pk).curation_state for state, album in albums.items()}
        self.assertEqual(levels, {'raw': 'bronze', 'in_progress': 'bronze', 'curated': 'silver', 'validated': 'gold', '': ''})

        migration._rename(migration.FROM_MEDALS)(django_apps, None)

        states = {state: Album.objects.get(pk=album.pk).curation_state for state, album in albums.items()}
        self.assertEqual(states, {'raw': 'raw', 'in_progress': 'raw', 'curated': 'curated', 'validated': 'validated', '': ''})


class TestCurationInTheAlbumList(CurationStateTestCase):
    """The albums of a project page: a swatch of each album's level, in its own column between the name and the category."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.gold = Album.objects.create(name='Gold set', category='acquisition', project=cls.project, curation_state='gold')
        cls.bronze = Album.objects.create(name='Bronze set', category='acquisition', project=cls.project, curation_state='bronze')
        cls.silver_child = Album.objects.create(name='Silver child', category='algorithm', project=cls.project, parent=cls.gold, curation_state='silver')

    def get(self, **params):
        self.client.force_login(self.steward)
        return self.client.get(reverse('list_project_albums', args=[self.project.id]), params)

    def test_the_curation_column_sits_between_the_name_and_the_category(self):
        content = self.get().content.decode()

        head = content[content.index('<thead') : content.index('</thead>')]
        self.assertLess(head.index('Name'), head.index('Curation'))
        self.assertLess(head.index('Curation'), head.index('Category'))

    def test_each_row_shows_the_swatch_of_its_level_between_the_name_and_the_category(self):
        content = self.get().content.decode()

        for album, level in ((self.gold, 'gold'), (self.bronze, 'bronze'), (self.silver_child, 'silver')):
            with self.subTest(album=album.name):
                row = content[content.index(f'id="album-row-{album.album_id}"') :]
                row = row[: row.index('</tr>')]
                swatch = row.index(f'data-curation-swatch="{level}"')
                self.assertLess(row.index(album.name), swatch)
                # The category cell: the last mention of the category in the row (the icon before the name has it as title).
                self.assertLess(swatch, row.rindex(album.get_category_display()))
                self.assertIn(f'class="curation-{level} curation-swatch', row)
                self.assertIn(f'aria-label="Curation level: {level.capitalize()}"', row)

    def test_an_album_without_level_has_no_swatch(self):
        content = self.get().content.decode()

        row = content[content.index(f'id="album-row-{self.album.album_id}"') :]
        self.assertNotIn('data-curation-swatch', row[: row.index('</tr>')])

    def test_sorts_the_siblings_by_level_from_none_to_gold_and_back(self):
        def roots(response):
            return [album.name for album in response.context['albums'] if album.parent_id is None]

        self.assertEqual(roots(self.get(sort='curation')), ['Cohort', 'Bronze set', 'Gold set'])
        self.assertEqual(roots(self.get(sort='-curation')), ['Gold set', 'Bronze set', 'Cohort'])

    def test_the_swatch_is_translated(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('list_project_albums', args=[self.project.id]), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'aria-label="Niveau de curation : Or"')
