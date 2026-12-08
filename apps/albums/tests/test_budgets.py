"""Weight budgets of the list pages (PERF-01, docs/roadmap-2026-11-analyse-optimisations.md): icons drawn from the sprite, no
form nor CSRF token in the rows, rows without their template indentation.

Measured on develop before PERF-01, with the data below: 587 KB and 628 ``<svg>`` for the album page, 401 KB and 104 forms for
the project page. A budget that fails means a row grew: look for an inline ``<svg>``, an ``{% include %}`` or a form in a row.
"""

import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import TestCase, tag
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.study_filters import PATIENT_PAGE_SIZE, STUDY_PAGE_SIZE
from apps.albums.views.albums.list import ALBUM_PAGE_SIZE
from apps.core.models import Series, Study
from apps.core.templatetags.icons import ICONS, icon_svg

User = get_user_model()

# 253.7 KB measured since the sprite left its shared stroke to styles.css (255.6 KB before, 2 KB less on every page).
ALBUM_PAGE_MAX_BYTES = 250 * 1024
# 160 KiB at PERF-01, for 163.3 KB measured; 164 KiB since the theme switcher of the header (1.7 KB once per page, no row grew);
# 172 KiB since the category icon before each album's name (115 bytes a row, its four new symbols 2.3 KB once per page), for
# 173.5 KB measured; 171.6 KB since the lighter sprite.
PROJECT_PAGE_MAX_BYTES = 172 * 1024
# The sprite's symbols are drawn once; the few icons a page shows once (header, buttons of the album) may stay inline.
MAX_INLINE_SVG = 20


def inline_svg_count(html: str) -> int:
    """The ``<svg>`` drawn inline: neither a ``<use>`` of the sprite nor the sprite itself."""
    return len(re.findall(r'<svg(?![^>]*>\s*<use )', html)) - 1


@tag('budget')
class TestPageBudgets(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='steward', password='x', first_name='Ada', last_name='Lovelace', email='ada@example.org')
        cls.project = Project.objects.create(name='Budget')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        cls.album = Album.objects.create(name='Big album', description='Thorax CT of the screening cohort', category='acquisition', project=cls.project)
        cls.album.stewards.add(cls.user)
        studies = Study.objects.bulk_create(
            Study(
                orthanc_id=f'study-{index}',
                uid=f'1.2.826.0.1.3680043.8.498.{index}',
                date=date(2024, 1, 1 + index % 28),
                description=f'CT THORAX ABDOMEN PELVIS {index}',
                patient_id=f'PAT-{index:08d}',
                patient_name=f'DOE^JOHN^{index}',
                accession_number=f'ACC{index:06d}',
            )
            for index in range(STUDY_PAGE_SIZE + 10)
        )
        series = Series.objects.bulk_create(
            Series(orthanc_id=f'series-{study.pk}-{index}', uid=f'{study.uid}.{index}', modality=modality, description=f'AX {modality} 1.25mm', study=study)
            for study in studies
            for index, modality in enumerate(('CT', 'PT', 'SEG'))
        )
        cls.album.series.add(*series)
        for index in range(ALBUM_PAGE_SIZE + 10):
            album = Album.objects.create(name=f'Cohort {index:03d}', description=f'Results of the algorithm, version {index}', category='algorithm', project=cls.project)
            album.stewards.add(cls.user)
            AlbumMembership.objects.create(album=album, user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def test_the_album_page_of_50_studies(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))
        html = response.content.decode()

        self.assertEqual(len(response.context['content']), STUDY_PAGE_SIZE)
        self.assertLess(len(response.content), ALBUM_PAGE_MAX_BYTES)
        self.assertLessEqual(inline_svg_count(html), MAX_INLINE_SVG)
        self.assertIn('<symbol id="icon-copy"', html)

    def test_the_patient_view_of_50_patients(self):
        """FEAT-07: each patient row carries its studies and series for the selection, not their rows."""
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {'view': 'patients'})
        html = response.content.decode()

        self.assertEqual(len(response.context['content']), PATIENT_PAGE_SIZE)
        self.assertLess(len(response.content), ALBUM_PAGE_MAX_BYTES)
        self.assertLessEqual(inline_svg_count(html), MAX_INLINE_SVG)

    def test_the_project_page_of_50_albums(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.pk]))
        html = response.content.decode()

        self.assertEqual(len(response.context['albums']), ALBUM_PAGE_SIZE)
        self.assertLess(len(response.content), PROJECT_PAGE_MAX_BYTES)
        self.assertLessEqual(inline_svg_count(html), MAX_INLINE_SVG)
        # The rows submit the page's single form (#post-form): three tokens, with the header's forms (language, log out).
        self.assertEqual(html.count('csrfmiddlewaretoken'), 3)

    def test_the_rows_swapped_in_by_htmx_hold_no_csrf_token(self):
        """No secret next to data in the fragments, so that nginx may compress them without BREACH (PERF-13)."""
        fragments = {
            'studies': (reverse('album_studies', args=[self.album.album_id]), {'page': '2'}, 'data-copy-text'),
            'patients': (reverse('album_studies', args=[self.album.album_id]), {'view': 'patients', 'page': '2'}, 'data-patient-studies'),
            # The studies of an expanded patient: a fragment from its first page.
            'patient studies': (reverse('album_patient_studies', args=[self.album.album_id]), {'patient': 'PAT-00000055'}, 'data-study-id'),
            'albums': (reverse('list_project_albums', args=[self.project.pk]), {'page': '2'}, 'favorite-toggle'),
        }
        for name, (url, params, row_marker) in fragments.items():
            with self.subTest(name):
                response = self.client.get(url, params, headers={'HX-Request': 'true'})

                self.assertContains(response, row_marker)
                self.assertNotContains(response, 'csrfmiddlewaretoken')
                self.assertNotContains(response, '<form')
                self.assertEqual(inline_svg_count(response.content.decode()) + 1, 0)

    def test_the_rows_are_sent_without_their_indentation(self):
        for params in ({}, {'view': 'patients'}):
            with self.subTest(**params):
                response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {**params, 'page': '2'}, headers={'HX-Request': 'true'})

                self.assertNotRegex(response.content.decode(), r'\n[ \t]+<')


