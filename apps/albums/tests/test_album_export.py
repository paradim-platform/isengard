"""CSV and Excel exports of the series of an album page (apps/albums/services/album_export.py, apps/albums/views/albums/export.py).

Album tree of the tests:

    parent: CT of study 1 (PAT-1), CT of study 2 (PAT-2)
    └── child: SEG of study 1
"""

import csv
import io
from datetime import date, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.album_export import EXPORT_COLUMNS, XLSX_CONTENT_TYPE
from apps.core.models import Series, Study

User = get_user_model()


class ExportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Export Project')
        cls.parent = Album.objects.create(name='Parent album', category='acquisition', project=cls.project)
        cls.child = Album.objects.create(name='Child', category='algorithm', project=cls.project, parent=cls.parent)

        cls.study_1 = Study.objects.create(
            orthanc_id='study-1', uid='1.1', patient_id='PAT-1', patient_name='DOE^JOHN', description='Thorax', accession_number='ACC-1', date=date(2024, 1, 2)
        )
        cls.study_2 = Study.objects.create(orthanc_id='study-2', uid='1.2', patient_id='PAT-2', patient_name='ROE^JANE', description='Brain', date=date(2023, 6, 7))
        cls.ct_1 = Series.objects.create(orthanc_id='ct-1', uid='1.1.1', modality='CT', description='Axial', study=cls.study_1, date=date(2024, 1, 2))
        cls.ct_2 = Series.objects.create(orthanc_id='ct-2', uid='1.2.1', modality='CT', study=cls.study_2)
        cls.seg_1 = Series.objects.create(orthanc_id='seg-1', uid='1.1.2', modality='SEG', description='Lungs', study=cls.study_1)
        cls.parent.series.add(cls.ct_1, cls.ct_2)
        cls.child.series.add(cls.seg_1)

        # Exports from both albums.
        cls.curator = User.objects.create_user(username='curator', password='x')
        # Exports from the child only; sees the parent without any right on it.
        cls.child_exporter = User.objects.create_user(username='child_exporter', password='x')
        # Downloads the DICOM files of both albums, exports from none: the two permissions are distinct.
        cls.downloader = User.objects.create_user(username='downloader', password='x')
        # Sees both albums, exports from none.
        cls.viewer = User.objects.create_user(username='viewer', password='x')
        for user in (cls.curator, cls.child_exporter, cls.downloader, cls.viewer):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.parent, user=cls.curator, can_export=True)
        AlbumMembership.objects.create(album=cls.child, user=cls.curator, can_export=True)
        AlbumMembership.objects.create(album=cls.parent, user=cls.child_exporter, can_download=True)
        AlbumMembership.objects.create(album=cls.child, user=cls.child_exporter, can_export=True)
        AlbumMembership.objects.create(album=cls.parent, user=cls.downloader, can_download=True)
        AlbumMembership.objects.create(album=cls.child, user=cls.downloader, can_download=True)
        AlbumMembership.objects.create(album=cls.parent, user=cls.viewer)
        AlbumMembership.objects.create(album=cls.child, user=cls.viewer)

    def export(self, user, album: Album, **params) -> list[dict]:
        self.client.force_login(user)
        response = self.client.get(reverse('export_album_csv', args=[album.album_id]), params)
        self.assertEqual(response.status_code, 200)
        return list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))


