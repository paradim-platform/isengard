"""CSV and Excel exports of the series of an album page: one row per series, with the columns of its study, for spreadsheets and pandas."""

import asyncio
import csv
import io

from django.db.models import Exists, OuterRef, QuerySet
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font

from apps.albums.models.album import Album
from apps.albums.services.study_filters import StudyFilters, filtered_album_studies
from apps.core.models.series import Series

# Data, not interface: the header stays in English whatever the language of the page, like the REST API.
EXPORT_COLUMNS = (
    'patient_id',
    'patient_name',
    'study_instance_uid',
    'study_date',
    'study_description',
    'accession_number',
    'series_instance_uid',
    'series_date',
    'series_description',
    'modality',
    'inherited',
)
DATE_COLUMNS = frozenset({'study_date', 'series_date'})
# A cell starting with one of these is run as a formula by spreadsheets (CSV injection): DICOM text comes from uploaded files.
FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')
XLSX_CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _safe_cell(value) -> str:
    text = '' if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


async def _album_series_rows(album: Album, series: QuerySet[Series], filters: StudyFilters) -> list[tuple]:
    """The rows of ``series`` (the album's series the user may export, see ``access.permitted_series_scope``) whose study
    matches ``filters``, in the order of ``EXPORT_COLUMNS``.

    Like the album page, a matching study comes with all its series in ``series``: the modality filter selects studies, not
    series. Rows follow the default order of the page (patient ID, latest study first), then modality and description.
    ``inherited`` tells a series shown from a parent album apart from the album's own.
    """
    held_by_album = Album.series.through.objects.filter(album=album, series=OuterRef('pk'))
    rows = (
        series.filter(study__in=filtered_album_studies(series, filters).values('pk'))
        .annotate(inherited=~Exists(held_by_album))
        .order_by('study__patient_id', '-study__date', 'study_id', 'modality', 'description', 'pk')
        .values_list(
            'study__patient_id',
            'study__patient_name',
            'study__uid',
            'study__date',
            'study__description',
            'study__accession_number',
            'uid',
            'date',
            'description',
            'modality',
            'inherited',
        )
    )
    return [row async for row in rows]


async def album_series_csv(album: Album, series: QuerySet[Series], filters: StudyFilters) -> tuple[str, int]:
    """The CSV of the series of the album page (see ``_album_series_rows``), and its number of rows.

    A UTF-8 byte order mark leads the file, so that Excel reads accented names right; pandas and ``csv`` with ``utf-8-sig``
    skip it.
    """
    rows = await _album_series_rows(album, series, filters)
    buffer = io.StringIO()
    buffer.write('﻿')
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    for *values, inherited in rows:
        writer.writerow([*(_safe_cell(value) for value in values), 'true' if inherited else 'false'])
    return buffer.getvalue(), len(rows)


def _xlsx_cell(sheet, column: str, value) -> WriteOnlyCell:
    if column in DATE_COLUMNS and value is not None:
        cell = WriteOnlyCell(sheet, value=value)
        cell.number_format = 'yyyy-mm-dd'
        return cell
    if column == 'inherited':
        return WriteOnlyCell(sheet, value=bool(value))
    # Typed as text: openpyxl would store a value starting with '=' as a formula, Excel shows a text cell as it is.
    # XML forbids the control characters openpyxl rejects; they have no place in a spreadsheet anyway.
    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub('', '' if value is None else str(value)))
    cell.data_type = 's'
    return cell


def _xlsx_bytes(rows: list[tuple]) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet('series')
    sheet.freeze_panes = 'A2'
    header_font = Font(bold=True)
    header = []
    for column in EXPORT_COLUMNS:
        cell = WriteOnlyCell(sheet, value=column)
        cell.font = header_font
        header.append(cell)
    sheet.append(header)
    for row in rows:
        sheet.append([_xlsx_cell(sheet, column, value) for column, value in zip(EXPORT_COLUMNS, row, strict=True)])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def album_series_xlsx(album: Album, series: QuerySet[Series], filters: StudyFilters) -> tuple[bytes, int]:
    """The Excel workbook of the series of the album page (see ``_album_series_rows``), and its number of rows.

    The same columns as the CSV, with real dates and booleans. Values are kept as they are: the cells are typed as text,
    no spreadsheet reads them as formulas.
    """
    rows = await _album_series_rows(album, series, filters)
    # Building the workbook is CPU work: off the event loop for large albums.
    return await asyncio.to_thread(_xlsx_bytes, rows), len(rows)