@tag('budget')
class TestPatientViewBudget(TestCase):
    """FEAT-07: a patient row carries its series for the selection, but not past PATIENT_PAGE_INLINE_SERIES on the page. Measured
    before the limit: 1,513 KiB for 2,000 studies of 5 series without patient ID (an anonymised album), one row."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Budget')
        cls.album = Album.objects.create(name='Anonymised', category='acquisition', project=project)
        cls.album.stewards.add(cls.user)
        # Real lengths: 64-character UIDs, 44-character Orthanc IDs.
        uid = '1.2.826.0.1.3680043.8.498.{:038d}'
        studies = Study.objects.bulk_create(
            Study(orthanc_id=f'{index:08x}-00000000-00000000-00000000-0000', uid=uid.format(index), patient_id='', date=date(2024, 1, 1 + index % 28)) for index in range(2000)
        )
        # And 50 patients of 10 series each, past the anonymised group in the order of the page.
        studies += Study.objects.bulk_create(
            Study(orthanc_id=f'{index:08x}-11111111-11111111-11111111-1111', uid=uid.format(10**6 + index), patient_id=f'PAT-{index:08d}', patient_name=f'DOE^JOHN^{index}')
            for index in range(PATIENT_PAGE_SIZE)
        )
        cls.album.series.add(
            *Series.objects.bulk_create(
                Series(orthanc_id=f'{study.pk:08x}-{k:08x}-22222222-22222222-2222', uid=f'1.2.826.0.1.3680043.8.498.{study.pk:030d}{k:08d}', modality='CT', study=study)
                for study in studies
                for k in range(5 if study.patient_id == '' else 10)
            )
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_a_page_with_a_patient_of_thousands_of_studies(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {'view': 'patients'})

        self.assertEqual(response.context['content'][0].study_count, 2000)
        self.assertLess(len(response.content), ALBUM_PAGE_MAX_BYTES)

    def test_a_page_of_patients_carrying_their_series(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {'view': 'patients', 'patient_id': 'PAT'})

        self.assertEqual(len(response.context['content']), PATIENT_PAGE_SIZE)
        self.assertLess(len(response.content), ALBUM_PAGE_MAX_BYTES)


class TestIcons(TestCase):
    def test_every_icon_has_its_symbol_in_the_sprite(self):
        sprite = (Path(settings.BASE_DIR) / 'theme/templates/partials/icons.html').read_text()

        self.assertEqual(set(re.findall(r'<symbol id="icon-([\w-]+)"', sprite)), ICONS)

    def test_the_symbols_take_their_stroke_from_the_stylesheet(self):
        """The sprite is on every page: the stroke every icon shares is the ``use[href^="#icon-"]`` rule of styles.css, which
        the clone of a symbol inherits, not attributes each symbol repeats (2 KB a page). A symbol sets only what differs."""
        base = Path(settings.BASE_DIR)
        sprite = (base / 'theme/templates/partials/icons.html').read_text()
        styles = (base / 'theme/static_src/src/styles.css').read_text()

        symbols = re.findall(r'<symbol ([^>]*)>', sprite)
        self.assertEqual(len(symbols), len(ICONS))
        for attributes in symbols:
            self.assertRegex(attributes, r'^id="icon-[\w-]+" viewBox="0 0 24 24"( stroke-width="2")?$')
        self.assertIn('use[href^="#icon-"] {', styles)

    def test_the_tag_draws_a_symbol(self):
        html = Template('{% load icons %}{% icon "trash" "h-5 w-5" %}{% icon "star" "h-4 w-4" fill="currentColor" %}').render(Context())

        self.assertEqual(
            html,
            '<svg class="h-5 w-5" aria-hidden="true"><use href="#icon-trash"></use></svg>'
            '<svg class="h-4 w-4" fill="currentColor" aria-hidden="true"><use href="#icon-star"></use></svg>',
        )

    def test_an_unknown_icon_is_an_error(self):
        with self.assertRaises(ValueError):
            icon_svg('unknown')

    def test_the_sprite_is_on_every_page_that_shows_an_icon(self):
        user = User.objects.create_user(username='reader', password='x')
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse('list_projects')), '<symbol id="icon-chevron-down"', count=1)
        self.client.logout()
        self.assertContains(self.client.get(reverse('account_login')), '<symbol id="icon-chevron-down"', count=1)


class TestDedent(TestCase):
    def test_only_the_indentation_goes(self):
        html = Template('{% load markup %}{% dedent %}\n  <p>\n      <span>{{ value }}</span> <b>x</b>\n  </p>\n\n{% enddedent %}').render(Context({'value': '<a>'}))

        self.assertEqual(html, '<p>\n<span>&lt;a&gt;</span> <b>x</b>\n</p>')