class TestAlbumExport(ExportTestCase):
    def test_a_csv_attachment_named_after_the_album(self):
        self.client.force_login(self.curator)

        response = self.client.get(reverse('export_album_csv', args=[self.parent.album_id]))

        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertRegex(response['Content-Disposition'], rf'^attachment; filename="Parent_album_{self.parent.album_id}_\d{{4}}-\d{{2}}-\d{{2}}\.csv"$')
        # Byte order mark first, for Excel.
        self.assertTrue(response.content.startswith('\ufeff'.encode()))
        self.assertEqual(response.content.decode('utf-8-sig').splitlines()[0], ','.join(EXPORT_COLUMNS))

    def test_one_row_per_series_with_the_columns_of_its_study(self):
        rows = self.export(self.curator, self.parent)

        self.assertEqual([row['series_instance_uid'] for row in rows], ['1.1.1', '1.2.1'])
        self.assertEqual(
            rows[0],
            {
                'patient_id': 'PAT-1',
                'patient_name': 'DOE^JOHN',
                'study_instance_uid': '1.1',
                'study_date': '2024-01-02',
                'study_description': 'Thorax',
                'accession_number': 'ACC-1',
                'series_instance_uid': '1.1.1',
                'series_date': '2024-01-02',
                'series_description': 'Axial',
                'modality': 'CT',
                'inherited': 'false',
            },
        )
        self.assertEqual(rows[1]['series_date'], '')

    def test_the_filters_of_the_page_apply(self):
        self.assertEqual([row['patient_id'] for row in self.export(self.curator, self.parent, patient_id='pat-2')], ['PAT-2'])
        self.assertEqual([row['patient_id'] for row in self.export(self.curator, self.parent, date_from='2024-01-01')], ['PAT-1'])
        self.assertEqual([row['patient_id'] for row in self.export(self.curator, self.parent, description='brain')], ['PAT-2'])

    def test_the_modality_filter_selects_studies_with_all_their_series(self):
        rows = self.export(self.curator, self.child, modality='SEG')

        self.assertEqual([(row['modality'], row['inherited']) for row in rows], [('CT', 'true'), ('SEG', 'false')])

    def test_a_sub_album_exports_its_inherited_series_too(self):
        rows = self.export(self.curator, self.child)

        self.assertEqual([(row['series_instance_uid'], row['inherited']) for row in rows], [('1.1.1', 'true'), ('1.1.2', 'false'), ('1.2.1', 'true')])

    def test_only_its_own_series_when_asked(self):
        rows = self.export(self.curator, self.child, own='1')

        self.assertEqual([row['series_instance_uid'] for row in rows], ['1.1.2'])

    def test_inherited_series_require_the_export_permission_on_the_parent(self):
        # can_download on the parent is not enough.
        rows = self.export(self.child_exporter, self.child)

        self.assertEqual([row['series_instance_uid'] for row in rows], ['1.1.2'])

    def test_the_export_permission_is_required(self):
        for user in (self.viewer, self.downloader):
            with self.subTest(user.username):
                self.client.force_login(user)

                response = self.client.get(reverse('export_album_csv', args=[self.parent.album_id]))

                self.assertEqual(response.status_code, 403)

    def test_the_export_permission_does_not_require_the_download_permission(self):
        self.assertEqual(len(self.export(self.curator, self.parent)), 2)

    def test_cells_read_as_formulas_by_spreadsheets_are_neutralised(self):
        Study.objects.filter(pk=self.study_2.pk).update(patient_name='=HYPERLINK("http://evil")', description='@SUM(A1)')

        row = self.export(self.curator, self.parent, patient_id='PAT-2')[0]

        self.assertEqual(row['patient_name'], '\'=HYPERLINK("http://evil")')
        self.assertEqual(row['study_description'], "'@SUM(A1)")

    def test_the_log_names_the_filters_without_their_values(self):
        self.client.force_login(self.curator)

        with self.assertLogs('apps.albums.views.albums.export', 'INFO') as logs:
            self.client.get(reverse('export_album_csv', args=[self.parent.album_id]), {'patient_name': 'doe', 'modality': 'CT'})

        self.assertEqual(logs.output, ["INFO:apps.albums.views.albums.export:User 'curator' exported 1 series of album 'Parent album' as CSV (filters: modalities, patient_name)."])
        self.assertNotIn('doe', logs.output[0].lower())

    def test_only_get_and_head(self):
        self.client.force_login(self.curator)

        for name in ('export_album_csv', 'export_album_xlsx'):
            with self.subTest(name):
                response = self.client.post(reverse(name, args=[self.parent.album_id]))

                self.assertEqual(response.status_code, 405)


