"""Lenient reading of the DICOM tags Isengard copies into its Study and Series rows.

Orthanc is the source of truth: an instance Orthanc accepted must not be refused by Isengard because of a cosmetic tag.
A missing, empty or malformed date, time or text tag is stored blank (and the malformed ones logged with the tag's name);
only the UIDs that identify the study and the series are required, and their absence is reported with the tag's name.
"""

import logging
import re
from datetime import date, time

from pydicom.datadict import tag_for_keyword
from pydicom.dataelem import RawDataElement
from pydicom.dataset import Dataset
from pydicom.tag import Tag

logger = logging.getLogger(__name__)

# DA is YYYYMMDD; ACR-NEMA 2.0 wrote YYYY.MM.DD, still found in old files.
_DATE = re.compile(r'^(\d{4})\.?(\d{2})\.?(\d{2})$')
# TM is HH[MM[SS[.F{1,6}]]]; ACR-NEMA 2.0 wrote HH:MM:SS. Longer fractions are truncated to microseconds.
_TIME = re.compile(r'^(\d{2})(?::?(\d{2})(?::?(\d{2})(?:\.(\d+))?)?)?$')


class MissingTag(ValueError):
    """The instance lacks a tag Isengard cannot do without."""


def describe(keyword: str) -> str:
    """'StudyTime (0008,0030)': the tag as shown to users and in the logs."""
    tag = tag_for_keyword(keyword)
    return keyword if tag is None else f'{keyword} {Tag(tag)}'


def required_uid(dataset: Dataset, keyword: str) -> str:
    """The UID ``keyword`` of ``dataset``; raises MissingTag when it is absent, empty or absurdly long (deferred)."""
    value = '' if _deferred(dataset, keyword) else str(dataset.get(keyword, '') or '').strip()
    if not value:
        raise MissingTag(f'The instance has no {describe(keyword)}.')
    return value


def read_text(dataset: Dataset, keyword: str, max_length: int) -> str:
    """The text of ``keyword``, blank when absent or unreadable, cut to ``max_length`` characters (the column's size)."""
    value = _raw(dataset, keyword)
    return '' if value is None else str(value).strip()[:max_length]


def read_date(dataset: Dataset, keyword: str) -> date | None:
    """The DA tag ``keyword`` as a date, None when absent, empty or malformed."""
    value = _raw(dataset, keyword)
    if isinstance(value, date):  # pydicom.config.datetime_conversion turns DA into pydicom.valuerep.DA, a date
        return value
    text = '' if value is None else str(value).strip()
    if not text:
        return None
    match = _DATE.match(text)
    try:
        if match is None:
            raise ValueError
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        _ignore(dataset, keyword, 'a date (YYYYMMDD)')
        return None


def read_time(dataset: Dataset, keyword: str) -> time | None:
    """The TM tag ``keyword`` as a time, None when absent, empty or malformed."""
    value = _raw(dataset, keyword)
    if isinstance(value, time):  # pydicom.valuerep.TM, with pydicom.config.datetime_conversion
        return value
    text = '' if value is None else str(value).strip()
    if not text:
        return None
    match = _TIME.match(text)
    try:
        if match is None:
            raise ValueError
        hours, minutes, seconds, fraction = match.groups()
        # A leap second (60), allowed by DICOM, is not by datetime.time.
        return time(int(hours), int(minutes or 0), min(int(seconds or 0), 59), int((fraction or '0')[:6].ljust(6, '0')))
    except ValueError:
        _ignore(dataset, keyword, 'a time (HHMMSS.FFFFFF)')
        return None


def _raw(dataset: Dataset, keyword: str):
    """The value of ``keyword``, None when absent, when pydicom cannot decode it, or when it was left unread for its length."""
    if _deferred(dataset, keyword):
        _ignore(dataset, keyword, 'of a plausible length')
        return None
    try:
        return dataset.get(keyword)
    except Exception:
        _ignore(dataset, keyword, 'readable')
        return None


def _deferred(dataset: Dataset, keyword: str) -> bool:
    """Whether ``keyword`` is present but was not read: longer than ``ingestion.DEFERRED_VALUE_SIZE`` (``dcmread(defer_size=…)``).

    Accessing such a value would load it whole from the file, which is what the deferred read protects against: no tag
    Isengard copies is legitimately that long, so it counts as absent.
    """
    tag = tag_for_keyword(keyword)
    if tag is None or tag not in dataset:
        return False
    element = dataset.get_item(tag, keep_deferred=True)
    return isinstance(element, RawDataElement) and element.value is None


def _ignore(dataset: Dataset, keyword: str, expected: str) -> None:
    # The value itself is not logged: dates and descriptions may be patient data.
    logger.warning("Instance '%s': %s is not %s, stored blank", dataset.get('SOPInstanceUID', ''), describe(keyword), expected)
