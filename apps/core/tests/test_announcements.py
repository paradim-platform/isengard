"""FEAT-04: the announcements superusers write in the admin, shown on the projects page or on every page."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.core.models import Announcement
from apps.core.services import announcements
from apps.core.templatetags.markdown import render

User = get_user_model()


class AnnouncementTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # A clean slate: no announcement but those of the test.
        Announcement.objects.all().delete()
        cls.user = User.objects.create_user('reader', password='pw')

    def setUp(self):
        caches['shared'].clear()
        self.client.force_login(self.user)

    def announce(self, **fields):
        return Announcement.objects.create(**{'title_en': 'Planned maintenance', 'body_en': 'Orthanc restarts at **noon**.', **fields})

    def home(self, **headers):
        return self.client.get(reverse('list_projects'), headers=headers)


class TestWhereAndWhen(AnnouncementTestCase):
    def test_shown_on_the_projects_page(self):
        self.announce()
        response = self.home()
        self.assertContains(response, 'Planned maintenance')
        self.assertContains(response, '<strong>noon</strong>', html=True)

    def test_only_those_meant_for_every_page_elsewhere(self):
        self.announce(title_en='Home only')
        self.announce(title_en='Everywhere', everywhere=True)
        response = self.client.get(reverse('search_studies'))
        self.assertContains(response, 'Everywhere')
        self.assertNotContains(response, 'Home only')

    def test_the_sign_in_page_shows_those_meant_for_every_page(self):
        self.announce(title_en='Everywhere', everywhere=True)
        self.client.logout()
        self.assertContains(self.client.get(reverse('account_login')), 'Everywhere')

    def test_not_before_it_starts_nor_after_it_ends_nor_inactive(self):
        now = timezone.now()
        self.announce(title_en='Future', starts_at=now + timedelta(hours=1))
        self.announce(title_en='Past', starts_at=now - timedelta(days=2), ends_at=now - timedelta(days=1))
        self.announce(title_en='Inactive', active=False)
        self.announce(title_en='Current', starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1))
        response = self.home()
        self.assertContains(response, 'Current')
        for title in ('Future', 'Past', 'Inactive'):
            self.assertNotContains(response, title)

    def test_a_pending_announcement_starts_on_time_despite_the_cache(self):
        announcement = self.announce(starts_at=timezone.now() + timedelta(hours=1))
        self.assertNotContains(self.home(), 'Planned maintenance')
        # Cached as pending; once its start has passed, the next page shows it without reading the table again.
        Announcement.objects.filter(pk=announcement.pk).update(starts_at=timezone.now() - timedelta(minutes=1))
        cached = caches['shared'].get(announcements.CACHE_KEY)
        cached[0].starts_at = timezone.now() - timedelta(minutes=1)
        caches['shared'].set(announcements.CACHE_KEY, cached, 60)
        self.assertContains(self.home(), 'Planned maintenance')

    def test_ends_after_it_starts(self):
        with self.assertRaises(IntegrityError):
            self.announce(starts_at=timezone.now(), ends_at=timezone.now() - timedelta(days=1))


class TestLanguages(AnnouncementTestCase):
    def test_in_the_language_of_the_page_else_in_english(self):
        self.announce(title_fr='Maintenance prévue', body_fr='Orthanc redémarre à **midi**.')
        french = self.home(**{'Accept-Language': 'fr'})
        self.assertContains(french, 'Maintenance prévue')
        self.assertContains(french, 'midi')
        german = self.home(**{'Accept-Language': 'de'})
        self.assertContains(german, 'Planned maintenance')


class TestCache(AnnouncementTestCase):
    def test_read_once_then_from_the_cache(self):
        self.announce()
        self.home()
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(announcements.pending()), 1)
        # One read of the shared cache (a table too), none of the announcements.
        self.assertFalse([query for query in queries.captured_queries if 'core_announcement' in query['sql']])

    def test_saving_shows_the_change_at_once(self):
        announcement = self.announce()
        self.home()
        announcement.title_en = 'Edited'
        announcement.save()
        self.assertContains(self.home(), 'Edited')
        announcement.delete()
        self.assertNotContains(self.home(), 'Edited')

    def test_an_htmx_fragment_reads_nothing(self):
        self.announce()
        self.home()
        caches['shared'].clear()
        # A page of rows does not render the banners: the callable of the context processor is never called.
        response = self.client.get(reverse('list_projects'), {'page': 2}, headers={'HX-Request': 'true'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(caches['shared'].get(announcements.CACHE_KEY))


class TestDismissal(AnnouncementTestCase):
    def test_a_dismissible_banner_carries_its_key_and_the_script(self):
        announcement = self.announce()
        response = self.home()
        self.assertContains(response, f'data-announcement="{announcement.dismiss_key}"')
        self.assertContains(response, 'data-dismiss-announcement')
        self.assertContains(response, '/static/js/announcements.js')

    def test_editing_changes_the_key(self):
        announcement = self.announce()
        key = announcement.dismiss_key
        Announcement.objects.filter(pk=announcement.pk).update(updated_at=timezone.now() + timedelta(seconds=5))
        announcement.refresh_from_db()
        self.assertNotEqual(announcement.dismiss_key, key)

    def test_a_banner_that_cannot_be_closed(self):
        self.announce(dismissible=False)
        response = self.home()
        self.assertContains(response, 'Planned maintenance')
        self.assertNotContains(response, 'data-dismiss-announcement')


class TestMarkdown(TestCase):
    def test_no_raw_html(self):
        self.assertEqual(render('<script>alert(1)</script>'), '<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>\n')
        self.assertNotIn('<img', render('<img src=x onerror=alert(1)>'))

    def test_links_of_safe_schemes_only(self):
        self.assertIn('<a href="https://example.org" rel="noopener noreferrer" target="_blank">site</a>', render('[site](https://example.org)'))
        self.assertIn('<a href="mailto:help@example.org"', render('[help](mailto:help@example.org)'))
        self.assertNotIn('<a', render('[x](javascript:alert(1))'))
        self.assertNotIn('<a', render('[x](data:text/html,hi)'))

    def test_bold_italics_lists_and_line_breaks(self):
        html = render('**a** *b*\nc\n\n- one\n- two')
        for fragment in ('<strong>a</strong>', '<em>b</em>', '<br>', '<ul>', '<li>one</li>'):
            self.assertIn(fragment, html)

    def test_no_headings_nor_images(self):
        self.assertNotIn('<h1', render('# Title'))
        self.assertNotIn('<img', render('![x](https://example.org/x.png)'))


class TestAdmin(AnnouncementTestCase):
    def test_superusers_only(self):
        staff = User.objects.create_user('staff', password='pw', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse('admin:core_announcement_changelist')).status_code, 403)
        self.client.force_login(User.objects.create_superuser('root', 'root@example.com', 'pw'))
        self.assertEqual(self.client.get(reverse('admin:core_announcement_changelist')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:core_announcement_add')).status_code, 200)