class TestAlbumExcelExport(ExportTestCase):
    def export_xlsx(self, user, album: Album, **params) -> list[tuple]:
        self.client.force_login(user)
        response = self.client.get(reverse('export_album_xlsx', args=[album.album_id]), params)
        self.assertEqual(response.status_code, 200)
        return list(load_workbook(io.BytesIO(response.content), read_only=True).active.values)

    def test_an_xlsx_attachment_named_after_the_album(self):
        self.client.force_login(self.curator)

        response = self.client.get(reverse('export_album_xlsx', args=[self.parent.album_id]))

        self.assertEqual(response['Content-Type'], XLSX_CONTENT_TYPE)
        self.assertRegex(response['Content-Disposition'], rf'^attachment; filename="Parent_album_{self.parent.album_id}_\d{{4}}-\d{{2}}-\d{{2}}\.xlsx"$')

    def test_the_columns_of_the_csv_with_real_dates_and_booleans(self):
        header, first, second = self.export_xlsx(self.curator, self.parent)

        self.assertEqual(header, EXPORT_COLUMNS)
        self.assertEqual(
            dict(zip(header, first, strict=True)),
            {
                'patient_id': 'PAT-1',
                'patient_name': 'DOE^JOHN',
                'study_instance_uid': '1.1',
                'study_date': datetime(2024, 1, 2),
                'study_description': 'Thorax',
                'accession_number': 'ACC-1',
                'series_instance_uid': '1.1.1',
                'series_date': datetime(2024, 1, 2),
                'series_description': 'Axial',
                'modality': 'CT',
                'inherited': False,
            },
        )
        # No series date: an empty cell.
        self.assertIsNone(second[EXPORT_COLUMNS.index('series_date')])

    def test_the_same_filters_and_permissions_as_the_csv(self):
        self.assertEqual([row[0] for row in self.export_xlsx(self.curator, self.parent, patient_id='pat-2')[1:]], ['PAT-2'])
        self.assertEqual([row[6] for row in self.export_xlsx(self.child_exporter, self.child)[1:]], ['1.1.2'])

        for user in (self.viewer, self.downloader):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('export_album_xlsx', args=[self.parent.album_id])).status_code, 403)

    def test_text_starting_like_a_formula_stays_text(self):
        Study.objects.filter(pk=self.study_2.pk).update(patient_name='=HYPERLINK("http://evil")', description='@SUM(A1)\x07')

        self.client.force_login(self.curator)
        response = self.client.get(reverse('export_album_xlsx', args=[self.parent.album_id]), {'patient_id': 'PAT-2'})
        cells = load_workbook(io.BytesIO(response.content)).active[2]

        self.assertEqual((cells[1].value, cells[1].data_type), ('=HYPERLINK("http://evil")', 's'))
        # The control characters XML forbids are dropped.
        self.assertEqual(cells[4].value, '@SUM(A1)')

    def test_the_log_names_the_format(self):
        self.client.force_login(self.curator)

        with self.assertLogs('apps.albums.views.albums.export', 'INFO') as logs:
            self.client.get(reverse('export_album_xlsx', args=[self.parent.album_id]))

        self.assertEqual(logs.output, ["INFO:apps.albums.views.albums.export:User 'curator' exported 2 series of album 'Parent album' as XLSX (filters: none)."])


class TestExportLink(ExportTestCase):
    def test_the_album_page_links_to_the_exports_with_its_filters(self):
        self.client.force_login(self.curator)

        response = self.client.get(reverse('album_studies', args=[self.parent.album_id]), {'patient_id': 'PAT-1'})

        for name in ('export_album_csv', 'export_album_xlsx'):
            self.assertContains(response, f'href="{reverse(name, args=[self.parent.album_id])}?patient_id=PAT-1" download', html=False)

    def test_the_links_are_locked_without_the_export_permission(self):
        for user in (self.viewer, self.downloader):
            with self.subTest(user.username):
                self.client.force_login(user)

                response = self.client.get(reverse('album_studies', args=[self.parent.album_id]))

                self.assertContains(response, 'Export as CSV')
                self.assertContains(response, 'Export as Excel')
                self.assertContains(response, 'You need the Export CSV / Excel permission on this album')
                self.assertNotContains(response, reverse('export_album_csv', args=[self.parent.album_id]))
                self.assertNotContains(response, reverse('export_album_xlsx', args=[self.parent.album_id]))
